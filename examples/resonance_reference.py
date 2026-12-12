"""Generate the S1 measurement and its independent numerical reference."""

import argparse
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
RATE_HZ = 512
EPOCH_S = 1_400_000_000
INTERVAL_S = 256
CENTER_HZ = 120.0
FWHM_HZ = 1.2
BAND_HZ = (114.0, 126.0)
FFT_S = 8
OVERLAP_S = 4
UNITS = {"main": "m", "witness": "V", "control": "V"}


def lorentzian(frequency, background, height, center, width):
    """Return a linear PSD with width measured at half the excess peak height."""
    return background + height / (1 + 4 * ((frequency - center) / width) ** 2)


def measurement(seed=SEED):
    """Draw three synchronous channels with a shared line only in the second half."""
    rng = np.random.Generator(np.random.PCG64(seed))
    count = INTERVAL_S * RATE_HZ
    frequency = np.fft.rfftfreq(count, 1 / RATE_HZ)
    # Filtering white noise by sqrt(power) gives the specified ensemble PSD.
    shape = 1 / np.sqrt(1 + 4 * ((frequency - CENTER_HZ) / FWHM_HZ) ** 2)
    shared = np.fft.irfft(shape * np.fft.rfft(rng.normal(size=count)), n=count)
    channels = TimeSeriesDict()
    for name, gain, noise in (
        ("main", 2.0, 0.15),
        ("witness", 1.0, 0.05),
        ("control", 0.0, 0.15),
    ):
        values = rng.normal(scale=noise, size=2 * count)
        values[count:] += gain * shared
        channels[name] = TimeSeries(
            values, t0=EPOCH_S, sample_rate=RATE_HZ, unit=UNITS[name], name=name
        )
    return channels


def analyze(channels):
    """Compute SciPy reference arrays and scalar estimates on the original grid."""
    welch = dict(
        fs=RATE_HZ,
        window="hann",
        nperseg=FFT_S * RATE_HZ,
        noverlap=OVERLAP_S * RATE_HZ,
        detrend="constant",
    )
    arrays = {}
    count = INTERVAL_S * RATE_HZ
    for name, section in (
        ("baseline", slice(0, count)),
        ("target", slice(count, None)),
    ):
        main = channels["main"].value[section]
        frequency, psd = signal.welch(main, **welch)
        arrays[f"{name}_main_psd"] = psd
        for sensor in ("witness", "control"):
            auxiliary = channels[sensor].value[section]
            _, coherence = signal.coherence(auxiliary, main, **welch)
            arrays[f"{name}_{sensor}_coherence"] = coherence
        witness = channels["witness"].value[section]
        _, cross = signal.csd(witness, main, **welch)
        _, auto = signal.welch(witness, **welch)
        arrays[f"{name}_transfer_main_over_witness"] = cross / auto

    arrays["frequency_hz"] = frequency
    band = (frequency >= BAND_HZ[0]) & (frequency <= BAND_HZ[1])
    f = frequency[band]
    y = arrays["target_main_psd"][band]
    parameters, _ = curve_fit(
        lorentzian,
        f,
        y,
        p0=(min(y), max(y) - min(y), f[np.argmax(y)], 2.0),
        bounds=([0, 0, f[0], 0], [np.inf, np.inf, f[-1], np.inf]),
        ftol=1e-12,
        xtol=1e-12,
        gtol=1e-12,
    )
    background, height, center, width = parameters
    arrays["fit_frequency_hz"] = f
    arrays["fit_model_psd"] = lorentzian(f, *parameters)
    arrays["fit_residual_psd"] = y - arrays["fit_model_psd"]
    summary = {
        "center_hz": center,
        "fwhm_hz": width,
        "q_res": center / width,
        "background_m2_per_hz": background,
        "height_m2_per_hz": height,
        "target_to_baseline_band_power": y.mean()
        / arrays["baseline_main_psd"][band].mean(),
        "target_mean_witness_coherence": arrays["target_witness_coherence"][
            band
        ].mean(),
        "target_mean_control_coherence": arrays["target_control_coherence"][
            band
        ].mean(),
    }
    return arrays, summary


def write_reference(destination):
    """Write a Studio-readable HDF5 measurement, arrays and manifest together."""
    if destination.exists():
        raise FileExistsError(f"Choose a new output directory: {destination}")
    gwexpy.register_all()
    with TemporaryDirectory(dir=destination.parent) as temp:
        output = Path(temp) / "reference"
        output.mkdir()
        path = output / "measurement.h5"
        measurement().write(str(path), format="hdf5")
        arrays, summary = analyze(TimeSeriesDict.read(str(path), format="hdf5"))
        np.savez(output / "spectra.npz", **arrays)
        manifest = {
            "seed": SEED,
            "sample_rate_hz": RATE_HZ,
            "channels": UNITS,
            "time_gps_s": {
                "baseline": [EPOCH_S, EPOCH_S + INTERVAL_S],
                "target": [EPOCH_S + INTERVAL_S, EPOCH_S + 2 * INTERVAL_S],
            },
            "band_hz": BAND_HZ,
            "welch": {
                "fft_s": FFT_S,
                "overlap_s": OVERLAP_S,
                "window": "periodic Hann",
                "detrend": "constant",
                "average": "mean",
            },
            "truth": {
                "center_hz": CENTER_HZ,
                "fwhm_hz": FWHM_HZ,
                "q_res": CENTER_HZ / FWHM_HZ,
            },
            "estimates": summary,
            "versions": {pkg: version(pkg) for pkg in ("numpy", "scipy", "gwexpy")},
        }
        (output / "reference.json").write_text(
            json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        output.rename(destination)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="A new directory for the files")
    print(json.dumps(write_reference(parser.parse_args().destination), indent=2))
