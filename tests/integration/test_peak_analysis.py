"""Single-peak estimation, immutable alternatives and standalone replay."""

import json
import subprocess
import sys

import numpy as np
import pytest
from gwexpy.frequencyseries import FrequencySeries

from examples.resonance_reference import write_reference
from gwexpy_studio.application.peak_analysis import (
    peak_workspace,
    record_fit_decision,
    run_peak_fit,
)
from gwexpy_studio.application.selection_analysis import (
    compare_selections,
    comparison_psds,
    record_comparison_decision,
)
from gwexpy_studio.application.time_frequency import time_frequency_maps
from gwexpy_studio.application.workspace_controller import WorkspaceController
from gwexpy_studio.errors import OperationError
from gwexpy_studio.ops.native_peak import fit_peak, peak_profile


def test_unresolved_peak_and_invalid_bands():
    f = np.arange(40.0, 61.0)
    psd = FrequencySeries(1e-44 * peak_profile(f, 0.1, 1, 50, 0.75), frequencies=f)
    params = {"low": 40.0, "high": 60.0, "background_model": "constant"}
    result = fit_peak({"self": psd}, params)
    assert result.details["resolution_limited"]
    assert result.details["width"] == pytest.approx(0.75, abs=1e-4)
    with pytest.raises(ValueError, match="no PSD bins"):
        fit_peak({"self": psd}, {**params, "low": 50.1, "high": 50.2})
    with pytest.raises(ValueError, match="free parameters"):
        fit_peak({"self": psd}, {**params, "low": 50.0, "high": 51.0})


def test_nonconvergent_fit_explains_input_and_reason(monkeypatch):
    from types import SimpleNamespace

    import gwexpy.fitting

    minimum = SimpleNamespace(has_reached_call_limit=True, is_above_max_edm=False)
    optimizer = SimpleNamespace(valid=False, fmin=minimum, migrad=lambda: None)
    monkeypatch.setattr(
        gwexpy.fitting,
        "fit_series",
        lambda *args, **kwargs: SimpleNamespace(minuit=optimizer),
    )
    frequency = np.arange(40.0, 61.0)
    psd = FrequencySeries(
        peak_profile(frequency, 0.1, 1, 50, 2),
        frequencies=frequency,
        name="main PSD",
    )
    with pytest.raises(
        ValueError, match="main PSD.*did not converge.*40.0–60.0 Hz.*evaluation limit"
    ):
        fit_peak(
            {"self": psd},
            {"low": 40.0, "high": 60.0, "background_model": "constant"},
        )


def test_peak_branches_and_replay(tmp_path):
    tmp_path = tmp_path / "reference"
    write_reference(tmp_path)
    c = WorkspaceController(recovery=False)
    try:
        (source,) = c.read_io(
            c.inspect_io(
                {
                    "paths": [str(tmp_path / "measurement.h5")],
                    "datatype": "TimeSeriesDict",
                    "format": "hdf5",
                }
            )
        )
        drafts = {
            "time": {"name": "Target", "value": [1400000256, 1400000512]},
            "band": {"name": "Peak", "value": [114.0, 126.0]},
            "channels": {
                "name": "Sensors",
                "value": [{"key": "main"}, {"key": "witness"}, {"key": "control"}],
            },
        }
        maps = time_frequency_maps(c, source.object_id, {"key": "main"}, 4, 16)
        drafts["time"] = {"name": "Baseline", "value": [1400000000, 1400000256]}
        baseline = compare_selections(
            c,
            source.object_id,
            drafts,
            fft={"fftlength": 8, "overlap": 4, "window": "hann"},
        )
        drafts["time"] = {"name": "Target", "value": [1400000256, 1400000512]}
        psd, coh, transfer, control, _ = compare_selections(
            c,
            source.object_id,
            drafts,
            fft={"fftlength": 8, "overlap": 4, "window": "hann"},
        )
        overlay = comparison_psds(c, [baseline[0], psd])
        assert overlay[1]["preview"].values.mean() > overlay[0]["preview"].values.mean()
        assert (
            c.fetch_member_preview_payload(coh).preview.values.mean()
            > c.fetch_member_preview_payload(control).preview.values.mean()
        )
        record_comparison_decision(
            c, coh, "candidate", "Witness coherence exceeds control."
        )
        record_comparison_decision(c, control, "deferred", "Control coherence is weak.")
        params = {"low": 114.0, "high": 126.0, "background_model": "constant"}
        with pytest.raises(OperationError, match="main-channel PSD"):
            run_peak_fit(c, coh, params)
        wide = run_peak_fit(c, psd, params).object_id
        narrow = run_peak_fit(
            c, psd, {"low": 115.01, "high": 124.99, "background_model": "zero"}
        ).object_id
        record_fit_decision(c, wide, "adopted", "Retains the measured noise floor.")
        record_fit_decision(
            c, narrow, "deferred", "Zero background is a sensitivity check."
        )
        before = peak_workspace(c, psd)
        fit, alternative = before["branches"]
        d = fit["details"]
        assert d["center"] == pytest.approx(120.0, abs=0.1)
        assert d["width"] == pytest.approx(1.2, abs=0.25)
        assert d["q_res"] == d["center"] / d["width"]
        assert d["bins"] == 97
        assert alternative["details"]["background"] == 0.0
        assert alternative["details"]["bins"] == 79
        with np.load(tmp_path / "spectra.npz") as ref:
            np.testing.assert_array_equal(
                fit["model"].x_coordinates, ref["fit_frequency_hz"]
            )
            np.testing.assert_allclose(
                fit["model"].values + fit["residual"].values,
                ref["fit_model_psd"] + ref["fit_residual_psd"],
                rtol=1e-9,
                atol=1e-12,
            )
        path = tmp_path / "fits.gwxproj"
        c.save_workspace(path)
        c.open_workspace(path)
        c.restore_workspace(c.review_restore(), confirmed=True)
        assert (
            c.project.comparison_decisions[coh]["reason"]
            == "Witness coherence exceeds control."
        )
        assert c.project.comparison_decisions[control]["status"] == "deferred"
        after = peak_workspace(c, psd)
        script = tmp_path / "fits.py"
        c.export_script(script)
        with script.open("a", encoding="utf-8") as stream:
            for oid in (*baseline, psd, coh, transfer, control):
                var = oid.replace("-", "_")
                stream.write(
                    f"\nnp.savez('{var}.npz', values={var}.value, "
                    f"f={var}.frequencies.value, unit=str({var}.unit))\n"
                )
            for key in ("spectrogram", "energy"):
                var = maps[key].ref.object_id.replace("-", "_")
                stream.write(
                    f"\nnp.savez('{var}.npz', values={var}.value, "
                    f"time={var}.times.value, f={var}.frequencies.value, "
                    f"unit=str({var}.unit))\n"
                )
            for oid in (coh, control):
                var = oid.replace("-", "_")
                decision = dict(c.project.comparison_decisions[oid])
                stream.write(f"\nassert {var}_decision == {decision!r}\n")
            for b in after["branches"]:
                var = b["id"].replace("-", "_")
                stream.write(
                    f"\nnp.savez('{var}.npz', model={var}['model'].value, "
                    f"residual={var}['residual'].value, "
                    f"f={var}['model'].frequencies.value, "
                    f"unit=str({var}['model'].unit))\n"
                    f"import json\nfrom pathlib import Path\n"
                    f"Path('{var}.json').write_text(json.dumps("
                    f"[{var}_fit.details, {var}_decision]))\n"
                )
        subprocess.run(
            [sys.executable, "-I", str(script)], cwd=tmp_path, check=True, timeout=90
        )
        for oid in (*baseline, psd, coh, transfer, control):
            var = oid.replace("-", "_")
            restored = c.fetch_member_preview_payload(oid).preview
            with np.load(tmp_path / f"{var}.npz") as replay:
                assert replay["unit"].item() == restored.unit
                np.testing.assert_array_equal(replay["f"], restored.x_coordinates)
                np.testing.assert_allclose(
                    replay["values"], restored.values, rtol=1e-9, atol=1e-12
                )
        restored_maps = time_frequency_maps(c, source.object_id, {"key": "main"}, 4, 16)
        for key in ("spectrogram", "energy"):
            restored = restored_maps[key]
            var = restored.ref.object_id.replace("-", "_")
            assert restored.ref == maps[key].ref
            with np.load(tmp_path / f"{var}.npz") as replay:
                assert replay["unit"].item() == restored.unit
                np.testing.assert_array_equal(replay["time"], restored.x_coordinates)
                np.testing.assert_array_equal(replay["f"], restored.y_coordinates)
                np.testing.assert_allclose(
                    replay["values"], restored.values, rtol=1e-9, atol=1e-12
                )
        for original, restored in zip(
            before["branches"], after["branches"], strict=True
        ):
            var = original["id"].replace("-", "_")
            details, decision = json.loads((tmp_path / f"{var}.json").read_text())
            assert decision == original["decision"] == restored["decision"]
            for key in ("center", "width", "q_res", "background", "height"):
                for actual in (details[key], restored["details"][key]):
                    assert actual == pytest.approx(
                        original["details"][key], rel=1e-9, abs=1e-12
                    )
            with np.load(tmp_path / f"{var}.npz") as independent:
                assert independent["unit"].item() == original["model"].unit
                for key in ("model", "residual"):
                    np.testing.assert_array_equal(
                        independent["f"], original[key].x_coordinates
                    )
                    for actual in (independent[key], restored[key].values):
                        np.testing.assert_allclose(
                            actual, original[key].values, rtol=1e-9, atol=1e-12
                        )
    finally:
        c.finalize_workspace(clean=True)
