"""Independent S2 mock, reference, and fixed GWexpy API contracts."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import numpy as np
import pytest
from astropy import units as u
from gwexpy.timeseries import TimeSeriesDict

from examples.s2_diagnosis_reference import (
    BAND_HZ,
    CENTER_HZ,
    FWHM_HZ,
    INJECTION_S,
    RATE_HZ,
    SEED,
    TOTAL_S,
    fixed_api_probe,
    measurement,
    write_reference,
)


@pytest.fixture(scope="module")
def reference(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict, dict]:
    """Generate one complete S2 reference artifact for this module."""

    destination = tmp_path_factory.mktemp("s2") / "reference"
    write_reference(destination)
    arrays = dict(np.load(destination / "spectra.npz", allow_pickle=False))
    manifest = json.loads((destination / "reference.json").read_text())
    return destination, arrays, manifest


def test_mock_shape_units_and_windows(reference: tuple[Path, dict, dict]) -> None:
    """The saved mock has the fixed coordinates, units, and named sections."""

    destination, _, manifest = reference
    channels = TimeSeriesDict.read(str(destination / "measurement.h5"), format="hdf5")
    assert set(channels) == {"main", "witness", "control"}
    assert manifest["seed"] == SEED
    assert manifest["time_gps_s"]["background"] == [1400000000, 1400000256]
    assert manifest["time_gps_s"]["injection"] == [1400000256, 1400000512]
    assert manifest["channel_metadata"]["witness"]["display_name"] == "channel_b"
    assert manifest["channel_metadata"]["witness"]["role"] == "auxiliary witness"
    assert manifest["channel_metadata"]["control"]["position"] == "auxiliary position B"
    for name, channel in channels.items():
        assert channel.unit == u.Unit(manifest["channels"][name])
        assert channel.sample_rate.to_value("Hz") == RATE_HZ
        assert channel.t0.to_value("s") == 1400000000
        assert len(channel) == TOTAL_S * RATE_HZ


def test_truth_recovery_and_candidate_ranking(
    reference: tuple[Path, dict, dict],
) -> None:
    """The independent evidence recovers the known peak and witness gain."""

    _, arrays, manifest = reference
    truth = manifest["truth"]
    assert truth["center_hz"] == CENTER_HZ
    assert truth["fwhm_hz"] == FWHM_HZ
    evidence = manifest["evidence"]
    assert evidence["ranking"] == ["witness", "control"]
    witness = evidence["coupling"]["witness"]
    control = evidence["coupling"]["control"]
    assert witness["valid_bins"] >= 90
    assert abs(witness["ratio_median"] - 2.0) < 0.15
    assert witness["score"] > 0.7
    assert control["score"] < 0.2
    assert arrays["coupling_witness_valid"].dtype == np.bool_
    chirp = evidence["chirp"]
    assert chirp["frames"] >= 20
    assert chirp["fraction_within_3hz"] >= 0.75
    assert chirp["trajectory_correlation"] >= 0.8
    fit = evidence["fit"]
    calibration = evidence["fit_calibration"]
    assert abs(fit["center_hz"] - CENTER_HZ) <= calibration["acceptance_center_abs_hz"]
    assert abs(fit["fwhm_hz"] - FWHM_HZ) <= calibration["acceptance_fwhm_abs_hz"]
    assert calibration["fwhm_abs_max_hz"] < calibration["acceptance_fwhm_abs_hz"]


def test_reference_array_grid_and_residual_contract(
    reference: tuple[Path, dict, dict],
) -> None:
    """PSD/coherence arrays use one shared grid and preserve finite bins."""

    _, arrays, manifest = reference
    frequencies = arrays["frequency_hz"]
    band = (frequencies >= BAND_HZ[0]) & (frequencies <= BAND_HZ[1])
    assert np.isclose(frequencies[1] - frequencies[0], 1.0 / 8.0)
    assert np.array_equal(arrays["band_frequency_hz"], frequencies[band])
    for name in ("main", "witness", "control"):
        assert arrays[f"background_{name}_psd"].shape == frequencies.shape
        assert arrays[f"injection_{name}_psd"].shape == frequencies.shape
    assert np.isfinite(arrays["injection_main_psd"][band]).all()
    assert manifest["welch"]["fit_blocks"] == int(INJECTION_S / 8)


def test_fixed_api_probe_records_optional_transforms() -> None:
    """CWT, deterministic HHT/ia2, and coupling APIs are executable."""

    probe = fixed_api_probe()
    assert probe["gwexpy"] == "0.3.0b1"
    assert probe["representative"]["cwt_shape"][1] == 5
    assert probe["representative"]["hht_weight"] == "ia2"
    assert probe["representative"]["hht_emd_method"] == "emd"
    assert probe["representative"]["bruco_rows"] > 0
    assert probe["representative"]["coupling_targets"] == ["control", "main"]
    assert probe["representative"]["coupling_main_valid_bins"] > 0


def test_reference_generator_has_no_studio_import() -> None:
    """The oracle remains independently runnable outside the Studio package."""

    source = Path("examples/s2_diagnosis_reference.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    imported.update(
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    )
    assert all(not name.startswith("gwexpy_studio") for name in imported)


def test_measurement_seed_changes_noise_but_preserves_contract() -> None:
    """Calibration seeds are independent while their coordinates stay fixed."""

    first = measurement(0)
    second = measurement(1)
    assert first["main"].t0 == second["main"].t0
    assert first["main"].sample_rate == second["main"].sample_rate
    assert not np.array_equal(first["main"].value, second["main"].value)
