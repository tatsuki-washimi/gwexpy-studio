"""Common block-mean PSDs used by the S2 resonance comparison.

The S1 operation deliberately computes one GWexpy PSD from its input and is
kept in :mod:`native_peak` for compatibility.  S2 needs a different contract:
all fit branches must see the same frequency bins and the same mean spectrum,
with the block-to-block SEM retained as a typed native member.  This module
implements that contract without putting scientific arrays in the project
JSON.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np

from .native_containers import science_kind
from .native_results import ScientificResult


def _float(value: Any, label: str) -> float:
    result = float(value)
    if not np.isfinite(result):
        raise ValueError(f"{label} must be finite")
    return result


def _window_name(value: Any) -> str:
    value = "hann" if value is None else str(value)
    if value not in {"hann", "boxcar", "hamming", "blackman", "bartlett"}:
        raise ValueError(
            "window must be one of hann, boxcar, hamming, blackman, bartlett"
        )
    return value


def block_mean_psd(
    inputs: Mapping[str, Any], params: Mapping[str, Any]
) -> ScientificResult:
    """Return a common-bin block-mean linear PSD and its SEM.

    ``fftlength`` is also the non-overlapping block length.  Calling the
    public ``TimeSeries.psd`` API once per block keeps normalization and units
    owned by the pinned GWexpy release; the aggregation is the ordinary sample
    mean and sample standard deviation divided by ``sqrt(n_blocks)``.
    """
    series = inputs.get("self")
    if series is None:
        raise ValueError("PSD averaging requires a TimeSeries input")
    if science_kind(series) != "TimeSeries":
        raise TypeError("PSD averaging requires one TimeSeries, not a container")

    fftlength = _float(params.get("fftlength", 8.0), "fftlength")
    if fftlength <= 0:
        raise ValueError("fftlength must be positive")
    overlap = _float(params.get("overlap", 0.0), "overlap")
    if overlap != 0:
        raise ValueError("S2 block PSD requires non-overlapping blocks (overlap=0)")
    window = _window_name(params.get("window", "hann"))
    rate = _float(series.sample_rate.to_value("Hz"), "sample_rate")
    block_samples = int(round(fftlength * rate))
    if block_samples < 2 or not np.isclose(block_samples / rate, fftlength):
        raise ValueError("fftlength does not contain an integral number of samples")
    block_count = len(series) // block_samples
    if block_count < 2:
        raise ValueError(
            f"PSD SEM requires at least two complete blocks (found {block_count})"
        )

    spectra = []
    frequency = None
    unit = None
    for index in range(block_count):
        block = series[index * block_samples : (index + 1) * block_samples]
        # Explicitly pass overlap=0 so a future GWexpy default cannot alter the
        # common-bin contract.  ``window`` is a public GWexpy argument.
        psd = block.psd(fftlength=fftlength, overlap=0.0, window=window)
        current_frequency = np.asarray(psd.frequencies.to_value("Hz"), dtype=float)
        values = np.asarray(psd.value, dtype=float)
        if frequency is None:
            frequency = current_frequency
            unit = psd.unit
        elif not np.array_equal(current_frequency, frequency):
            raise ValueError("GWexpy returned non-common frequency bins")
        if values.ndim != 1 or not np.isfinite(values).all() or np.any(values < 0):
            raise ValueError("PSD blocks must be finite, nonnegative linear densities")
        spectra.append(values)

    block_values = np.asarray(spectra, dtype=float)
    mean = np.mean(block_values, axis=0)
    sem = np.std(block_values, axis=0, ddof=1) / np.sqrt(block_count)
    if not np.isfinite(mean).all() or not np.isfinite(sem).all():
        raise ValueError("Block PSD mean and SEM must be finite")

    from gwexpy.frequencyseries import FrequencySeries, FrequencySeriesDict

    mean_series = FrequencySeries(
        mean,
        frequencies=frequency,
        unit=unit,
        name=f"Block-mean PSD: {series.name or 'TimeSeries'}",
    )
    sem_series = FrequencySeries(
        sem,
        frequencies=frequency,
        unit=unit,
        name=f"PSD SEM: {series.name or 'TimeSeries'}",
    )
    # Attributes are intentionally JSON-safe and are also surfaced by the
    # object-store metadata for a GUI without materialising the members.
    mean_series.attrs = {
        "method": "GWexpy TimeSeries.psd per non-overlapping block",
        "average": "mean",
        "block_count": int(block_count),
        "block_s": float(fftlength),
        "window": window,
        "sem_definition": "sample standard deviation across blocks / sqrt(block_count)",
    }
    sem_series.attrs = dict(mean_series.attrs)
    return ScientificResult(
        value=FrequencySeriesDict({"psd": mean_series, "sem": sem_series}),
        details={
            "method": "GWexpy TimeSeries.psd block mean",
            "average": "mean",
            "window": window,
            "overlap_s": 0.0,
            "block_s": float(fftlength),
            "block_count": int(block_count),
            "frequency_unit": "Hz",
            "psd_unit": str(unit),
            "sem_definition": (
                "sample standard deviation across blocks / sqrt(block_count)"
            ),
            "bins": int(len(frequency)),
            "df_hz": (
                float(np.median(np.diff(frequency))) if len(frequency) > 1 else None
            ),
        },
    )


# Names kept deliberately descriptive for callers outside the registry.
common_block_psd = block_mean_psd
compute_block_mean_psd = block_mean_psd

