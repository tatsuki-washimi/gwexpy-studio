"""Generate the deterministic S2 scientific-diagnosis reference.

This module deliberately does not import :mod:`gwexpy_studio`.  The generated
measurement and all reference arrays are therefore an independent oracle for
the Studio operations.  The only GWexpy calls are the portable ``TimeSeries``
container and HDF5 writer used to produce an input file for a later replay.

The reference has a 256 s background followed by a 256 s injection.  The
injection contains a 120 Hz Lorentzian process in ``main`` and ``witness``
with gains 2 and 1, respectively, plus a short 40--80 Hz chirp in ``main``.
``control`` is independent noise.  PSDs, coherence, coupling ratios, and the
BruCo-like ranking are computed with SciPy only.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import gwexpy
import numpy as np
from gwexpy.timeseries import TimeSeries, TimeSeriesDict
from scipy import signal
from scipy.optimize import curve_fit

SEED = 12001
CALIBRATION_SEEDS = tuple(range(32))
RATE_HZ = 512
EPOCH_S = 1_400_000_000
BACKGROUND_S = 256
INJECTION_S = 256
TOTAL_S = BACKGROUND_S + INJECTION_S
CENTER_HZ = 120.0
FWHM_HZ = 1.2
BAND_HZ = (114.0, 126.0)
FFT_S = 8.0
BLOCK_S = 8.0
N_BLOCKS = int(INJECTION_S / BLOCK_S)
SWEEP_START_S = 48.0
SWEEP_DURATION_S = 32.0
SWEEP_HZ = (40.0, 80.0)
# The chirp is intentionally visible in both native time-frequency maps while
# remaining outside the 114--126 Hz peak-fit band.  Its amplitude is recorded
# in the manifest so downstream replay does not infer this calibration.
SWEEP_AMPLITUDE_M = 0.30
COMMON_RMS = 0.12
UNITS = {"main": "m", "witness": "V", "control": "V"}
CHANNEL_METADATA = {
    "main": {
        "display_name": "channel_a",
        "role": "target",
        "position": "primary readout",
        "unit": "m",
    },
    "witness": {
        "display_name": "channel_b",
        "role": "auxiliary witness",
        "position": "auxiliary position A",
        "unit": "V",
    },
    "control": {
        "display_name": "channel_c",
        "role": "independent control",
        "position": "auxiliary position B",
        "unit": "V",
    },
}
NOISE_RMS = {"main": 0.15, "witness": 0.05, "control": 0.15}
GAIN = {"main": 2.0, "witness": 1.0, "control": 0.0}


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def lorentzian_shape(frequency: np.ndarray) -> np.ndarray:
    """Return the unit-height Lorentzian power shape."""
    return 1.0 / (1.0 + 4.0 * ((frequency - CENTER_HZ) / FWHM_HZ) ** 2)


def main_background_psd(frequency: np.ndarray) -> np.ndarray:
    """Return the specified positive-slope one-sided background PSD."""
    b0 = 2.0 * NOISE_RMS["main"] ** 2 / RATE_HZ
    slope = np.clip((frequency - CENTER_HZ) / 1.0, -10.0, 10.0)
    return b0 * (1.0 + 0.06 * slope)


def _colored_noise(
    rng: np.random.Generator,
    count: int,
    psd: np.ndarray,
) -> np.ndarray:
    """Filter white samples so ``psd`` is their expected one-sided PSD.

    ``rfft`` of a unit-variance white sequence has expected squared magnitude
    ``count``.  Multiplication by ``sqrt(psd * fs / 2)`` therefore gives the
    one-sided density used by SciPy's ``welch(..., scaling='density')``.  DC and
    Nyquist bins have the usual real-valued endpoint convention.
    """
    white = rng.normal(size=count)
    spectrum = np.fft.rfft(white)
    spectrum *= np.sqrt(np.asarray(psd, dtype=float) * RATE_HZ / 2.0)
    return np.fft.irfft(spectrum, n=count)


def _common_process(rng: np.random.Generator, count: int) -> np.ndarray:
    """Draw a Lorentzian process and normalize its RMS reproducibly."""
    frequencies = np.fft.rfftfreq(count, 1.0 / RATE_HZ)
    process = _colored_noise(rng, count, lorentzian_shape(frequencies))
    process -= np.mean(process)
    rms = float(np.sqrt(np.mean(process**2)))
    if not np.isfinite(rms) or rms == 0.0:
        raise RuntimeError("common process has an invalid RMS")
    return process * (COMMON_RMS / rms)


def _sweep(count: int) -> np.ndarray:
    """Return the finite, tapered 40--80 Hz injection chirp."""
    values = np.zeros(count, dtype=float)
    start = int(SWEEP_START_S * RATE_HZ)
    length = int(SWEEP_DURATION_S * RATE_HZ)
    time_s = np.arange(length, dtype=float) / RATE_HZ
    chirp = signal.chirp(
        time_s,
        f0=SWEEP_HZ[0],
        f1=SWEEP_HZ[1],
        t1=SWEEP_DURATION_S,
        method="linear",
        phi=0.0,
    )
    taper = signal.windows.tukey(length, alpha=0.2)
    values[start : start + length] = SWEEP_AMPLITUDE_M * chirp * taper
    return values


def measurement(seed: int = SEED) -> TimeSeriesDict:
    """Draw synchronous background/injection channels for ``seed``."""
    if not isinstance(seed, (int, np.integer)):
        raise TypeError("seed must be an integer")
    rng = np.random.Generator(np.random.PCG64(int(seed)))
    count = TOTAL_S * RATE_HZ
    frequencies = np.fft.rfftfreq(count, 1.0 / RATE_HZ)
    noise = {
        "main": _colored_noise(rng, count, main_background_psd(frequencies)),
        "witness": rng.normal(scale=NOISE_RMS["witness"], size=count),
        "control": rng.normal(scale=NOISE_RMS["control"], size=count),
    }
    injection = np.zeros(count, dtype=bool)
    injection[BACKGROUND_S * RATE_HZ :] = True
    shared = _common_process(rng, INJECTION_S * RATE_HZ)
    for name in ("main", "witness"):
        noise[name][injection] += GAIN[name] * shared
    noise["main"][injection] += _sweep(INJECTION_S * RATE_HZ)

    channels = TimeSeriesDict()
    for name in ("main", "witness", "control"):
        channels[name] = TimeSeries(
            noise[name],
            t0=EPOCH_S,
            sample_rate=RATE_HZ,
            unit=UNITS[name],
            name=name,
        )
    return channels


def _welch_options() -> dict[str, object]:
    """Return the common non-overlapping Hann PSD configuration."""
    return {
        "fs": RATE_HZ,
        "window": "hann",
        "nperseg": int(FFT_S * RATE_HZ),
        "noverlap": 0,
        "detrend": "constant",
        "scaling": "density",
    }


def _coherence_options() -> dict[str, object]:
    """Return the shared Welch options accepted by ``signal.coherence``."""
    options = _welch_options()
    options.pop("scaling")
    return options


def _sections(channels: TimeSeriesDict, name: str) -> dict[str, np.ndarray]:
    """Return plain arrays for the named background or injection section."""
    section = {
        "background": slice(0, BACKGROUND_S * RATE_HZ),
        "injection": slice(BACKGROUND_S * RATE_HZ, TOTAL_S * RATE_HZ),
    }[name]
    return {key: np.asarray(value.value)[section] for key, value in channels.items()}


def _band_mask(
    frequencies: np.ndarray, band: tuple[float, float] = BAND_HZ
) -> np.ndarray:
    """Return the closed frequency-band mask."""
    return (frequencies >= band[0]) & (frequencies <= band[1])


def _coupling_ratio(
    target_inj: np.ndarray,
    target_bkg: np.ndarray,
    witness_inj: np.ndarray,
    witness_bkg: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute independent amplitude coupling and its finite-bin mask."""
    delta_target = target_inj - target_bkg
    delta_witness = witness_inj - witness_bkg
    valid = (
        np.isfinite(delta_target)
        & np.isfinite(delta_witness)
        & (delta_target > 0.0)
        & (delta_witness > 0.0)
    )
    ratio = np.full(delta_target.shape, np.nan, dtype=float)
    ratio[valid] = np.sqrt(delta_target[valid] / delta_witness[valid])
    return ratio, valid


def chirp_observability(channels: TimeSeriesDict) -> dict[str, float | int]:
    """Measure how well a noisy STFT follows the injected linear chirp."""
    values = _sections(channels, "injection")["main"]
    frequencies, times, coefficients = signal.stft(
        values,
        fs=RATE_HZ,
        window="hann",
        nperseg=2 * RATE_HZ,
        noverlap=RATE_HZ,
        detrend="constant",
    )
    selected = (times >= SWEEP_START_S + 2.0) & (
        times <= SWEEP_START_S + SWEEP_DURATION_S - 2.0
    )
    frequency_band = (frequencies >= SWEEP_HZ[0] - 10.0) & (
        frequencies <= SWEEP_HZ[1] + 10.0
    )
    ridge = frequencies[frequency_band][
        np.argmax(np.abs(coefficients[frequency_band][:, selected]), axis=0)
    ]
    expected = SWEEP_HZ[0] + ((times[selected] - SWEEP_START_S) / SWEEP_DURATION_S) * (
        SWEEP_HZ[1] - SWEEP_HZ[0]
    )
    error = np.abs(ridge - expected)
    return {
        "frames": int(error.size),
        "median_abs_error_hz": float(np.median(error)),
        "fraction_within_3hz": float(np.mean(error <= 3.0)),
        "trajectory_correlation": float(np.corrcoef(ridge, expected)[0, 1]),
    }


def fit_reference_peak(channels: TimeSeriesDict) -> dict[str, float]:
    """Fit the independent injection PSD with a sloped background Lorentzian."""
    values = _sections(channels, "injection")["main"]
    frequencies, psd = signal.welch(values, **_welch_options())
    selected = _band_mask(frequencies)
    frequency = frequencies[selected]
    observed = psd[selected]

    def model(
        frequency_hz: np.ndarray,
        background: float,
        slope: float,
        height: float,
        center: float,
        width: float,
    ) -> np.ndarray:
        return (
            background
            + slope * (frequency_hz - CENTER_HZ)
            + height / (1.0 + 4.0 * ((frequency_hz - center) / width) ** 2)
        )

    parameters, _ = curve_fit(
        model,
        frequency,
        observed,
        p0=(float(np.min(observed)), 0.0, float(np.ptp(observed)), CENTER_HZ, FWHM_HZ),
        bounds=(
            [0.0, -np.inf, 0.0, BAND_HZ[0], 0.1],
            [np.inf, np.inf, np.inf, BAND_HZ[1], 10.0],
        ),
        maxfev=100_000,
    )
    background, slope, height, center, width = parameters
    residual = observed - model(frequency, *parameters)
    return {
        "background_m2_per_hz": float(background),
        "slope_m2_per_hz2": float(slope),
        "height_m2_per_hz": float(height),
        "center_hz": float(center),
        "fwhm_hz": float(width),
        "q_res": float(center / width),
        "residual_rms_m2_per_hz": float(np.sqrt(np.mean(residual**2))),
    }


def calibrate_fit_tolerances(
    seeds: tuple[int, ...] = CALIBRATION_SEEDS,
) -> dict[str, object]:
    """Calibrate fixed truth-recovery tolerances on independent mock seeds."""
    estimates = [fit_reference_peak(measurement(seed)) for seed in seeds]
    center_errors = np.abs(
        np.asarray([item["center_hz"] for item in estimates]) - CENTER_HZ
    )
    width_errors = np.abs(np.asarray([item["fwhm_hz"] for item in estimates]) - FWHM_HZ)
    return {
        "seeds": list(seeds),
        "center_abs_max_hz": float(np.max(center_errors)),
        "center_abs_p95_hz": float(np.quantile(center_errors, 0.95)),
        "fwhm_abs_max_hz": float(np.max(width_errors)),
        "fwhm_abs_p95_hz": float(np.quantile(width_errors, 0.95)),
        "acceptance_center_abs_hz": 0.10,
        "acceptance_fwhm_abs_hz": 0.30,
    }


def _bootstrap_score(
    channels: TimeSeriesDict,
    candidate: str,
    *,
    iterations: int = 64,
    seed: int = SEED + 1,
) -> tuple[float, float]:
    """Return a block-bootstrap 95% interval for the injection coherence."""
    values = _sections(channels, "injection")
    block_count = int(INJECTION_S / 32.0)
    block_length = int(32.0 * RATE_HZ)
    blocks = {
        key: np.asarray(value).reshape(block_count, block_length)
        for key, value in values.items()
    }
    rng = np.random.Generator(np.random.PCG64(seed))
    scores = np.empty(iterations, dtype=float)
    options = _coherence_options() | {"nperseg": int(FFT_S * RATE_HZ)}
    mask = None
    for index in range(iterations):
        selected = rng.integers(0, block_count, size=block_count)
        target = np.concatenate(blocks["main"][selected])
        witness = np.concatenate(blocks[candidate][selected])
        frequencies, coherence = signal.coherence(witness, target, **options)
        if mask is None:
            mask = _band_mask(frequencies)
        selected_coherence = coherence[mask]
        scores[index] = float(np.nanmean(selected_coherence))
    return tuple(float(value) for value in np.percentile(scores, (2.5, 97.5)))


def analyze(
    channels: TimeSeriesDict,
    *,
    bootstrap_iterations: int = 64,
) -> tuple[dict[str, np.ndarray], dict[str, object]]:
    """Compute independent SciPy arrays and scalar S2 evidence."""
    arrays: dict[str, np.ndarray] = {}
    psds: dict[str, dict[str, np.ndarray]] = {}
    coherences: dict[str, dict[str, np.ndarray]] = {}
    for section_name in ("background", "injection"):
        values = _sections(channels, section_name)
        section_psds: dict[str, np.ndarray] = {}
        section_coherences: dict[str, np.ndarray] = {}
        for name, values_for_channel in values.items():
            frequencies, psd = signal.welch(values_for_channel, **_welch_options())
            section_psds[name] = psd
            arrays[f"{section_name}_{name}_psd"] = psd
        for candidate in ("witness", "control"):
            _, coherence = signal.coherence(
                values[candidate], values["main"], **_coherence_options()
            )
            section_coherences[candidate] = coherence
            arrays[f"{section_name}_{candidate}_coherence"] = coherence
        psds[section_name] = section_psds
        coherences[section_name] = section_coherences
    arrays["frequency_hz"] = frequencies
    band = _band_mask(frequencies)
    arrays["band_frequency_hz"] = frequencies[band]

    coupling: dict[str, dict[str, object]] = {}
    for candidate in ("witness", "control"):
        ratio, valid = _coupling_ratio(
            psds["injection"]["main"],
            psds["background"]["main"],
            psds["injection"][candidate],
            psds["background"][candidate],
        )
        arrays[f"coupling_{candidate}_amplitude_ratio"] = ratio
        arrays[f"coupling_{candidate}_valid"] = valid
        common_valid = band & valid
        score = float(np.nanmean(coherences["injection"][candidate][band]))
        coupling[candidate] = {
            "score": score,
            "valid_bins": int(np.count_nonzero(common_valid)),
            "ratio_median": float(np.nanmedian(ratio[common_valid]))
            if np.any(common_valid)
            else None,
            "bootstrap_95": list(
                _bootstrap_score(
                    channels,
                    candidate,
                    iterations=bootstrap_iterations,
                )
            ),
            "measurement": "amplitude_ratio_from_injection_minus_background_power",
            "unit": "m/V",
        }
    ranking = sorted(
        coupling,
        key=lambda candidate: (-float(coupling[candidate]["score"]), candidate),
    )
    summary: dict[str, object] = {
        "coupling": coupling,
        "ranking": ranking,
        "truth": {
            "center_hz": CENTER_HZ,
            "fwhm_hz": FWHM_HZ,
            "gain_main": GAIN["main"],
            "gain_witness": GAIN["witness"],
            "gain_ratio_main_over_witness": GAIN["main"] / GAIN["witness"],
            "background_main_psd_at_center": float(
                main_background_psd(np.asarray([CENTER_HZ]))[0]
            ),
            "sweep_hz": list(SWEEP_HZ),
        },
        "bootstrap": {
            "seed": SEED + 1,
            "iterations": bootstrap_iterations,
            "block_s": 32.0,
            "confidence": 0.95,
        },
        "chirp": chirp_observability(channels),
        "fit": fit_reference_peak(channels),
        "fit_calibration": calibrate_fit_tolerances(),
    }
    return arrays, summary


def fixed_api_probe() -> dict[str, object]:
    """Exercise the GWexpy 0.3.0b1 APIs used by downstream lanes.

    The probe is intentionally small and is suitable for a clean-wheel smoke
    test.  It verifies the optional CWT and deterministic EMD/HHT dependencies
    rather than merely importing their modules.
    """
    from gwexpy.analysis.bruco import Bruco
    from gwexpy.analysis.coupling import CouplingFunctionAnalysis
    from gwexpy.analysis.threshold import RatioThreshold

    probe = TimeSeries(
        np.sin(2.0 * np.pi * 32.0 * np.arange(RATE_HZ * 2) / RATE_HZ),
        t0=EPOCH_S,
        sample_rate=RATE_HZ,
        unit="m",
        name="probe",
    )
    psd = probe.psd(fftlength=1.0, overlap=0.0, window="hann")
    cwt = probe.cwt(
        frequencies=np.arange(24.0, 41.0, 4.0),
        output="spectrogram",
    )
    hht = probe.hht(
        emd_method="emd",
        emd_kwargs={"max_imf": 4, "sift_max_iter": 100},
        n_bins=8,
        fmin=20.0,
        fmax=48.0,
        weight="ia2",
        if_policy="drop",
        output="spectrogram",
    )
    rng = np.random.Generator(np.random.PCG64(17))
    probe_count = 2 * RATE_HZ
    inj_common = rng.normal(scale=0.03, size=probe_count)
    target_bkg = rng.normal(scale=0.10, size=probe_count)
    witness_bkg = rng.normal(scale=0.05, size=probe_count)
    target_inj = (
        target_bkg + rng.normal(scale=0.10, size=probe_count) + 2.0 * inj_common
    )
    witness_inj = witness_bkg + rng.normal(scale=0.05, size=probe_count) + inj_common
    control_bkg = rng.normal(scale=0.10, size=probe_count)
    control_inj = rng.normal(scale=0.10, size=probe_count)

    def _probe_series(
        values: np.ndarray, unit: str, name: str, t0: float
    ) -> TimeSeries:
        return TimeSeries(values, t0=t0, sample_rate=RATE_HZ, unit=unit, name=name)

    background = TimeSeriesDict(
        {
            "main": _probe_series(target_bkg, "m", "main", EPOCH_S),
            "witness": _probe_series(witness_bkg, "V", "witness", EPOCH_S),
            "control": _probe_series(control_bkg, "V", "control", EPOCH_S),
        }
    )
    injection = TimeSeriesDict(
        {
            "main": _probe_series(target_inj, "m", "main", EPOCH_S + 2),
            "witness": _probe_series(witness_inj, "V", "witness", EPOCH_S + 2),
            "control": _probe_series(control_inj, "V", "control", EPOCH_S + 2),
        }
    )
    bruco = Bruco(
        "main",
        ["witness", "control"],
        excluded_channels=["witness", "control"],
    )
    bruco_result = bruco.compute(
        start=EPOCH_S + 2,
        duration=2,
        fftlength=1.0,
        overlap=0.0,
        parallel=1,
        top_n=1,
        target_data=injection["main"],
        aux_data=TimeSeriesDict(
            {"witness": injection["witness"], "control": injection["control"]}
        ),
    )
    coupling_result = CouplingFunctionAnalysis().compute(
        data_inj=injection,
        data_bkg=background,
        fftlength=1.0,
        witness="witness",
        frange=(20.0, 220.0),
        overlap=0.0,
        threshold_witness=RatioThreshold(1.0),
        threshold_target=RatioThreshold(1.0),
        n_jobs=1,
    )
    coupling_main = coupling_result["main"]
    return {
        "gwexpy": version("gwexpy"),
        "numpy": version("numpy"),
        "scipy": version("scipy"),
        "iminuit": version("iminuit"),
        "PyWavelets": version("PyWavelets"),
        "EMD-signal": version("EMD-signal"),
        "apis": {
            "Bruco.compute": str(inspect.signature(Bruco.compute)),
            "CouplingFunctionAnalysis.compute": str(
                inspect.signature(CouplingFunctionAnalysis.compute)
            ),
            "TimeSeries.cwt": str(inspect.signature(TimeSeries.cwt)),
            "TimeSeries.hht": str(inspect.signature(TimeSeries.hht)),
        },
        "representative": {
            "psd_bins": int(len(psd)),
            "psd_unit": str(psd.unit),
            "cwt_shape": list(cwt.shape),
            "cwt_unit": str(cwt.unit),
            "hht_shape": list(hht.shape),
            "hht_unit": str(hht.unit),
            "hht_weight": "ia2",
            "hht_emd_method": "emd",
            "bruco_rows": int(len(bruco_result.to_dataframe())),
            "coupling_targets": sorted(coupling_result),
            "coupling_main_valid_bins": int(coupling_main.valid_mask.sum()),
        },
    }


def _manifest(
    summary: dict[str, object],
    arrays: dict[str, np.ndarray],
    api: dict[str, object],
    *,
    seed: int,
) -> dict[str, object]:
    """Build the JSON manifest with reproducibility and file fingerprints."""
    return {
        "schema": "gwexpy-studio.s2-diagnosis-reference.v1",
        "seed": seed,
        "calibration_seeds": list(CALIBRATION_SEEDS),
        "sample_rate_hz": RATE_HZ,
        "channels": UNITS,
        "channel_metadata": CHANNEL_METADATA,
        "time_gps_s": {
            "background": [EPOCH_S, EPOCH_S + BACKGROUND_S],
            "injection": [EPOCH_S + BACKGROUND_S, EPOCH_S + TOTAL_S],
        },
        "band_hz": list(BAND_HZ),
        "sweep": {
            "start_s_after_injection": SWEEP_START_S,
            "duration_s": SWEEP_DURATION_S,
            "frequency_hz": list(SWEEP_HZ),
            "trajectory": "linear",
            "taper": "tukey(alpha=0.2)",
            "amplitude_m": SWEEP_AMPLITUDE_M,
        },
        "welch": {
            "fft_s": FFT_S,
            "overlap_s": 0.0,
            "window": "periodic Hann",
            "detrend": "constant",
            "average": "mean",
            "scaling": "density",
            "fit_blocks": N_BLOCKS,
        },
        "hht": {
            "emd_method": "emd",
            "sift_max_iter": 100,
            "max_imf": 4,
            "weight": "ia2",
            "if_policy": "drop",
            "finite_only": True,
        },
        "truth": summary["truth"],
        "evidence": {
            "coupling": summary["coupling"],
            "ranking": summary["ranking"],
            "bootstrap": summary["bootstrap"],
            "chirp": summary["chirp"],
            "fit": summary["fit"],
            "fit_calibration": summary["fit_calibration"],
        },
        "versions": api,
        "array_sha256": {
            name: _sha256_bytes(np.asarray(value).tobytes())
            for name, value in sorted(arrays.items())
        },
    }


def write_reference(destination: Path, *, seed: int = SEED) -> dict[str, object]:
    """Write ``measurement.h5``, ``spectra.npz`` and ``reference.json``."""
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(f"choose a new output directory: {destination}")
    gwexpy.register_all()
    channels = measurement(seed)
    arrays, summary = analyze(channels)
    api = fixed_api_probe()
    with TemporaryDirectory(dir=destination.parent) as temporary:
        output = Path(temporary) / "reference"
        output.mkdir()
        measurement_path = output / "measurement.h5"
        channels.write(str(measurement_path), format="hdf5")
        blinded = TimeSeriesDict()
        for key, series in channels.items():
            label = CHANNEL_METADATA[key]["display_name"]
            blinded[label] = TimeSeries(
                series.value.copy(),
                t0=EPOCH_S,
                sample_rate=RATE_HZ,
                unit=series.unit,
                name=label,
            )
        blinded.write(str(output / "task.h5"), format="hdf5")
        np.savez(output / "spectra.npz", **arrays)
        manifest = _manifest(summary, arrays, api, seed=seed)
        (output / "reference.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        output.rename(destination)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--seed", type=int, default=SEED)
    arguments = parser.parse_args()
    print(
        json.dumps(
            write_reference(arguments.destination, seed=arguments.seed), indent=2
        )
    )
