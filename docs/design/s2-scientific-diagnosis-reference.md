# S2 scientific-diagnosis reference

`examples/s2_diagnosis_reference.py` is the independent numerical oracle for
the S2 lanes.  It intentionally does not import `gwexpy_studio`; only SciPy
computes the PSD, coherence, block-bootstrap interval, and injection-minus-
background coupling ratio.  GWexpy is used to serialize the input
`measurement.h5` and to run the fixed API smoke probe.

## Fixed mock

- PCG64 seed `12001`; calibration seeds are `0..31`.
- Sample rate `512 Hz`; GPS start `1400000000`; 256 s background followed by
  256 s injection.
- `main` has a positive-slope background
  `B(f) = B0 [1 + 0.06 clip((f - 120 Hz)/Hz, -10, 10)]`, where
  `B0 = 2 (0.15 m)^2 / (512 Hz)`.  `witness` and `control` have independent
  white noise with RMS `0.05 V` and `0.15 V`.
- A common Lorentzian process has center `120 Hz`, FWHM `1.2 Hz`, and a
  reproducibly normalized RMS of `0.12`.  It is added only in the injection,
  with gains `2 m` for `main` and `1 V` for `witness`; `control` has gain zero.
- `main` also receives a tapered linear chirp from `40` to `80 Hz`, starting
  48 s into the injection and lasting 32 s, with a `0.30 m` peak amplitude.
  This is deliberately outside the 114--126 Hz fit band and is strong enough
  to remain traceable in both native CWT and HHT maps at their display grids.

The reference PSD uses non-overlapping 8 s periodic-Hann blocks, a one-sided
linear density, and constant detrending.  The coupling ratio is

`sqrt((PSD_main,injection - PSD_main,background) /
      (PSD_candidate,injection - PSD_candidate,background))`.

Only finite positive numerator and denominator bins are valid.  Candidate
ranking is the mean squared coherence over all valid 114--126 Hz bins, not a
top-bin average.  The score interval is a 95% block bootstrap over synchronized
32 s blocks, with seed `12002` and 64 resamples.  The manifest records the
interval, valid-bin count, ratio unit (`m/V`), and the input-array fingerprints.

## Fixed GWexpy probe and dependencies

The check environment is pinned to GWexpy `0.3.0b1`, NumPy `2.5.2`, SciPy
`1.18.1`, and iminuit `2.33.0`.  GWexpy's CWT and HHT are optional APIs, so the
Studio wheel explicitly declares `PyWavelets>=1.7,<2` and
`EMD-signal>=1.6,<2`; the Linux/Python-3.12 constraints pin them to PyWavelets
`1.10.0` and EMD-signal `1.10.16`.  The probe exercises:

- `TimeSeries.cwt(..., output="spectrogram")`;
- deterministic `TimeSeries.hht(emd_method="emd", weight="ia2", ...)`;
- `Bruco.compute` and `CouplingFunctionAnalysis.compute` signatures;
- a one-second Hann PSD.

Run the reference in a clean environment with:

```sh
PYTHONPATH=src python -m examples.s2_diagnosis_reference /tmp/s2-reference
```

The generated `reference.json`, `spectra.npz`, and `measurement.h5` are the
inputs for the downstream CWT/HHT, ranking, fit, persistence, and replay lanes.

## Clean-wheel verification record

On 2026-12-11 the wheel was built from the working tree as
`gwexpy_studio-0.1.0a1-py3-none-any.whl` with SHA-256
`c97306625493183c3118d413cab32ada2a63536ea0b8a583c3e3396387bfb068`.
It installed into a pure Python-3.12 virtual environment with the pinned
constraints; `pip check` reported no broken requirements.  The installed wheel
then imported Studio and GWexpy `0.3.0b1`, and the fixed probe returned 257
BruCo rows, 137 valid coupling bins, and an `[1024, 8]` HHT map.  The WSL
launcher emitted a non-fatal `/etc/fstab` mount warning on each invocation.


## Researcher observation protocol

Give the participant only `task.h5`. Its channel keys and series names use
neutral labels. Keep the generator, mapping, reference files and numerical
targets with the observer. Use one project for the three tasks.

1. Open the HDF5 recording as a TimeSeriesDict. In S2 Scientific Diagnosis,
   use channel_a as the target. Locate a transient and a persistent feature
   in both maps. Drag to mark a region and save it under a distinct name.
2. Compare channel_b and channel_c using the background and injection
   intervals. Inspect each coupling curve, sort the ranking and record a
   decision with a reason. Record any assistance before revealing the
   control designation. After revealing it, enter the sensor roles and
   positions and run the comparison again to inspect the control score.
3. Prepare the block PSD for the recorded injection. Run the four conditions,
   choose two, inspect residuals and explain the difference between a
   condition change and a statistical standard error. Save the decision,
   reopen the project, restore the data and locate both decisions.

For each task record the actions taken, result and selection IDs, reason,
assistance, stopping point, and whether the participant could explain the
evidence after reopening. Record automated checks separately. No participant
observation has been recorded yet.
