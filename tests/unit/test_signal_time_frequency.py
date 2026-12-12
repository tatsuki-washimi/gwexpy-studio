"""Native CWT/HHT maps share a bounded window and replay exactly."""

from __future__ import annotations

import ast

import numpy as np
from gwexpy.timeseries import TimeSeries

from gwexpy_studio.export.standalone_sources import native_helper_source
from gwexpy_studio.ops.registry import REGISTRY
from gwexpy_studio.ops.spec import normalize_params


def _chirp() -> TimeSeries:
    rate = 256.0
    time = np.arange(int(rate * 8.0), dtype=float) / rate
    values = np.sin(2.0 * np.pi * (40.0 * time + 20.0 * time**2 / 8.0))
    return TimeSeries(values, t0=1000.0, sample_rate=rate, unit="m", name="chirp")


def _params(operation: str) -> dict[str, object]:
    if operation == "timeseries.cwt":
        return {
            "frequencies": np.linspace(30.0, 80.0, 101).tolist(),
            "start": 1000.0,
            "end": 1008.0,
        }
    return {
        "n_bins": 50,
        "fmin": 30.0,
        "fmax": 80.0,
        "emd_kwargs": {"max_imf": 4, "sift_max_iter": 100},
        "start": 1000.0,
        "end": 1008.0,
    }


def test_cwt_magnitude_and_hht_ia2_follow_fixture_chirp() -> None:
    series = _chirp()
    for operation in ("timeseries.cwt", "timeseries.hht"):
        spec = REGISTRY[operation]
        result = spec.apply(
            {"self": series}, normalize_params(_params(operation), spec=spec)
        )
        values = np.asarray(result.value.value)
        ridge = result.value.frequencies.to_value("Hz")[np.argmax(values, axis=1)]
        expected = 40.0 + 5.0 * np.arange(len(ridge), dtype=float) / 256.0
        # EMD's Hilbert envelopes have boundary artefacts; its interior ridge is
        # the scientifically relevant portion and remains strongly correlated.
        interior = slice(len(ridge) // 4, -len(ridge) // 4)
        assert np.corrcoef(ridge[interior], expected[interior])[0, 1] > 0.75
        assert np.median(np.abs(ridge[interior] - expected[interior])) < 12.0
        assert result.details["window"]["indices"] == [0, len(series)]
        assert result.details["axes"]["time"]["unit"] == "s"
        assert result.details["axes"]["frequency"]["unit"] == "Hz"
        assert result.details["mask"]["valid_count"] > 0
        assert result.value.attrs["transform_provenance"]["method"] == (
            operation.removeprefix("timeseries.")
        )


def test_bounded_window_rejects_unbounded_long_input() -> None:
    long_series = TimeSeries(np.zeros(256 * 65), sample_rate=256.0, t0=1000.0)
    spec = REGISTRY["timeseries.cwt"]
    with np.testing.assert_raises(ValueError):
        spec.apply(
            {"self": long_series},
            normalize_params(
                {"frequencies": [20.0, 30.0]},
                spec=spec,
            ),
        )


def test_time_frequency_standalone_source_replays_axes_and_units() -> None:
    source = native_helper_source()
    ast.parse(source)
    assert "gwexpy_studio" not in source
    namespace = {"__name__": "__main__"}
    exec(source, namespace)
    series = _chirp()
    for operation in ("cwt", "hht"):
        operation_id = "timeseries." + operation
        spec = REGISTRY[operation_id]
        params = normalize_params(_params(operation_id), spec=spec)
        native = spec.apply({"self": series}, params).value
        replay = namespace["science_time_frequency"](
            operation, {"self": series}, params
        ).value
        np.testing.assert_array_equal(replay.times.value, native.times.value)
        np.testing.assert_array_equal(
            replay.frequencies.value, native.frequencies.value
        )
        np.testing.assert_allclose(replay.value, native.value, rtol=0.0, atol=0.0)
        assert str(replay.unit) == str(native.unit)

