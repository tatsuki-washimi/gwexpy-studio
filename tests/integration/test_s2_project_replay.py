"""One S2 measurement, two independent workspaces and an isolated Python replay."""

import json
import subprocess
import sys

import gwexpy
import numpy as np

from examples.s2_diagnosis_reference import EPOCH_S, measurement
from gwexpy_studio.application.diagnosis import (
    _execution_details,
    _preview_member,
    diagnosis_time_frequency_maps,
    record_diagnosis_decision,
    run_coupling_diagnosis,
    run_diagnosis_block_psd,
    saved_diagnoses,
)
from gwexpy_studio.application.peak_analysis import (
    record_fit_decision,
    run_resonance_comparison,
)
from gwexpy_studio.application.workspace_controller import WorkspaceController


def _analyze(controller, path):
    (source,) = controller.read_io(
        controller.inspect_io(
            {
                "paths": [str(path)],
                "datatype": "TimeSeriesDict",
                "format": "hdf5",
            }
        )
    )
    start = EPOCH_S + 256
    window = {"start": start + 48, "end": start + 56}
    maps = diagnosis_time_frequency_maps(
        controller,
        source.object_id,
        {"key": "main"},
        cwt={**window, "frequencies": np.linspace(30, 140, 56).tolist()},
        hht={**window, "n_bins": 55, "freq_bins": np.linspace(30, 140, 56).tolist()},
    )
    repeated = diagnosis_time_frequency_maps(
        controller,
        source.object_id,
        {"key": "main"},
        cwt={**window, "frequencies": np.linspace(30, 140, 57).tolist()},
        hht=maps["settings"]["hht"],
    )
    assert repeated["map_ids"]["hht"] == maps["map_ids"]["hht"]
    assert repeated["map_ids"]["cwt"] != maps["map_ids"]["cwt"]
    diagnosis = run_coupling_diagnosis(
        controller,
        source.object_id,
        {
            "background": {"name": "Quiet", "value": [EPOCH_S, start]},
            "injection": {"name": "Driven", "value": [start, start + 256]},
            "band": {"name": "Peak", "value": [114, 126]},
            "channels": {
                "name": "Sensors",
                "value": [{"key": name} for name in ("main", "control", "witness")],
            },
        },
        bootstrap_iterations=4,
    )
    best, other = diagnosis["decision_ids"]
    assert diagnosis["ranking"][0]["candidate"] == "witness"
    record_diagnosis_decision(controller, best, "candidate", "Higher coherence")
    record_diagnosis_decision(controller, other, "deferred", "Weak coupling")
    psd = run_diagnosis_block_psd(
        controller,
        source.object_id,
        {"key": "main"},
        {"fftlength": 8.0},
        selections=diagnosis["selections"],
    )
    assert _execution_details(controller, psd.object_id)["block_count"] == 32
    fits = run_resonance_comparison(
        controller, psd.object_id, {"low": 114, "high": 126}
    )
    assert len(fits["branches"]) == 4, fits["failures"]
    for branch, oid in fits["branches"].items():
        status = "adopted" if branch == "linear_absolute_sem" else "deferred"
        record_fit_decision(
            controller, oid, status, f"Background sensitivity: {branch}"
        )
    return {
        **{oid: [None] for oid in maps["map_ids"].values()},
        **{oid: ["coupling", "upper_limit", "coherence"] for oid in (best, other)},
        **{
            oid: ["observed", "sem", "model", "residual"]
            for oid in fits["branches"].values()
        },
    }


def _snapshot(controller, members):
    data = {}
    project = controller.project
    decisions = {**project.comparison_decisions, **project.fit_decisions}
    for oid, keys in members.items():
        for key in keys:
            preview = _preview_member(controller, oid, key)
            name = f"{oid}/{key}"
            data[name] = preview.values
            data[name + "/unit"] = preview.unit
            if key is None:
                data[name + "/time"] = preview.x_coordinates
                data[name + "/hz"] = preview.y_coordinates
            else:
                data[name + "/hz"] = preview.x_coordinates
        if keys == [None]:
            continue
        data[oid + "/decision"] = json.dumps(decisions[oid], sort_keys=True)
        details = _execution_details(controller, oid)
        if "score" in details:
            for key in ("score", "score_ci_95", "candidate_channel"):
                data[oid + "/" + key] = details[key]
            data[oid + "/selections"] = json.dumps(
                details["selection_ids"], sort_keys=True
            )
        else:
            for key in (
                "parameter_order",
                "parameter_errors",
                "covariance",
                "q_res",
                "q_std_err",
            ):
                data[oid + "/" + key] = details[key]
            data[oid + "/fit"] = [
                details["parameters"][key] for key in details["parameter_order"]
            ]
    return data


# Inspect the generated script's own native objects in an isolated interpreter.
_PROBE = """
import json, runpy, sys
import numpy as np
scope = runpy.run_path("export.py")
assert not any(mod.startswith("gwexpy_studio") for mod in sys.modules)
data = {}
for oid, keys in json.loads(sys.argv[1]).items():
    var = oid.replace("-", "_")
    for key in keys:
        series = scope[var] if key is None else scope[var][key]
        name = f"{oid}/{key}"
        data[name] = series.value
        data[name + "/unit"] = str(series.unit)
        data[name + "/hz"] = series.frequencies.to_value("Hz")
        if key is None:
            data[name + "/time"] = series.times.to_value("s")
    if keys == [None]:
        continue
    data[oid + "/decision"] = json.dumps(scope[var + "_decision"], sort_keys=True)
    details = scope[var + "_evidence"].details
    if "score" in details:
        for key in ("score", "score_ci_95", "candidate_channel"):
            data[oid + "/" + key] = details[key]
        data[oid + "/selections"] = json.dumps(details["selection_ids"], sort_keys=True)
    else:
        for key in ("parameter_order", "parameter_errors", "covariance",
                    "q_res", "q_std_err"):
            data[oid + "/" + key] = details[key]
        data[oid + "/fit"] = [
            details["parameters"][key] for key in details["parameter_order"]
        ]
np.savez("replayed.npz", **data)
"""


def _assert_reproduced(expected, actual):
    assert set(actual) == set(expected)
    for key, value in expected.items():
        if np.asarray(value).dtype.kind == "f" and not key.endswith(("/time", "/hz")):
            # Reproduction tolerance, independent of truth-recovery tolerances.
            np.testing.assert_allclose(
                actual[key], value, rtol=1e-9, atol=1e-15, err_msg=key
            )
        else:
            np.testing.assert_array_equal(actual[key], value, err_msg=key)


def test_s2_combined_project_replays_in_fresh_workspace_and_python(tmp_path):
    gwexpy.register_all()
    path = tmp_path / "measurement.h5"
    measurement(12001).write(str(path), format="hdf5")
    project = tmp_path / "diagnosis.gwxproj"
    first = WorkspaceController(recovery=False)
    try:
        members = _analyze(first, path)
        expected = _snapshot(first, members)
        selections = first.project.selections
        first.save_workspace(project)
    finally:
        first.finalize_workspace(clean=True)

    second = WorkspaceController(recovery=False)
    try:
        second.open_workspace(project)
        second.restore_workspace(second.review_restore(), confirmed=True)
        second.project.validate()
        assert second.project.selections == selections
        (run,) = saved_diagnoses(second, selections[0]["source"])
        assert set(run["decision_ids"]) == set(second.project.comparison_decisions)
        _assert_reproduced(expected, _snapshot(second, members))
        second.export_script(tmp_path / "export.py", targets=tuple(members))
    finally:
        second.finalize_workspace(clean=True)
    subprocess.run(
        [sys.executable, "-I", "-c", _PROBE, json.dumps(members)],
        cwd=tmp_path,
        check=True,
        timeout=180,
    )
    with np.load(tmp_path / "replayed.npz") as replay:
        _assert_reproduced(expected, replay)
