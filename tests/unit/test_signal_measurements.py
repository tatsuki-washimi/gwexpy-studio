import numpy as np
import pytest
from gwexpy.timeseries import TimeSeries, TimeSeriesDict, TimeSeriesMatrix

from tests.unit.test_signal_science import assert_native_equal, science_apply


@pytest.mark.parametrize(
    ("operation", "params"),
    [
        ("envelope", {"pad": 10}),
        ("instantaneous_phase", {"deg": True, "unwrap": True}),
        ("instantaneous_frequency", {"smooth": 5}),
    ],
)
def test_hilbert_channels_match_native(operation, params):
    t = np.arange(512) / 256
    wave = (2 + np.sin(2 * np.pi * t)) * np.cos(2 * np.pi * 32 * t)
    a = TimeSeries(wave.copy(), dt=1 / 256, t0=1234, unit="m", name="A")
    channels = TimeSeriesDict(A=a, B=2 * a)
    result = science_apply("timeseries." + operation, {"self": channels}, params)
    assert type(result) is TimeSeriesDict
    assert list(result) == list(channels)
    for key, original in channels.items():
        assert_native_equal(result[key], getattr(original, operation)(**params))
    np.testing.assert_array_equal(a.value, wave)


@pytest.mark.parametrize("params", [{"pad": -1}, {"smooth": 0}])
def test_hilbert_rejects_invalid_sample_counts(params):
    with pytest.raises(ValueError, match="Padding|Smoothing"):
        science_apply(
            "timeseries.instantaneous_frequency",
            {"self": TimeSeries(np.ones(16), dt=1)},
            params,
        )


@pytest.mark.parametrize(
    ("component", "expected", "unit"),
    [
        ("amplitude", 2, "m"),
        ("phase", 30, "deg"),
        ("I", np.sqrt(3), "m"),
        ("Q", 1, "m"),
    ],
)
def test_lock_in_recovers_known_carrier(component, expected, unit):
    t = np.arange(530) / 256
    signal = TimeSeries(
        2 * np.cos(2 * np.pi * 16 * t + np.pi / 6),
        dt=1 / 256,
        t0=0,
        unit="m",
    )
    result = science_apply(
        "timeseries.lock_in",
        {"self": signal},
        {"f0": 16, "stride": {"value": 250, "unit": "ms"}, "component": component},
    )
    np.testing.assert_allclose(result.value, np.full(8, expected), atol=1e-10)
    np.testing.assert_array_equal(result.times.value, np.arange(8) / 4)
    assert result.unit.to_string() == unit


def test_lock_in_matrix_preserves_channels_and_changes_cadence():
    wave = np.cos(2 * np.pi * 16 * np.arange(256) / 256)
    matrix = TimeSeriesMatrix(
        np.array([[wave, 3 * wave]]),
        sample_rate=256,
        rows=["sensor"],
        cols=["displacement", "voltage"],
        units=[["m", "V"]],
    )
    result = science_apply(
        "timeseries.lock_in", {"self": matrix}, {"f0": 16, "stride": 0.25}
    )
    assert result.row_keys() == matrix.row_keys()
    assert result.col_keys() == matrix.col_keys()
    assert result.shape == (1, 2, 4)
    assert result.dt.to_value("s") == 0.25
    for index, amplitude in enumerate((1, 3)):
        assert result[0, index].unit == matrix[0, index].unit
        np.testing.assert_allclose(result[0, index].value, amplitude)
