"""Scientific contracts for the common S2 PSD and four fit conditions."""

from __future__ import annotations

import subprocess
import sys

import numpy as np
from gwexpy.frequencyseries import FrequencySeries, FrequencySeriesDict
from gwexpy.timeseries import TimeSeries
from scipy import signal
from scipy.optimize import curve_fit

from gwexpy_studio.application.peak_analysis import (
    record_fit_decision,
    run_block_mean_psd,
    run_resonance_comparison,
)
from gwexpy_studio.application.workspace_controller import WorkspaceController
from gwexpy_studio.export.standalone_sources import native_helper_source
from gwexpy_studio.ops.native_peak import (
    fit_resonance_comparison,
    peak_profile,
)
from gwexpy_studio.ops.native_psd import block_mean_psd
from gwexpy_studio.ops.registry import REGISTRY


def test_block_mean_psd_uses_common_bins_and_scipy_mean() -> None:
    rng = np.random.default_rng(12001)
    rate = 128.0
    block_s = 2.0
    blocks = 5
    values = rng.normal(size=int(rate * block_s * blocks))
    series = TimeSeries(values, sample_rate=rate, unit="m", name="main")

    result = block_mean_psd(
        {"self": series}, {"fftlength": block_s, "overlap": 0.0, "window": "hann"}
    )
    mean = result.value["psd"]
    sem = result.value["sem"]
    scipy_blocks = []
    for index in range(blocks):
        frequencies, psd = signal.welch(
            values[index * int(rate * block_s) : (index + 1) * int(rate * block_s)],
            fs=rate,
            window="hann",
            nperseg=int(rate * block_s),
            noverlap=0,
            detrend="constant",
        )
        scipy_blocks.append(psd)
    scipy_blocks = np.asarray(scipy_blocks)
    np.testing.assert_array_equal(mean.frequencies.to_value("Hz"), frequencies)
    np.testing.assert_allclose(
        mean.value, scipy_blocks.mean(axis=0), rtol=1e-12, atol=1e-14
    )
    np.testing.assert_allclose(
        sem.value,
        scipy_blocks.std(axis=0, ddof=1) / np.sqrt(blocks),
        rtol=1e-12,
        atol=1e-14,
    )
    assert result.details["block_count"] == blocks
    assert str(mean.unit) == "m2 / Hz"
    assert np.array_equal(mean.frequencies, sem.frequencies)


def test_four_lorentzian_conditions_have_covariance_q_and_deltas() -> None:
    rng = np.random.default_rng(4)
    frequencies = np.arange(108.0, 132.0, 0.125)
    truth = (2.0e-44, 2.0e-42, 120.0, 1.2)
    observed = np.maximum(
        peak_profile(frequencies, *truth) + rng.normal(0.0, 1.0e-44, len(frequencies)),
        0.0,
    )
    sem = np.full(len(frequencies), 1.0e-44)
    psd = FrequencySeries(observed, frequencies=frequencies, unit="m2 / Hz")
    sem_series = FrequencySeries(sem, frequencies=frequencies, unit="m2 / Hz")
    result = fit_resonance_comparison(
        {"self": FrequencySeriesDict({"psd": psd, "sem": sem_series})},
        {"low": 112.0, "high": 128.0},
    )

    branches = result.details["branches"]
    assert set(branches) == {
        "constant_unweighted",
        "constant_absolute_sem",
        "linear_unweighted",
        "linear_absolute_sem",
    }
    for name, details in branches.items():
        assert details["status"] == "converged"
        covariance = np.asarray(details["covariance"])
        np.testing.assert_allclose(covariance, covariance.T, atol=1e-60)
        scale = max(float(np.max(np.abs(np.linalg.eigvalsh(covariance)))), 1e-300)
        assert np.min(np.linalg.eigvalsh(covariance)) >= -scale * 1e-8
        assert details["q_std_err"] >= 0
        assert details["residual_rms"] >= 0
        assert details["unit"] == "m2 / Hz"
        assert details["same_bins"] if "same_bins" in details else True
    assert result.details["same_bins"] is True
    assert result.value["constant_unweighted_model"].unit == psd.unit
    assert branches["linear_absolute_sem"]["delta_from_baseline"]["slope"] is None

    # The weighted constant branch is independently checked with SciPy's
    # bounded absolute-sigma least squares oracle on exactly the same bins.
    selected = (frequencies >= 112.0) & (frequencies <= 128.0)
    scale = 1e-42
    oracle_scaled, oracle_cov_scaled = curve_fit(
        peak_profile,
        frequencies[selected],
        observed[selected] / scale,
        p0=(truth[0] / scale, truth[1] / scale, truth[2], truth[3]),
        sigma=sem[selected] / scale,
        absolute_sigma=True,
        bounds=(
            [0.0, 0.0, 112.0, np.finfo(float).tiny],
            [np.inf, np.inf, 128.0, np.inf],
        ),
    )
    oracle = np.asarray(
        [
            oracle_scaled[0] * scale,
            oracle_scaled[1] * scale,
            oracle_scaled[2],
            oracle_scaled[3],
        ]
    )
    transform = np.diag([scale, scale, 1.0, 1.0])
    oracle_cov = transform @ oracle_cov_scaled @ transform
    actual = branches["constant_absolute_sem"]["parameters"]
    np.testing.assert_allclose(
        [actual["background"], actual["height"], actual["center"], actual["width"]],
        oracle,
        rtol=3e-5,
        atol=1e-46,
    )
    np.testing.assert_allclose(
        np.diag(np.asarray(branches["constant_absolute_sem"]["covariance"])),
        np.diag(oracle_cov),
        rtol=3e-3,
        atol=1e-60,
    )


def test_invalid_sem_only_marks_weighted_branches_failed() -> None:
    frequencies = np.arange(110.0, 130.0, 0.25)
    psd = FrequencySeries(
        peak_profile(frequencies, 1e-44, 2e-42, 120.0, 1.2),
        frequencies=frequencies,
        unit="m2 / Hz",
    )
    sem = FrequencySeries(
        np.ones(len(frequencies)) * 1e-44,
        frequencies=frequencies,
        unit=psd.unit,
    )
    missing = fit_resonance_comparison({"self": psd}, {})
    for name in ("constant_absolute_sem", "linear_absolute_sem"):
        assert "SEM" in missing.details["branches"][name]["failure_reason"]
    sem.value[3] = 0.0
    result = fit_resonance_comparison(
        {"self": FrequencySeriesDict({"psd": psd, "sem": sem})},
        {"low": 110.0, "high": 130.0},
    )
    assert result.details["branches"]["constant_unweighted"]["status"] == "converged"
    assert result.details["branches"]["linear_unweighted"]["status"] == "converged"
    for name in ("constant_absolute_sem", "linear_absolute_sem"):
        branch = result.details["branches"][name]
        assert branch["status"] == "failed"
        assert "SEM" in branch["failure_reason"]


def test_s2_operations_are_registered_and_standalone_helpers_compile() -> None:
    assert "timeseries.block_psd" in REGISTRY
    assert "fit.resonance_compare" in REGISTRY
    source = native_helper_source()
    compile(source, "standalone-native-helpers", "exec")
    assert "block_mean_psd" in source
    assert "fit_resonance_comparison" in source


def test_four_branch_ids_keep_independent_decisions_through_reload_and_export(
    tmp_path,
) -> None:
    from examples.resonance_reference import write_reference

    root = tmp_path / "reference"
    write_reference(root)
    controller = WorkspaceController(recovery=False)
    try:
        inspection = controller.inspect_io(
            {
                "paths": [str(root / "measurement.h5")],
                "datatype": "TimeSeriesDict",
                "format": "hdf5",
            }
        )
        (source,) = controller.read_io(inspection)
        main = controller._gesture(
            "Extract main channel",
            lambda: controller._materialize_handle(
                {"object_id": source.object_id, "selector": {"key": "main"}}
            ),
            lambda object_id: (object_id,),
        )
        # The reference contains 64 complete eight-second blocks.  Keeping the
        # full source here also exercises replay of the extraction ancestry.
        common = run_block_mean_psd(
            controller,
            main,
            {"fftlength": 8.0, "overlap": 0.0, "window": "hann"},
        ).object_id
        comparison = run_resonance_comparison(
            controller,
            common,
            {"low": 114.0, "high": 126.0},
        )
        branch_ids = comparison["branches"]
        assert set(branch_ids) == {
            "constant_unweighted",
            "constant_absolute_sem",
            "linear_unweighted",
            "linear_absolute_sem",
        }
        assert len(set(branch_ids.values())) == 4
        record_fit_decision(
            controller,
            branch_ids["constant_unweighted"],
            "adopted",
            "Baseline condition is the reference branch.",
        )
        record_fit_decision(
            controller,
            branch_ids["linear_absolute_sem"],
            "deferred",
            "Linear absolute-SEM branch is retained for sensitivity review.",
        )
        from gwexpy_studio.application.peak_analysis import (
            resonance_comparison_workspace,
        )

        partial = run_resonance_comparison(
            controller,
            common,
            {
                "low": 114.0,
                "high": 126.0,
                "settings": {"constant_unweighted": {"width": -1.0}},
            },
        )
        assert len(partial["branches"]) == 3
        assert "width" in partial["failures"]["constant_unweighted"]
        path = tmp_path / "s2.gwxproj"
        controller.save_workspace(path)
        controller.open_workspace(path)
        controller.restore_workspace(controller.review_restore(), confirmed=True)
        assert (
            controller.project.fit_decisions[branch_ids["constant_unweighted"]][
                "status"
            ]
            == "adopted"
        )
        assert (
            controller.project.fit_decisions[branch_ids["linear_absolute_sem"]][
                "status"
            ]
            == "deferred"
        )
        reopened = resonance_comparison_workspace(controller, common)
        assert reopened["failures"] == partial["failures"]
        original = resonance_comparison_workspace(
            controller, branch_ids["constant_unweighted"]
        )
        assert original["branch_ids"] == branch_ids
        for branch, object_id in branch_ids.items():
            operation = controller.project.graph.producer_of(object_id)
            assert operation is not None
            assert operation.operation_id == "fit.resonance_condition"
            assert operation.params["branch"] == branch
        script = tmp_path / "s2.py"
        controller.export_script(script, targets=tuple(branch_ids.values()))
        subprocess.run(
            [sys.executable, "-I", str(script)],
            cwd=tmp_path,
            check=True,
            timeout=120,
        )
    finally:
        controller.finalize_workspace(clean=True)
