"""S2 lane-C ranking, persistence, and standalone replay contracts."""

from __future__ import annotations

import subprocess
import sys

import numpy as np

from examples.s2_diagnosis_reference import analyze, measurement, write_reference
from gwexpy_studio.application.diagnosis import (
    record_diagnosis_decision,
    run_coupling_diagnosis,
)
from gwexpy_studio.application.workspace_controller import WorkspaceController
from gwexpy_studio.ops.native_diagnosis import coupling_evidence


def _params(candidate: str = "witness") -> dict:
    return {
        "target_channel": "main",
        "candidate_channel": candidate,
        "selections": {
            "background": {
                "id": "background",
                "revision": 1,
                "kind": "time",
                "source": "source",
                "name": "Baseline",
                "value": [1400000000, 1400000256],
            },
            "injection": {
                "id": "injection",
                "revision": 1,
                "kind": "time",
                "source": "source",
                "name": "Target",
                "value": [1400000256, 1400000512],
            },
            "band": {
                "id": "band",
                "revision": 1,
                "kind": "band",
                "source": "source",
                "name": "Peak",
                "value": [114.0, 126.0],
            },
            "channels": {
                "id": "channels",
                "revision": 1,
                "kind": "channels",
                "source": "source",
                "name": "Sensors",
                "value": [{"key": "main"}, {"key": candidate}],
            },
        },
        "channel_metadata": {
            candidate: {"role": "unspecified", "position": "unspecified"}
        },
        "fftlength": 8.0,
        "overlap": 0.0,
        "bootstrap_iterations": 4,
        "bootstrap_seed": 12002,
        "bootstrap_block_s": 32.0,
    }


def test_coupling_matches_independent_score_and_keeps_threshold_mask_separate():
    channels = measurement(12001)
    arrays, reference = analyze(channels, bootstrap_iterations=4)
    result = coupling_evidence({"self": channels}, _params())
    np.testing.assert_allclose(
        result.details["score"], reference["coupling"]["witness"]["score"], rtol=5e-5
    )
    assert result.details["common_valid_bins"] == 97
    assert result.details["coupling_unit"] == "m / V"
    assert result.details["bootstrap"]["available"]
    assert result.details["bootstrap"]["block_count"] == 8
    assert (
        result.details["score_ci_95"]
        == reference["coupling"]["witness"]["bootstrap_95"]
    )
    assert set(result.value) == {
        "coupling",
        "upper_limit",
        "valid",
        "ranking_valid",
        "coherence",
    }
    # Typed arrays preserve the GWexpy grid and measurement mask separately.
    np.testing.assert_array_equal(
        result.value["coherence"].frequencies.to_value("Hz"), arrays["frequency_hz"]
    )
    thresholded = coupling_evidence(
        {"self": channels},
        {**_params(), "threshold_witness": 1e9, "threshold_target": 1e9},
    )
    # A candidate with no accepted coupling bins still ranks on the same
    # finite BruCo band; the threshold mask only changes measurement status.
    assert (
        thresholded.details["common_valid_bins"] == result.details["common_valid_bins"]
    )
    assert thresholded.details["measurement_bins"] <= result.details["measurement_bins"]


def test_coupling_workflow_persists_decision_and_replays(tmp_path):
    reference_dir = tmp_path / "reference"
    write_reference(reference_dir)
    from gwexpy.timeseries import TimeSeriesDict

    blinded = TimeSeriesDict.read(str(reference_dir / "task.h5"), format="hdf5")
    assert set(blinded) == {"channel_a", "channel_b", "channel_c"}
    for series in blinded.values():
        assert series.name in blinded
    controller = WorkspaceController(recovery=False)
    try:
        (source,) = controller.read_io(
            controller.inspect_io(
                {
                    "paths": [str(reference_dir / "measurement.h5")],
                    "datatype": "TimeSeriesDict",
                    "format": "hdf5",
                }
            )
        )
        drafts = {
            "background": {"name": "Baseline", "value": [1400000000, 1400000256]},
            "injection": {"name": "Target", "value": [1400000256, 1400000512]},
            "band": {"name": "Peak", "value": [114.0, 126.0]},
            "channels": {
                "name": "Sensors",
                "value": [{"key": "main"}, {"key": "witness"}, {"key": "control"}],
            },
        }
        diagnosis = run_coupling_diagnosis(
            controller,
            source.object_id,
            drafts,
            channel_metadata={
                "main": {"role": "unspecified", "position": "primary"},
                "witness": {"role": "unspecified", "position": "A"},
                "control": {"role": "unspecified", "position": "B"},
            },
            bootstrap_iterations=4,
        )
        assert [row["candidate"] for row in diagnosis["ranking"]] == [
            "witness",
            "control",
        ]
        assert all(row["valid_bins"] == 97 for row in diagnosis["ranking"])
        assert len(diagnosis["decision_ids"]) == 2
        record_diagnosis_decision(
            controller,
            diagnosis["decision_ids"][0],
            "candidate",
            "Common-band score and coupling evidence are reproducible.",
        )
        project_path = tmp_path / "diagnosis.gwxproj"
        controller.save_workspace(project_path)
        controller.open_workspace(project_path)
        controller.restore_workspace(controller.review_restore(), confirmed=True)
        controller.project.validate()
        assert diagnosis["decision_ids"][0] in controller.project.comparison_decisions
        script = tmp_path / "diagnosis.py"
        controller.export_script(script, targets=tuple(diagnosis["decision_ids"]))
        subprocess.run(
            [sys.executable, "-I", str(script)], cwd=tmp_path, check=True, timeout=180
        )
    finally:
        controller.finalize_workspace(clean=True)
