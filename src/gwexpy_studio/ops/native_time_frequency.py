"""Native CWT magnitude and deterministic HHT/ia2 operations.

The functions in this module are deliberately small, public-API-only wrappers
around GWexpy's optional transforms.  They keep the transform input window
explicit so a CWT and HHT result can be compared on exactly the same native
time coordinates.  The returned :class:`ScientificResult` carries only JSON
safe provenance; the full coordinate arrays remain in the native result.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np

from .native_containers import science_copy, science_kind
from .native_results import ScientificResult
from .values import decode_value

_DEFAULT_MAX_DURATION_S = 64.0


def _decode_option(value: Any) -> Any:
    """Decode a persisted JSON literal when it contains a typed value tag."""
    if isinstance(value, Mapping) and "__type__" in value:
        return decode_value(value)
    if isinstance(value, list):
        return [_decode_option(item) for item in value]
    if isinstance(value, Mapping):
        return {key: _decode_option(item) for key, item in value.items()}
    return value


def _series_window(
    series: Any, params: Mapping[str, Any]
) -> tuple[Any, dict[str, Any]]:
    """Return a bounded copy and the exact native-coordinate window record.

    ``start`` and ``end`` are GPS seconds, with the same half-open semantics as
    the existing crop operation.  A short input may omit both bounds.  Longer
    inputs must provide both bounds, preventing an accidental multi-minute EMD
    or CWT allocation in a worker process.
    """
    if science_kind(series) != "TimeSeries":
        raise TypeError("Time-frequency transforms require a TimeSeries input")
    times = np.asarray(series.times.to_value("s"), dtype=float)
    if times.ndim != 1 or not len(times) or not np.all(np.isfinite(times)):
        raise ValueError("Time-frequency transforms require finite time coordinates")
    if len(times) > 1 and not np.all(np.diff(times) > 0):
        raise ValueError(
            "Time-frequency transforms require increasing time coordinates"
        )
    dt = float(series.dt.to_value("s"))
    if not np.isfinite(dt) or dt <= 0:
        raise ValueError("Time-frequency transforms require a positive sample cadence")

    start = params.get("start")
    end = params.get("end")
    if (start is None) != (end is None):
        raise ValueError("Time-frequency selection requires both start and end")
    if start is None:
        start = float(times[0])
        end = float(times[-1] + dt)
    start = float(start)
    end = float(end)
    if not np.isfinite(start) or not np.isfinite(end) or not start < end:
        raise ValueError("Time-frequency selection requires finite start < end")

    max_duration = float(
        params.get("max_duration", _DEFAULT_MAX_DURATION_S)
        if params.get("max_duration") is not None
        else _DEFAULT_MAX_DURATION_S
    )
    if not np.isfinite(max_duration) or max_duration <= 0:
        raise ValueError("max_duration must be finite and positive")
    if end - start > max_duration + max(dt, 1e-12):
        raise ValueError(
            f"Time-frequency selection is limited to {max_duration:g} seconds"
        )

    span_end = float(times[-1] + dt)
    if start < times[0] or end > span_end:
        raise ValueError(
            f"Time-frequency selection [{start}, {end}) is outside "
            f"the input span [{times[0]}, {span_end}]"
        )
    first = int(np.searchsorted(times, start, side="left"))
    stop = int(np.searchsorted(times, end, side="left"))
    if first >= stop:
        raise ValueError("Time-frequency selection contains no samples")
    selected = science_copy(series[first:stop])
    selected_times = np.asarray(selected.times.to_value("s"), dtype=float)
    return selected, {
        "requested": {"start": start, "end": end},
        "indices": [first, stop],
        "start": float(selected_times[0]),
        "end": float(selected_times[-1] + dt),
        "duration_s": float(len(selected) * dt),
        "sample_count": int(len(selected)),
        "sample_rate_hz": float(1.0 / dt),
        "max_duration_s": max_duration,
    }


def _axis_details(result: Any) -> dict[str, Any]:
    """Describe native map axes without duplicating large coordinate arrays."""
    axes: dict[str, Any] = {}
    for key, attribute, unit in (
        ("time", "times", "s"),
        ("frequency", "frequencies", "Hz"),
    ):
        values = np.asarray(getattr(result, attribute).to_value(unit), dtype=float)
        if not len(values):
            raise ValueError(f"Transform returned an empty {key} axis")
        if not np.all(np.isfinite(values)) or (
            len(values) > 1 and not np.all(np.diff(values) > 0)
        ):
            raise ValueError(f"Transform returned an invalid {key} axis")
        axes[key] = {
            "unit": unit,
            "length": int(len(values)),
            "first": float(values[0]),
            "last": float(values[-1]),
            "regular": bool(
                len(values) < 3
                or np.allclose(np.diff(values), np.diff(values)[0], rtol=0, atol=1e-12)
            ),
        }
    return axes


def _attach_provenance(
    result: Any,
    *,
    method: str,
    params: Mapping[str, Any],
    window: Mapping[str, Any],
    mask: Mapping[str, Any],
) -> None:
    """Attach a lightweight, JSON-safe provenance mapping to a native map."""
    result.attrs = {
        "transform_provenance": {
            "method": method,
            "settings": dict(params),
            "window": dict(window),
            "axes": _axis_details(result),
            "mask": dict(mask),
        }
    }


def _map_details(
    result: Any,
    *,
    method: str,
    params: Mapping[str, Any],
    window: Mapping[str, Any],
    representation: str,
    mask_policy: str,
    edge_samples: int,
) -> dict[str, Any]:
    """Build stable execution details for project persistence and replay."""
    values = np.asarray(result.value)
    finite = np.isfinite(values)
    edge = max(0, min(int(edge_samples), values.shape[0] // 2))
    valid = finite.copy()
    if edge:
        valid[:edge, :] = False
        valid[-edge:, :] = False
    valid_count = int(np.count_nonzero(valid))
    details = {
        "method": method,
        "representation": representation,
        "unit": str(result.unit),
        "window": dict(window),
        "axes": _axis_details(result),
        "mask": {
            "policy": mask_policy,
            "shape": [int(size) for size in values.shape],
            "finite_count": int(np.count_nonzero(finite)),
            "valid_count": valid_count,
            "invalid_count": int(valid.size - valid_count),
            "edge_exclusion_samples": edge,
            "edge_exclusion_s": float(
                edge * window["duration_s"] / window["sample_count"]
            ),
        },
        "settings": dict(params),
    }
    _attach_provenance(
        result,
        method=method,
        params=params,
        window=window,
        mask=details["mask"],
    )
    return details


def _cwt_magnitude(series: Any, params: Mapping[str, Any]) -> Any:
    """Run GWexpy CWT and return a magnitude-valued Spectrogram."""
    from gwpy.spectrogram import Spectrogram

    frequencies = _decode_option(params.get("frequencies"))
    if frequencies is None:
        raise ValueError("CWT requires an explicit frequency grid")
    frequency_values = np.asarray(
        getattr(frequencies, "value", frequencies), dtype=float
    )
    if frequency_values.ndim != 1 or len(frequency_values) < 2:
        raise ValueError("CWT frequency grid must contain at least two values")
    if not np.all(np.isfinite(frequency_values)) or np.any(frequency_values <= 0):
        raise ValueError("CWT frequencies must be finite and positive")
    wavelet = str(params.get("wavelet", "cmor1.5-1.0"))
    kwargs: dict[str, Any] = {
        "frequencies": frequencies,
        "wavelet": wavelet,
        "detrend": bool(params.get("detrend", False)),
        "output": "spectrogram",
    }
    if params.get("chunk_size") is not None:
        chunk_size = int(params["chunk_size"])
        if chunk_size < 1:
            raise ValueError("chunk_size must be positive")
        kwargs["chunk_size"] = chunk_size
    native = series.cwt(**kwargs)
    if not hasattr(native, "value"):
        coefficients, native_frequencies = native
        native = Spectrogram(
            np.asarray(coefficients).T,
            times=series.times,
            frequencies=native_frequencies,
            unit=series.unit,
            name=series.name,
            channel=series.channel,
            epoch=series.epoch,
        )
    return Spectrogram(
        np.abs(np.asarray(native.value)),
        times=native.times,
        frequencies=native.frequencies,
        unit=series.unit,
        name=(series.name + " CWT magnitude") if series.name else "CWT magnitude",
        channel=series.channel,
        epoch=native.epoch,
    )


def _hht_ia2(series: Any, params: Mapping[str, Any]) -> Any:
    """Run deterministic EMD HHT with ia2 weighting and dropped invalid IF."""
    from gwpy.spectrogram import Spectrogram

    emd_kwargs = _decode_option(params.get("emd_kwargs", {})) or {}
    hilbert_kwargs = _decode_option(params.get("hilbert_kwargs", {})) or {}
    if not isinstance(emd_kwargs, Mapping) or not isinstance(hilbert_kwargs, Mapping):
        raise TypeError("EMD and Hilbert settings must be mappings")
    kwargs: dict[str, Any] = {
        "emd_method": "emd",
        "emd_kwargs": dict(emd_kwargs),
        "hilbert_kwargs": dict(hilbert_kwargs),
        "output": "spectrogram",
        "n_bins": int(params.get("n_bins", 100)),
        "weight": "ia2",
        "if_policy": "drop",
        "finite_only": bool(params.get("finite_only", True)),
    }
    if kwargs["n_bins"] < 2:
        raise ValueError("HHT n_bins must be at least two")
    for key in ("fmin", "fmax"):
        value = params.get(key)
        if value is not None:
            kwargs[key] = float(value)
    freq_bins = _decode_option(params.get("freq_bins"))
    if freq_bins is not None:
        values = np.asarray(getattr(freq_bins, "value", freq_bins), dtype=float)
        if values.ndim != 1 or len(values) < 3 or not np.all(np.diff(values) > 0):
            raise ValueError("HHT freq_bins must be strictly increasing edges")
        kwargs["freq_bins"] = freq_bins
    result = series.hht(**kwargs)
    # HHTSpectrogram is a GWexpy-specific subclass that the Studio native
    # object contract intentionally does not expose.  Retain its values,
    # coordinates, and m² unit in the portable Spectrogram family.
    return Spectrogram(
        np.asarray(result.value),
        times=result.times,
        frequencies=result.frequencies,
        unit=result.unit,
        name=(series.name + " HHT ia2") if series.name else "HHT ia2",
        channel=series.channel,
        epoch=result.epoch,
    )


def science_time_frequency(
    operation: str, inputs: Mapping[str, Any], params: Mapping[str, Any]
) -> ScientificResult:
    """Execute one bounded native CWT/HHT map with explicit provenance."""
    if operation not in ("cwt", "hht"):
        raise ValueError(f"Unsupported time-frequency operation: {operation}")
    series, window = _series_window(inputs["self"], params)
    edge_samples = int(params.get("edge_samples", 0) or 0)
    if edge_samples < 0:
        raise ValueError("edge_samples must be nonnegative")
    if operation == "cwt":
        result = _cwt_magnitude(series, params)
        representation = "magnitude"
        mask_policy = "finite_with_optional_edge_exclusion"
    else:
        result = _hht_ia2(series, params)
        representation = "ia2"
        mask_policy = "finite_instantaneous_frequency_drop"
    details = _map_details(
        result,
        method=operation,
        params=params,
        window=window,
        representation=representation,
        mask_policy=mask_policy,
        edge_samples=edge_samples,
    )
    return ScientificResult(value=result, details=details)

