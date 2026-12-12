"""BruCo ranking and candidate coupling evidence.

The functions in this module deliberately keep the scientific arrays native.
Only scalar provenance is returned in :class:`ScientificResult.details`; the
frequency grids, upper limits, and validity masks are typed
``FrequencySeries`` members of the result.  This makes a saved execution
replayable without putting large arrays in the v3 JSON document.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np

from .native_results import ScientificResult
from .values import decode_value


def _decoded(value: Any) -> Any:
    """Decode a JSON parameter while accepting already-decoded test values."""
    if isinstance(value, Mapping) and "__type__" in value:
        return decode_value(value)
    return value


def _float_pair(value: Any, label: str) -> tuple[float, float]:
    """Read a finite increasing pair from a JSON parameter."""
    value = _decoded(value)
    if isinstance(value, Mapping) and "value" in value:
        value = value["value"]
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{label} must contain two values")
    low, high = (float(item) for item in value)
    if not np.isfinite((low, high)).all() or low >= high:
        raise ValueError(f"{label} must be finite and increasing")
    return low, high


def _selection(params: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    """Resolve one frozen Selection record from the operation parameters."""
    selections = params.get("selections")
    if isinstance(selections, Mapping):
        candidate = selections.get(name)
        if isinstance(candidate, Mapping):
            return candidate
    aliases = {
        "background": ("background_selection", "time_background"),
        "injection": ("injection_selection", "time_injection"),
        "band": ("band_selection", "frequency_band"),
        "channels": ("channels_selection",),
    }
    for alias in aliases.get(name, ()):
        candidate = params.get(alias)
        if isinstance(candidate, Mapping):
            return candidate
    raise ValueError(f"Missing frozen {name} selection")


def _selection_values(
    params: Mapping[str, Any],
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Return background and injection GPS boundaries."""
    background = _selection(params, "background")
    injection = _selection(params, "injection")
    try:
        background_value = _float_pair(background["value"], "background selection")
        injection_value = _float_pair(injection["value"], "injection selection")
    except KeyError as exc:
        raise ValueError("Frozen time selections must contain value") from exc
    return background_value, injection_value


def _channel_names(params: Mapping[str, Any]) -> tuple[str, str]:
    """Return neutral target/candidate channel keys.

    Channel labels are data, not inferred roles.  The caller may provide a
    member selector, but the native GWexpy APIs operate on string dictionary
    keys, so this operation accepts the key form at execution time.
    """

    def read(name: str, aliases: tuple[str, ...]) -> str:
        value = params.get(name)
        if value is None:
            for alias in aliases:
                value = params.get(alias)
                if value is not None:
                    break
        if isinstance(value, Mapping):
            value = value.get("key")
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a nonempty channel key")
        return value

    return (
        read("target_channel", ("target",)),
        read("candidate_channel", ("candidate", "witness")),
    )


def _windows(series: Any, params: Mapping[str, Any]) -> tuple[Any, Any]:
    """Extract synchronized background and injection windows from a channel."""
    background, injection = _selection_values(params)
    times = np.asarray(series.times.to_value("s"), dtype=float)
    if times.ndim != 1 or not len(times) or not np.all(np.isfinite(times)):
        raise ValueError("Input channel has no finite time axis")
    result = []
    for low, high in (background, injection):
        start = int(np.searchsorted(times, low, side="left"))
        stop = int(np.searchsorted(times, high, side="left"))
        if start >= stop or stop > len(times):
            raise ValueError("Selection contains no samples on the input channel")
        result.append(series[start:stop].copy())
    if result[0].shape != result[1].shape:
        raise ValueError("Background and injection selections must have equal length")
    return result[0], result[1]


def _channel(container: Any, name: str) -> Any:
    """Resolve a dictionary member while providing a useful error."""
    try:
        return container[name]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Channel {name!r} is not present in the measurement") from exc


def _frequency_series(
    value: np.ndarray, frequencies: np.ndarray, *, unit: Any, name: str
) -> Any:
    """Construct a detached FrequencySeries with an explicit grid."""
    from gwexpy.frequencyseries import FrequencySeries

    result = FrequencySeries(
        np.asarray(value),
        frequencies=np.asarray(frequencies, dtype=float),
        unit=unit,
        name=name,
    )
    return result


def _fft_params(params: Mapping[str, Any]) -> tuple[float, float]:
    fftlength = float(params.get("fftlength", 8.0))
    overlap = float(params.get("overlap", 0.0))
    if (
        not np.isfinite((fftlength, overlap)).all()
        or fftlength <= 0
        or not 0 <= overlap < fftlength
    ):
        raise ValueError(
            "fftlength must be positive and overlap must be in [0, fftlength)"
        )
    return fftlength, overlap


def _band(params: Mapping[str, Any]) -> tuple[float, float]:
    try:
        return _float_pair(_selection(params, "band")["value"], "frequency band")
    except KeyError as exc:
        raise ValueError("Frozen band selection must contain value") from exc


def _neutral_metadata(params: Mapping[str, Any], candidate: str) -> dict[str, str]:
    """Return explicit role/position metadata without name-based inference."""
    metadata = params.get("channel_metadata", {})
    metadata = _decoded(metadata)
    item = metadata.get(candidate, {}) if isinstance(metadata, Mapping) else {}
    if not isinstance(item, Mapping):
        raise ValueError("channel_metadata entries must be objects")
    role = item.get("role", "unspecified")
    position = item.get("position", "unspecified")
    if (
        not isinstance(role, str)
        or not role.strip()
        or not isinstance(position, str)
        or not position.strip()
    ):
        raise ValueError(
            "candidate role and position metadata must be nonempty strings"
        )
    return {"role": role.strip(), "position": position.strip()}


def _bruco_arrays(
    target: Any, candidate: Any, params: Mapping[str, Any]
) -> tuple[np.ndarray, np.ndarray]:
    """Compute one candidate's BruCo coherence and projection arrays."""
    from gwexpy.analysis.bruco import Bruco
    from gwexpy.timeseries import TimeSeriesDict

    fftlength, overlap = _fft_params(params)
    target_name, candidate_name = _channel_names(params)
    target = target.copy()
    candidate = candidate.copy()
    target.name = target_name
    candidate.name = candidate_name
    # GWexpy's Bruco uses ``excluded_channels`` to constrain the auxiliary
    # whitelist when ``aux_data`` is supplied (the fixed 0.3.0b1 API probe
    # follows this form).
    result = Bruco(
        target_name, [candidate_name], excluded_channels=[candidate_name]
    ).compute(
        start=float(target.t0.to_value("s")),
        duration=int(round(float(target.duration.to_value("s")))),
        fftlength=fftlength,
        overlap=overlap,
        parallel=max(1, int(params.get("parallel", 1))),
        top_n=1,
        target_data=target,
        aux_data=TimeSeriesDict({candidate_name: candidate}),
    )
    # ``BrucoResult.to_dataframe`` defaults to ASD-like (square-root)
    # coherence in the pinned GWexpy release.  The S2 score is explicitly
    # squared coherence, so request the power form at the API boundary.
    frame = result.to_dataframe(asd=False)
    if frame.empty:
        raise ValueError("BruCo returned no candidate bins")
    frame = frame.sort_values("frequency")
    frequencies = np.asarray(frame["frequency"], dtype=float)
    coherence = np.asarray(frame["coherence"], dtype=float)
    finite = np.isfinite(frequencies) & np.isfinite(coherence)
    if not np.any(finite):
        raise ValueError("BruCo returned no finite candidate bins")
    return frequencies[finite], coherence[finite]


def bruco_evidence(
    inputs: Mapping[str, Any], params: Mapping[str, Any]
) -> ScientificResult:
    """Compute one candidate's full-band BruCo evidence as typed spectra."""
    container = inputs.get("self")
    if container is None:
        container = inputs.get("data")
    if container is None:
        raise ValueError("BruCo requires a multichannel TimeSeries input")
    target_name, candidate_name = _channel_names(params)
    target_channel = _channel(container, target_name)
    candidate_channel = _channel(container, candidate_name)
    _target_background, target_injection = _windows(target_channel, params)
    _candidate_background, candidate_injection = _windows(candidate_channel, params)
    frequencies, coherence = _bruco_arrays(
        target_injection, candidate_injection, params
    )
    band_low, band_high = _band(params)
    selected = (frequencies >= band_low) & (frequencies <= band_high)
    valid = selected & np.isfinite(coherence)
    if not np.any(valid):
        raise ValueError("BruCo selection has no finite bins in the requested band")
    score = float(np.mean(coherence[valid]))
    from gwexpy.frequencyseries import FrequencySeriesDict

    coherence_series = _frequency_series(
        coherence, frequencies, unit="", name=f"BruCo coherence: {candidate_name}"
    )
    valid_series = _frequency_series(
        valid.astype(bool),
        frequencies,
        unit="",
        name=f"BruCo valid bins: {candidate_name}",
    )
    value = FrequencySeriesDict({"coherence": coherence_series, "valid": valid_series})
    details = {
        "method": "GWexpy Bruco",
        "target_channel": target_name,
        "candidate_channel": candidate_name,
        "score": score,
        "band_hz": [band_low, band_high],
        "valid_bins": int(np.count_nonzero(valid)),
        "frequency_bins": int(len(frequencies)),
        "frequency_unit": "Hz",
        "score_definition": "mean squared coherence over finite band bins",
        "candidate_metadata": _neutral_metadata(params, candidate_name),
    }
    return ScientificResult(value=value, details=details)


def _bootstrap_score(
    target: Any,
    candidate: Any,
    params: Mapping[str, Any],
    frequencies: np.ndarray,
    valid_bins: np.ndarray,
) -> tuple[float, float]:
    """Recompute a band score from synchronized, non-overlapping blocks."""
    from scipy import signal

    block_s = float(params.get("bootstrap_block_s", 32.0))
    iterations = int(params.get("bootstrap_iterations", 64))
    seed = int(params.get("bootstrap_seed", 12002))
    if block_s <= 0 or iterations < 2:
        raise ValueError(
            "bootstrap_block_s must be positive and iterations must be >= 2"
        )
    rate = float(target.sample_rate.to_value("Hz"))
    block_length = int(round(block_s * rate))
    block_count = len(target) // block_length
    if block_count < 2:
        raise ValueError("Bootstrap needs at least two complete synchronized blocks")
    target_values = np.asarray(target.value)[: block_count * block_length].reshape(
        block_count, block_length
    )
    candidate_values = np.asarray(candidate.value)[
        : block_count * block_length
    ].reshape(block_count, block_length)
    options = {
        "fs": rate,
        "window": "hann",
        "nperseg": int(round(float(params.get("fftlength", 8.0)) * rate)),
        "noverlap": int(round(float(params.get("overlap", 0.0)) * rate)),
        "detrend": "constant",
    }
    rng = np.random.Generator(np.random.PCG64(seed))
    scores: list[float] = []
    for _ in range(iterations):
        selected = rng.integers(0, block_count, size=block_count)
        target_values_draw = np.concatenate(target_values[selected])
        candidate_values_draw = np.concatenate(candidate_values[selected])
        boot_frequencies, coherence = signal.coherence(
            candidate_values_draw, target_values_draw, **options
        )
        mask = np.isin(boot_frequencies, frequencies[valid_bins])
        if (
            np.count_nonzero(mask) != np.count_nonzero(valid_bins)
            or not np.isfinite(coherence[mask]).all()
        ):
            raise ValueError("Bootstrap coherence grid does not match BruCo grid")
        scores.append(float(np.nanmean(coherence[mask])))
    return tuple(float(item) for item in np.percentile(scores, (2.5, 97.5)))


def coupling_evidence(
    inputs: Mapping[str, Any], params: Mapping[str, Any]
) -> ScientificResult:
    """Compute GWexpy coupling plus typed upper limits and validity masks."""
    from gwexpy.analysis.coupling import CouplingFunctionAnalysis
    from gwexpy.analysis.threshold import RatioThreshold
    from gwexpy.timeseries import TimeSeriesDict

    container = inputs.get("self")
    if container is None:
        container = inputs.get("data")
    if container is None:
        raise ValueError("Coupling requires a multichannel TimeSeries input")
    target_name, candidate_name = _channel_names(params)
    target_channel = _channel(container, target_name)
    candidate_channel = _channel(container, candidate_name)
    target_background, target_injection = _windows(target_channel, params)
    candidate_background, candidate_injection = _windows(candidate_channel, params)
    injection = TimeSeriesDict(
        {
            target_name: target_injection,
            candidate_name: candidate_injection,
        }
    )
    background = TimeSeriesDict(
        {
            target_name: target_background,
            candidate_name: candidate_background,
        }
    )
    band_low, band_high = _band(params)
    threshold_witness = float(params.get("threshold_witness", 1.0))
    threshold_target = float(params.get("threshold_target", 1.0))
    if (
        not np.isfinite((threshold_witness, threshold_target)).all()
        or threshold_witness <= 0
        or threshold_target <= 0
    ):
        raise ValueError("Coupling thresholds must be finite and positive")
    fftlength, overlap = _fft_params(params)
    result = CouplingFunctionAnalysis().compute(
        data_inj=injection,
        data_bkg=background,
        fftlength=fftlength,
        witness=candidate_name,
        frange=(band_low, band_high),
        overlap=overlap,
        threshold_witness=RatioThreshold(threshold_witness),
        threshold_target=RatioThreshold(threshold_target),
        n_jobs=max(1, int(params.get("n_jobs", 1))),
    )
    if isinstance(result, Mapping):
        if target_name not in result:
            raise ValueError(f"Coupling did not return target {target_name!r}")
        candidate_result = result[target_name]
    else:
        # GWexpy returns a single CouplingResult for a two-channel input and a
        # mapping when additional targets remain.  Both forms are public API.
        candidate_result = result
    coupling = candidate_result.cf
    upper_limit = candidate_result.cf_ul
    frequencies = np.asarray(coupling.frequencies.to_value("Hz"), dtype=float)
    ratio = np.asarray(coupling.value, dtype=float)
    upper = np.asarray(upper_limit.value, dtype=float)
    native_valid = np.asarray(candidate_result.valid_mask, dtype=bool)
    finite_ratio = np.isfinite(ratio)
    valid = native_valid & finite_ratio
    # BruCo is intentionally recomputed independently from coupling.  The
    # common mask is the one used for the ranking and bootstrap score.
    bruco_frequencies, coherence = _bruco_arrays(
        target_injection, candidate_injection, params
    )
    common_frequencies = np.intersect1d(frequencies, bruco_frequencies)
    if not len(common_frequencies):
        raise ValueError("BruCo and coupling frequency grids do not overlap")
    bruco_idx = np.searchsorted(bruco_frequencies, common_frequencies)
    coherence_common = coherence[bruco_idx]
    # Ranking is independent of CouplingFunctionAnalysis' threshold mask.
    # Otherwise an independent control with zero detections would be scored on
    # a different (or empty) set of bins than the witness.  BruCo's finite
    # coherence grid and the selected full band define one common ranking grid.
    valid_common = np.isfinite(coherence_common)
    band_mask = (common_frequencies >= band_low) & (common_frequencies <= band_high)
    valid_common &= band_mask
    if not np.any(valid_common):
        raise ValueError("No common valid bins are available for candidate ranking")
    score = float(np.mean(coherence_common[valid_common]))
    try:
        bootstrap_low, bootstrap_high = _bootstrap_score(
            target_injection,
            candidate_injection,
            params,
            common_frequencies,
            valid_common,
        )
        bootstrap = {
            "available": True,
            "seed": int(params.get("bootstrap_seed", 12002)),
            "iterations": int(params.get("bootstrap_iterations", 64)),
            "block_s": float(params.get("bootstrap_block_s", 32.0)),
            "confidence": 0.95,
            "synchronized": True,
            "replacement": True,
        }
        score_ci_95: list[float] | None = [bootstrap_low, bootstrap_high]
    except Exception as exc:
        bootstrap = {
            "available": False,
            "reason": f"bootstrap unavailable: {exc}",
            "seed": int(params.get("bootstrap_seed", 12002)),
            "iterations": int(params.get("bootstrap_iterations", 64)),
            "block_s": float(params.get("bootstrap_block_s", 32.0)),
            "confidence": 0.95,
            "synchronized": True,
            "replacement": True,
        }
        score_ci_95 = None
    samples = round(bootstrap["block_s"] * target_injection.sample_rate.to_value("Hz"))
    bootstrap["block_count"] = len(target_injection) // samples if samples > 0 else 0
    from gwexpy.frequencyseries import FrequencySeriesDict

    coherence_values = np.full_like(frequencies, np.nan, dtype=float)
    for frequency, coh in zip(bruco_frequencies, coherence, strict=True):
        index = int(np.searchsorted(frequencies, frequency))
        if index < len(frequencies) and frequencies[index] == frequency:
            coherence_values[index] = coh
    coherence_series = _frequency_series(
        coherence_values,
        frequencies,
        unit="",
        name=f"BruCo coherence: {candidate_name}",
    )
    valid_series = _frequency_series(
        valid.astype(bool),
        frequencies,
        unit="",
        name=f"Coupling valid bins: {candidate_name}",
    )
    ranking_series = _frequency_series(
        np.isfinite(coherence_values)
        & (frequencies >= band_low)
        & (frequencies <= band_high),
        frequencies,
        unit="",
        name=f"BruCo ranking bins: {candidate_name}",
    )
    value = FrequencySeriesDict(
        {
            "coupling": coupling,
            "upper_limit": upper_limit,
            "valid": valid_series,
            "ranking_valid": ranking_series,
            "coherence": coherence_series,
        }
    )
    upper_bins = (~valid & np.isfinite(upper)).sum()
    ratio_median = float(np.nanmedian(ratio[valid])) if np.any(valid) else None
    details = {
        "method": "GWexpy CouplingFunctionAnalysis",
        "target_channel": target_name,
        "candidate_channel": candidate_name,
        "candidate_metadata": _neutral_metadata(params, candidate_name),
        "score": score,
        "score_ci_95": score_ci_95,
        "band_hz": [band_low, band_high],
        "valid_bins": int(np.count_nonzero(valid_common)),
        "common_valid_bins": int(np.count_nonzero(valid_common)),
        "ranking_hz": common_frequencies[valid_common].tolist(),
        "frequency_bins": int(len(frequencies)),
        "frequency_unit": "Hz",
        "coupling_unit": str(coupling.unit),
        "measurement_unit": str(coupling.unit),
        "thresholds": {
            "witness": threshold_witness,
            "target": threshold_target,
        },
        "upper_limit_bins": int(upper_bins),
        "unevaluable_bins": int(np.count_nonzero(~valid & ~np.isfinite(upper))),
        "measurement_bins": int(np.count_nonzero(valid)),
        "ratio_median": ratio_median,
        "status_definition": {
            "measured": "finite coupling value and native valid mask",
            "upper_limit": "invalid coupling with finite native upper limit",
            "unevaluable": "invalid coupling and non-finite upper limit",
        },
        "bootstrap": bootstrap,
        "ratio_formula": "sqrt((PSD_target_injection - PSD_target_background) / "
        "(PSD_candidate_injection - PSD_candidate_background))",
        "selection_ids": {
            name: _selection(params, name).get("id")
            for name in ("background", "injection", "band", "channels")
        },
    }
    return ScientificResult(value=value, details=details)


def science_diagnosis(
    operation: str, inputs: Mapping[str, Any], params: Mapping[str, Any]
) -> ScientificResult:
    """Dispatch registered diagnosis operations."""
    if operation == "bruco":
        return bruco_evidence(inputs, params)
    if operation == "coupling":
        return coupling_evidence(inputs, params)
    raise ValueError(f"Unsupported diagnosis operation: {operation}")
