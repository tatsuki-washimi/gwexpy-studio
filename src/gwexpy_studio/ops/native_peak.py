"""Single-resonance fit of the original linear PSD bins."""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np

from .native_results import ScientificResult


def peak_defaults(frequency, power, low, high):
    """Resolve the reference initial values and physical bounds on selected bins."""
    if not np.isfinite([low, high]).all() or low > high:
        raise ValueError("Enter an increasing, finite fit band in Hz")
    start, stop = (
        np.searchsorted(frequency, low),
        np.searchsorted(frequency, high, side="right"),
    )
    f, y = frequency[start:stop], power[start:stop]
    if not len(f):
        raise ValueError("Fit band contains no PSD bins")
    if np.iscomplexobj(y) or not np.isfinite(y).all() or np.any(y < 0):
        raise ValueError("Fit requires finite, nonnegative linear power density")
    if np.max(y) == np.min(y):
        raise ValueError("Fit band has no peak above background")
    return {
        "background": [float(np.min(y)), 0.0, None],
        "height": [float(np.ptp(y)), 0.0, None],
        "center": [float(f[np.argmax(y)]), float(f[0]), float(f[-1])],
        "width": [2.0, 0.0, None],
    }


def peak_profile(frequency, background, height, center, width):
    """Return power density at each frequency, with width equal to excess FWHM."""
    return background + height / (1 + 4 * ((frequency - center) / width) ** 2)


def fit_peak(inputs, params):
    """Fit a single Lorentzian with GWexpy and retain curves, units and limits."""
    from gwexpy.fitting import fit_series
    from gwexpy.frequencyseries import FrequencySeries, FrequencySeriesDict

    psd = inputs["self"]
    frequency = psd.frequencies.to_value("Hz")
    low, high = params["low"], params["high"]
    defaults = peak_defaults(frequency, psd.value, low, high)
    start = int(np.searchsorted(frequency, low))
    stop = int(np.searchsorted(frequency, high, side="right"))
    f, observed = frequency[start:stop], psd[start:stop]
    fixed_zero = params["background_model"] == "zero"
    if len(f) <= (3 if fixed_zero else 4):
        raise ValueError("Fit needs more original PSD bins than free parameters")
    settings = dict(params.get("settings", defaults))
    if set(settings) != set(defaults):
        raise ValueError("Specify background, height, center and width")
    if fixed_zero:
        settings["background"] = [0.0, 0.0, None]
    # Scale both PSD amplitudes by one constant. This conditions tiny physical
    # units without changing the relative weighting of any bin.
    scale = float(np.max(observed.value))
    initials, limits = {}, {}
    for key, (initial, lower, upper) in settings.items():
        if (
            not np.isfinite(initial)
            or lower is None
            or not np.isfinite(lower)
            or lower < 0
            or initial < lower
            or (
                upper is not None
                and (not np.isfinite(upper) or upper <= lower or initial > upper)
            )
            or (key == "width" and initial <= 0)
            or (key == "center" and (lower < f[0] or upper is None or upper > f[-1]))
        ):
            raise ValueError(f"Invalid initial value or bounds for {key}")
        factor = scale if key in ("height", "background") else 1.0
        initials[key] = initial / factor
        limits[key] = (lower / factor, None if upper is None else upper / factor)

    scaled = FrequencySeries(observed.value / scale, frequencies=f)
    fit = fit_series(
        scaled,
        peak_profile,
        p0=initials,
        limits=limits,
        fixed=["background"] if fixed_zero else None,
    )
    # Refine the public Minuit result on the same objective. Its default EDM
    # target is designed for inference, rather than reproducible point estimates.
    fit.minuit.tol = 1e-10
    fit.minuit.migrad()
    if not fit.minuit.valid:
        minimum = fit.minuit.fmin
        if minimum.has_reached_call_limit:
            reason = "evaluation limit reached"
        elif minimum.is_above_max_edm:
            reason = "estimated distance to the minimum exceeds the stopping criterion"
        else:
            reason = "Minuit could not establish a valid minimum"
        raise ValueError(
            f"{psd.name}: Lorentzian fit did not converge in {low}–{high} Hz ({reason})"
        )
    estimates = {key: float(fit.minuit.values[key]) for key in defaults}
    estimates["height"] *= scale
    estimates["background"] *= scale
    width, center = estimates["width"], estimates["center"]
    if width <= 0 or not np.isfinite([*estimates.values(), center / width]).all():
        raise ValueError("Fit produced an invalid resonance width or Q")
    model = observed.copy()
    model[:] = peak_profile(f, **estimates) * observed.unit
    model.name = f"Lorentzian · {psd.name}"
    residual = observed - model
    residual.name = f"Observed − model · {psd.name}"
    df = float(observed.df.to_value("Hz"))
    return ScientificResult(
        value=FrequencySeriesDict(model=model, residual=residual),
        details={
            **estimates,
            "q_res": center / width,
            "unit": str(observed.unit),
            "first_hz": float(f[0]),
            "last_hz": float(f[-1]),
            "bins": len(f),
            "df_hz": df,
            "resolution_limited": width <= df,
            "status": "converged",
            "objective": "unweighted linear PSD",
            "settings": settings,
        },
    )


def lorentzian_linear_profile(
    frequency, background, slope, height, center, width, reference=None
):
    """Lorentzian over a linear background, optionally anchored at ``reference``."""
    if reference is None:
        reference = center
    frequency = np.asarray(frequency, dtype=float)
    return (
        background
        + slope * (frequency - reference)
        + height / (1 + 4 * ((frequency - center) / width) ** 2)
    )


def _comparison_inputs(inputs):
    """Resolve a block PSD object, accepting a selected PSD member too."""
    observed = inputs.get("self")
    if observed is None:
        raise ValueError("Resonance comparison requires a PSD input")
    sem = inputs.get("sem")
    if type(observed).__name__ == "FrequencySeriesDict":
        try:
            sem = observed["sem"] if sem is None else sem
            observed = observed["psd"]
        except (KeyError, TypeError) as exc:
            raise ValueError("Block PSD input must contain 'psd' and 'sem'") from exc
    if type(observed).__name__ != "FrequencySeries":
        raise TypeError("Resonance comparison requires a FrequencySeries PSD")
    if sem is not None and type(sem).__name__ != "FrequencySeries":
        raise TypeError("PSD SEM must be a FrequencySeries")
    if sem is not None:
        f_sem = np.asarray(sem.frequencies.to_value("Hz"), dtype=float)
        f_obs = np.asarray(observed.frequencies.to_value("Hz"), dtype=float)
        if not np.array_equal(f_sem, f_obs):
            raise ValueError("PSD and SEM must use exactly the same frequency bins")
    return observed, sem


def _covariance_matrix(minuit, names):
    covariance = getattr(minuit, "covariance", None)
    if covariance is None:
        return np.full((len(names), len(names)), np.nan, dtype=float)
    try:
        matrix = np.array(covariance.to_matrix(names), dtype=float, copy=True)
    except (AttributeError, TypeError, ValueError):
        try:
            matrix = np.array(covariance, dtype=float, copy=True)
        except (TypeError, ValueError):
            return np.full((len(names), len(names)), np.nan, dtype=float)
    if matrix.shape != (len(names), len(names)):
        return np.full((len(names), len(names)), np.nan, dtype=float)
    return (matrix + matrix.T) / 2


def _fit_condition(f, y, sigma, *, background_model, weighted, settings):
    """Fit one branch on already-selected common bins with GWexpy fitting."""
    from gwexpy.fitting import fit_series
    from gwexpy.frequencyseries import FrequencySeries

    peak = float(np.max(y))
    floor = float(np.min(y))
    # ``y`` may be a calibrated SI PSD (~1e-44); an absolute machine-epsilon
    # floor would overwhelm that signal.  The smallest positive float is only
    # a nonzero guard and remains negligible at every physical scale.
    height = max(float(np.ptp(y)), np.finfo(float).tiny)
    center = float(f[np.argmax(y)])
    width = float(max(np.median(np.diff(f)) * 2, (f[-1] - f[0]) / 10))
    if background_model == "constant":
        names = ["background", "height", "center", "width"]
        model = peak_profile
        defaults = {
            "background": floor,
            "height": height,
            "center": center,
            "width": width,
        }
        limits = {
            "background": (0.0, None),
            "height": (0.0, None),
            "center": (float(f[0]), float(f[-1])),
            "width": (np.finfo(float).tiny, None),
        }
    else:
        names = ["background", "slope", "height", "center", "width"]
        # The linear background's origin is fixed at the selected-band centre;
        # it is not allowed to move with the Lorentzian centre estimate.
        reference = float((f[0] + f[-1]) / 2)

        def model(frequency, background, slope, height, center, width):
            return lorentzian_linear_profile(
                frequency,
                background,
                slope,
                height,
                center,
                width,
                reference=reference,
            )

        defaults = {
            "background": floor,
            "slope": 0.0,
            "height": height,
            "center": center,
            "width": width,
        }
        limits = {
            "background": (0.0, None),
            "slope": (None, None),
            "height": (0.0, None),
            "center": (float(f[0]), float(f[-1])),
            "width": (np.finfo(float).tiny, None),
        }
    if settings is not None:
        if not isinstance(settings, Mapping) or set(settings) - set(names):
            raise ValueError("Fit settings contain an unknown parameter")
        defaults.update({key: float(value) for key, value in settings.items()})
    if not np.isfinite(list(defaults.values())).all():
        raise ValueError("Fit initial values must be finite")
    if defaults["center"] < f[0] or defaults["center"] > f[-1]:
        defaults["center"] = center
    if defaults["width"] <= 0:
        raise ValueError("Fit width must be positive")

    # Keep tiny SI PSD values numerically well-conditioned.  The conversion is
    # explicit so covariance and residuals are returned in physical units.
    scale = max(peak, np.finfo(float).tiny)
    factors = {name: 1.0 for name in names}
    for name in ("background", "height", "slope"):
        if name in factors:
            factors[name] = scale
    initials = {name: defaults[name] / factors[name] for name in names}
    scaled_limits = {
        name: (
            None if bounds[0] is None else bounds[0] / factors[name],
            None if bounds[1] is None else bounds[1] / factors[name],
        )
        for name, bounds in limits.items()
    }
    series = FrequencySeries(y / scale, frequencies=f)
    sigma_scaled = None if sigma is None else sigma / scale
    fit = fit_series(
        series,
        model,
        p0=initials,
        limits=scaled_limits,
        sigma=sigma_scaled if weighted else None,
    )
    # fit_series has already run MIGRAD/HESSE.  A second ultra-tight MIGRAD is
    # harmful for dimensional PSDs around 1e-44 (the EDM is then compared in a
    # badly scaled objective); retain the first valid public fit instead.
    if not fit.minuit.valid:
        fit.minuit.migrad()
    if not fit.minuit.valid:
        minimum = fit.minuit.fmin
        if minimum.has_reached_call_limit:
            reason = "evaluation limit reached"
        elif minimum.is_above_max_edm:
            reason = "estimated distance to the minimum exceeds the stopping criterion"
        else:
            reason = "Minuit could not establish a valid minimum"
        raise ValueError(
            f"Lorentzian {background_model} fit did not converge ({reason})"
        )

    estimate = {name: float(fit.minuit.values[name]) * factors[name] for name in names}
    if estimate["width"] <= 0 or estimate["height"] < 0:
        raise ValueError("Fit produced an invalid resonance width or height")
    predicted = model(f, **estimate)
    residual = y - predicted
    fmin = fit.minuit.fmin
    covariance_status = {
        "has_covariance": bool(getattr(fmin, "has_covariance", False)),
        "has_posdef_covar": bool(getattr(fmin, "has_posdef_covar", False)),
        "has_accurate_covar": bool(getattr(fmin, "has_accurate_covar", False)),
        "has_made_posdef_covar": bool(getattr(fmin, "has_made_posdef_covar", False)),
    }
    if not covariance_status["has_covariance"]:
        raise ValueError(
            "Fit covariance unavailable; point estimates are not inferential"
        )
    if not covariance_status["has_posdef_covar"]:
        raise ValueError("Fit covariance is singular or not positive semidefinite")
    boundary_parameters = []
    for name in names:
        parameter = fit.minuit.params[name]
        value = float(fit.minuit.values[name])
        lower = getattr(parameter, "lower_limit", None)
        upper = getattr(parameter, "upper_limit", None)
        tolerance = max(abs(value) * 1e-8, 1e-12)
        if lower is not None and abs(value - float(lower)) <= tolerance:
            boundary_parameters.append(name + ":lower")
        if upper is not None and abs(value - float(upper)) <= tolerance:
            boundary_parameters.append(name + ":upper")
    cov = _covariance_matrix(fit.minuit, names)
    transform = np.asarray([factors[name] for name in names], dtype=float)
    cov *= transform[:, None] * transform[None, :]
    if not weighted:
        dof = len(f) - len(names)
        if dof <= 0:
            raise ValueError(
                "Unweighted covariance needs positive residual degrees of freedom"
            )
        residual_variance = float(np.sum((residual / scale) ** 2) / dof)
        cov *= residual_variance
        covariance_assumption = (
            "independent bins; covariance scaled by unweighted residual variance"
        )
    else:
        covariance_assumption = "independent bins; SEM supplied as known absolute sigma"
    if not np.isfinite(cov).all():
        raise ValueError("Fit covariance is not finite")
    diagonal = np.diag(cov)
    if np.any(diagonal <= 0):
        raise ValueError("Fit covariance has nonpositive parameter variance")
    diagonal_scale = np.sqrt(diagonal)
    correlation = cov / np.outer(diagonal_scale, diagonal_scale)
    correlation = (correlation + correlation.T) / 2
    eigenvalues, eigenvectors = np.linalg.eigh(correlation)
    tolerance = max(1e-12, float(np.max(np.abs(eigenvalues))) * 1e-10)
    if float(np.min(eigenvalues)) < -tolerance:
        raise ValueError("Fit covariance is not positive semidefinite")
    # HESSE can leave a tiny negative eigenvalue from floating point roundoff;
    # project only that numerical noise away before persisting the matrix.  The
    # correlation-space projection avoids contaminating tiny SI variances with
    # large-Hz eigenvectors.
    if np.any(eigenvalues < 0):
        correlation = (eigenvectors * np.maximum(eigenvalues, 0.0)) @ eigenvectors.T
        cov = correlation * np.outer(diagonal_scale, diagonal_scale)
        cov = (cov + cov.T) / 2
    # The parameter order is stable and is persisted with the covariance.
    center_index = names.index("center")
    width_index = names.index("width")
    q = estimate["center"] / estimate["width"]
    gradient = np.zeros(len(names), dtype=float)
    gradient[center_index] = 1 / estimate["width"]
    gradient[width_index] = -estimate["center"] / estimate["width"] ** 2
    q_variance = float(gradient @ cov @ gradient)
    if q_variance < -1e-12:
        raise ValueError(
            "Fit covariance is not positive semidefinite for Q propagation"
        )
    q_error = float(np.sqrt(max(0.0, q_variance)))
    return {
        "parameters": estimate,
        "parameter_order": names,
        "covariance": cov,
        "parameter_errors": np.sqrt(np.maximum(0.0, np.diag(cov))),
        "q_res": float(q),
        "q_std_err": q_error,
        "q_error": q_error,
        "q_variance": q_variance,
        "residual": residual,
        "model": predicted,
        "residual_rms": float(np.sqrt(np.mean(residual**2))),
        "covariance_assumption": covariance_assumption,
        "covariance_status": covariance_status,
        "boundary_parameters": boundary_parameters,
        "covariance_reliable": covariance_status["has_accurate_covar"]
        and not covariance_status["has_made_posdef_covar"],
        "linear_reference_hz": (
            float((f[0] + f[-1]) / 2) if background_model == "linear" else None
        ),
        "dof": int(len(f) - len(names)),
        "weighted": bool(weighted),
    }


def fit_resonance_comparison(inputs, params):
    """Fit constant/linear backgrounds with and without the common PSD SEM.

    Four branches are always evaluated on one selected ``f``/``y`` array:
    ``constant_unweighted``, ``constant_absolute_sem``,
    ``linear_unweighted`` and ``linear_absolute_sem``.  The output contains
    typed model/residual curves for each branch and scalar inference details.
    """
    observed, sem_series = _comparison_inputs(inputs)
    frequencies = np.asarray(observed.frequencies.to_value("Hz"), dtype=float)
    values = np.asarray(observed.value, dtype=float)
    if frequencies.ndim != 1 or len(frequencies) < 2:
        raise ValueError("PSD fit requires at least two frequency bins")
    if not np.all(np.isfinite(frequencies)) or not np.all(
        frequencies[1:] > frequencies[:-1]
    ):
        raise ValueError("PSD frequencies must be finite and strictly increasing")
    if np.iscomplexobj(values) or not np.isfinite(values).all() or np.any(values < 0):
        raise ValueError("Fit requires finite, nonnegative linear power density")
    low = float(params.get("low", frequencies[0]))
    high = float(params.get("high", frequencies[-1]))
    if not np.isfinite((low, high)).all() or low >= high:
        raise ValueError("Enter an increasing, finite fit band in Hz")
    selected = (frequencies >= low) & (frequencies <= high)
    if not np.any(selected):
        raise ValueError("Fit band contains no PSD bins")
    f = frequencies[selected]
    y = values[selected]
    sem = None
    sem_failure = "Absolute SEM requires a SEM series" if sem_series is None else None
    if sem_series is not None:
        sem_all = np.asarray(sem_series.to_value(observed.unit), dtype=float)
        sem = sem_all[selected]
        if not np.isfinite(sem).all() or np.any(sem <= 0):
            sem_failure = (
                "absolute-SEM fit unavailable: every selected PSD bin needs "
                "a positive finite SEM"
            )
            sem = None
    # Four branches have respectively 4, 4, 5 and 5 free parameters.
    if len(f) <= 5:
        raise ValueError("Fit needs more common PSD bins than free parameters")
    settings = params.get("settings")
    if settings is not None and not isinstance(settings, Mapping):
        raise ValueError("settings must be a mapping")
    branches = {}
    for name, background, weighted in (
        ("constant_unweighted", "constant", False),
        ("constant_absolute_sem", "constant", True),
        ("linear_unweighted", "linear", False),
        ("linear_absolute_sem", "linear", True),
    ):
        branch_settings = settings.get(name) if isinstance(settings, Mapping) else None
        if weighted and sem_failure is not None:
            branches[name] = {
                "status": "failed",
                "failure_reason": sem_failure,
                "weighted": True,
            }
            continue
        try:
            branches[name] = _fit_condition(
                f,
                y,
                sem,
                background_model=background,
                weighted=weighted,
                settings=branch_settings,
            )
            branches[name]["status"] = "converged"
        except ValueError as exc:
            branches[name] = {
                "status": "failed",
                "failure_reason": str(exc),
                "weighted": weighted,
            }

    baseline = branches["constant_unweighted"].get("parameters", {})
    for branch in branches.values():
        if branch.get("status") != "converged":
            continue
        branch["delta_from_baseline"] = {
            key: (
                float(branch["parameters"][key] - baseline[key])
                if key in baseline
                else None
            )
            for key in branch["parameters"]
        }

    from gwexpy.frequencyseries import FrequencySeries, FrequencySeriesDict

    def curve(values_, name):
        result = FrequencySeries(values_, frequencies=f, unit=observed.unit, name=name)
        result.attrs = {"fit_band_hz": [float(f[0]), float(f[-1])]}
        return result

    output = {
        "observed": curve(y, f"Observed PSD: {observed.name or 'PSD'}"),
    }
    if sem is not None:
        output["sem"] = curve(sem, f"PSD SEM: {observed.name or 'PSD'}")
    for name, branch in branches.items():
        if branch.get("status") == "converged":
            output[f"{name}_model"] = curve(branch["model"], f"{name} model")
            output[f"{name}_residual"] = curve(branch["residual"], f"{name} residual")
    details_branches = {}
    for name, branch in branches.items():
        if branch.get("status") != "converged":
            details_branches[name] = {
                "status": "failed",
                "weighting": (
                    "absolute_sem" if name.endswith("absolute_sem") else "unweighted"
                ),
                "failure_reason": branch.get("failure_reason", "unknown fit failure"),
                "fit_band_hz": [float(f[0]), float(f[-1])],
                "bins": int(len(f)),
                "unit": str(observed.unit),
                "frequency_unit": "Hz",
            }
            continue
        serial = {
            "status": "converged",
            "background_model": ("linear" if name.startswith("linear") else "constant"),
            "weighting": (
                "absolute_sem" if name.endswith("absolute_sem") else "unweighted"
            ),
            "parameters": {
                key: float(value) for key, value in branch["parameters"].items()
            },
            "parameter_order": branch["parameter_order"],
            "parameter_errors": [float(value) for value in branch["parameter_errors"]],
            "covariance": branch["covariance"].tolist(),
            "parameter_covariance": branch["covariance"].tolist(),
            "q_res": float(branch["q_res"]),
            "q_std_err": float(branch["q_std_err"]),
            "q_error": float(branch["q_error"]),
            "q_variance": float(branch["q_variance"]),
            "residual_rms": float(branch["residual_rms"]),
            "residual_rms_unit": str(observed.unit),
            "covariance_assumption": branch["covariance_assumption"],
            "covariance_status": branch["covariance_status"],
            "covariance_reliable": branch["covariance_reliable"],
            "boundary_parameters": branch["boundary_parameters"],
            "linear_reference_hz": branch["linear_reference_hz"],
            "dof": branch["dof"],
            "delta_from_baseline": branch["delta_from_baseline"],
            "unit": str(observed.unit),
            "frequency_unit": "Hz",
            "center_unit": "Hz",
            "width_unit": "Hz",
            "q_unit": "dimensionless",
            "parameter_units": {
                key: (
                    "Hz"
                    if key in {"center", "width"}
                    else f"{observed.unit} / Hz"
                    if key == "slope"
                    else str(observed.unit)
                )
                for key in branch["parameters"]
            },
        }
        # Expose the common names as a flat details contract as well as the
        # nested parameter map.  This is convenient for UI tables and mirrors
        # the S1 execution details.
        serial.update(serial["parameters"])
        details_branches[name] = serial
    return ScientificResult(
        value=FrequencySeriesDict(output),
        details={
            "method": "GWexpy fit_series Lorentzian comparison",
            "fit_band_hz": [float(f[0]), float(f[-1])],
            "bins": int(len(f)),
            "df_hz": float(np.median(np.diff(f))) if len(f) > 1 else None,
            "unit": str(observed.unit),
            "frequency_unit": "Hz",
            "sem_used": sem is not None,
            "sem_available": sem is not None,
            "sem_failure_reason": sem_failure,
            "branches": details_branches,
            "deltas": {
                name: branch.get("delta_from_baseline")
                for name, branch in branches.items()
                if branch.get("status") == "converged"
            },
            "baseline_branch": "constant_unweighted",
            "same_bins": True,
        },
    )


def fit_resonance_condition(inputs, params):
    """Fit one named S2 condition as an independently addressable result.

    The aggregate helper remains useful for notebooks and scientific tests;
    this operation is the provenance primitive used by the application so
    each successful condition receives its own graph/object ID and decision.
    """
    branch_name = str(params.get("branch", ""))
    valid_names = {
        "constant_unweighted": ("constant", False),
        "constant_absolute_sem": ("constant", True),
        "linear_unweighted": ("linear", False),
        "linear_absolute_sem": ("linear", True),
    }
    if branch_name not in valid_names:
        raise ValueError(f"Unknown resonance condition: {branch_name!r}")
    aggregate_params = dict(params)
    aggregate_params.pop("branch", None)
    aggregate = fit_resonance_comparison(inputs, aggregate_params)
    branch = aggregate.details["branches"][branch_name]
    values = aggregate.value
    from gwexpy.frequencyseries import FrequencySeriesDict

    if branch["status"] == "failed":
        return ScientificResult(
            value=FrequencySeriesDict({"observed": values["observed"]}),
            details={**branch, "branch": branch_name},
        )
    output = {
        "observed": values["observed"],
        "model": values[f"{branch_name}_model"],
        "residual": values[f"{branch_name}_residual"],
    }
    if "sem" in values:
        output["sem"] = values["sem"]
    return ScientificResult(
        value=FrequencySeriesDict(output),
        details={
            **branch,
            "branch": branch_name,
            "same_bins": aggregate.details["same_bins"],
            "fit_band_hz": aggregate.details["fit_band_hz"],
            "bins": aggregate.details["bins"],
            "df_hz": aggregate.details["df_hz"],
            "all_conditions": tuple(valid_names),
            "sem_available": "sem" in values,
        },
    )


# Friendly aliases used by application code and external notebooks.
compare_resonance_fits = fit_resonance_comparison
fit_peak_comparison = fit_resonance_comparison
