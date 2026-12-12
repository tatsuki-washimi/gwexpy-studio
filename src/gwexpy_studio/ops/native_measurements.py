"""Amplitude, phase and frequency measurements on independent channels."""

from collections.abc import Mapping
from typing import Any

from .native_containers import science_kind, science_map


def science_hilbert(
    operation: str, inputs: Mapping[str, Any], params: Mapping[str, Any]
) -> Any:
    """Measure amplitude, phase or frequency with GWexpy's public methods."""
    if operation not in ("envelope", "instantaneous_phase", "instantaneous_frequency"):
        raise ValueError(f"Unsupported Hilbert measurement: {operation}")
    kwargs = {key: value for key, value in params.items() if value is not None}
    if kwargs.get("pad", 0) < 0:
        raise ValueError("Padding must be nonnegative")
    if kwargs.get("smooth", 1) < 1:
        raise ValueError("Smoothing window must contain at least one sample")

    def measure(leaf: Any) -> Any:
        if science_kind(leaf) != "TimeSeries":
            raise TypeError("Hilbert measurements require TimeSeries input")
        return getattr(leaf, operation)(**kwargs)

    return science_map(inputs["self"], measure)


def science_lock_in(
    operation: str, inputs: Mapping[str, Any], params: Mapping[str, Any]
) -> Any:
    """Measure a carrier using stride-averaged native lock-in demodulation."""
    component = params.get("component", "amplitude")
    if operation != "lock_in" or component not in ("amplitude", "phase", "I", "Q"):
        raise ValueError("Unsupported lock-in measurement")
    stride = params["stride"]
    frequency = params["f0"]
    output = "iq" if component in ("I", "Q") else "amp_phase"

    def measure(leaf: Any) -> Any:
        if science_kind(leaf) != "TimeSeries":
            raise TypeError("Lock-in measurements require TimeSeries input")
        if not 0 < frequency < leaf.sample_rate.to_value("Hz") / 2:
            raise ValueError("Reference frequency must be positive and below Nyquist")
        if not leaf.dt.to_value("s") <= stride <= leaf.duration.to_value("s"):
            raise ValueError("Stride must span at least one sample and fit the input")
        pair = leaf.lock_in(f0=frequency, stride=stride, output=output, deg=True)
        result = pair[1 if component in ("phase", "Q") else 0]
        if component == "amplitude":
            # GWexpy 0.3.0b1 drops the input unit on stride-averaged magnitude.
            result.override_unit(leaf.unit)
        return result

    return science_map(inputs["self"], measure)
