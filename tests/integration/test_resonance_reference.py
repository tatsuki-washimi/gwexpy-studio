"""S1 science acceptance and independent spectral replay on the same saved input."""

import json

import numpy as np
import pytest
from astropy import units as u
from gwexpy.timeseries import TimeSeriesDict

from examples.resonance_reference import write_reference
from gwexpy_studio.ops.registry import REGISTRY
from gwexpy_studio.ops.spec import normalize_params


@pytest.fixture(scope="module")
def reference(tmp_path_factory):
    directory = tmp_path_factory.mktemp("s1") / "reference"
    write_reference(directory)
    with np.load(directory / "spectra.npz", allow_pickle=False) as saved:
        arrays = dict(saved)
    channels = TimeSeriesDict.read(str(directory / "measurement.h5"), format="hdf5")
    manifest = json.loads((directory / "reference.json").read_text())
    return channels, arrays, manifest


def test_truth_recovery_and_channel_identification(reference):
    channels, arrays, manifest = reference
    assert set(channels) == {"main", "witness", "control"}
    for name, series in channels.items():
        assert series.unit == u.Unit(manifest["channels"][name])
        assert series.t0.to_value("s") == 1_400_000_000
        assert series.sample_rate.to_value("Hz") == 512
        assert len(series) == 512 * 512
    estimates = manifest["estimates"]
    assert abs(estimates["center_hz"] - 120) <= 0.1
    assert abs(estimates["fwhm_hz"] - 1.2) <= 0.25
    assert estimates["q_res"] == estimates["center_hz"] / estimates["fwhm_hz"]
    assert estimates["target_to_baseline_band_power"] > 1
    assert estimates["target_mean_witness_coherence"] > 0.7
    assert estimates["target_mean_control_coherence"] < 0.05
    f = arrays["frequency_hz"]
    band = (f >= 114) & (f <= 126)
    np.testing.assert_array_equal(
        arrays["fit_frequency_hz"], np.arange(114, 126.1, 0.125)
    )
    np.testing.assert_allclose(
        arrays["fit_model_psd"] + arrays["fit_residual_psd"],
        arrays["target_main_psd"][band],
    )
    # At the peak witness noise is small; a reversed transfer would be near 0.5.
    gain = arrays["target_transfer_main_over_witness"][f == 120].item()
    assert abs(gain - 2) < 0.1


@pytest.mark.parametrize("name", ["baseline", "target"])
def test_existing_spectral_operations_against_reference(reference, name):
    channels, arrays, manifest = reference
    start, stop = manifest["time_gps_s"][name]
    members = {key: ts.crop(start, stop) for key, ts in channels.items()}
    params = {"fftlength": 8.0, "overlap": 4.0, "window": "hann"}

    def compare(operation, inputs, reference_key, unit, **extra):
        spec = REGISTRY[f"timeseries.{operation}"]
        result = spec.apply(inputs, normalize_params(params | extra, spec=spec))
        np.testing.assert_array_equal(
            result.frequencies.to_value("Hz"), arrays["frequency_hz"]
        )
        assert result.unit == unit
        np.testing.assert_allclose(
            result.value, arrays[f"{name}_{reference_key}"], rtol=1e-9, atol=1e-12
        )

    compare("psd", {"self": members["main"]}, "main_psd", u.m**2 / u.Hz, method="welch")
    for sensor in ("witness", "control"):
        compare(
            "coherence",
            {"self": members[sensor], "other": members["main"]},
            f"{sensor}_coherence",
            u.dimensionless_unscaled,
        )
    compare(
        "transfer_function",
        {"self": members["witness"], "other": members["main"]},
        "transfer_main_over_witness",
        u.m / u.V,
        mode="steady",
        average="mean",
    )
