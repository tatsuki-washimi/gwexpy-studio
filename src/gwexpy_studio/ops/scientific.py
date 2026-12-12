"""Operation schemas and standalone emitters for strict scientific tools."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from types import MappingProxyType
from typing import Any

from .native_arithmetic import SCIENCE_OPERATORS, science_arithmetic
from .native_containers import SCIENCE_KINDS
from .native_diagnosis import science_diagnosis
from .native_filters import SCIENCE_FILTER_NAMES, science_filter
from .native_measurements import science_hilbert, science_lock_in
from .native_peak import fit_peak, fit_resonance_comparison, fit_resonance_condition
from .native_psd import block_mean_psd
from .native_selection import selected_slice
from .native_spectral import fixed_q_map, science_resample, science_spectral
from .native_time_frequency import science_time_frequency
from .spec import OperationSpec, ParamSpec


def _science_emit(helper: str, operation: str, context: Mapping[str, Any]) -> str:
    """Emit the shared deterministic public-native helper invocation."""
    inputs = (
        "{"
        + ", ".join(
            f"{role!r}: {variable}" for role, variable in context["inputs"].items()
        )
        + "}"
    )
    if helper == "science_filter" and context.get("details", {}).get("filter_recipes"):
        return (
            f"{context['variable']} = science_filter_from_recipes("
            f"{inputs}, {context['details']!r})"
        )
    unwrap = ".value" if helper in (
        "science_filter",
        "selected_slice",
        "science_time_frequency",
    ) else ""
    return (
        f"{context['variable']} = {helper}("
        f"{operation!r}, {inputs}, {context['params']!r}){unwrap}"
    )


_ARITHMETIC_PARAMS = (
    ParamSpec(
        name="operand_mode", kind="enum", choices=("data", "scalar"), default="data"
    ),
    ParamSpec(name="scalar", kind="literal"),
    ParamSpec(name="reverse", kind="bool", default=False),
)

_SCIENCE_SPECS = {
    "data." + name: OperationSpec(
        operation_id="data." + name,
        schema_version=1,
        input_roles=("self",),
        optional_input_roles=("other",),
        accepted_input_kinds={"self": SCIENCE_KINDS, "other": SCIENCE_KINDS},
        result_kind="input",
        params=_ARITHMETIC_PARAMS,
        apply=partial(science_arithmetic, name),
        emit=partial(_science_emit, "science_arithmetic", name),
    )
    for name in SCIENCE_OPERATORS
}

_TS_KINDS = tuple(kind for kind in SCIENCE_KINDS if kind.startswith("TimeSeries"))
_FFT_PARAMS = (
    ParamSpec(name="fftlength", kind="quantity", canonical_unit="s"),
    ParamSpec(name="overlap", kind="quantity", canonical_unit="s"),
    ParamSpec(name="window", kind="str"),
)
_FILTER_PARAMS = (ParamSpec(name="filtfilt", kind="bool", default=True),)
_params: tuple[ParamSpec, ...]

_SCIENCE_SPECS["timeseries.q_transform"] = OperationSpec(
    operation_id="timeseries.q_transform",
    schema_version=1,
    input_roles=("self",),
    accepted_input_kinds={"self": ("TimeSeries",)},
    result_kind="Spectrogram",
    params=(
        ParamSpec(name="q", kind="float", required=True),
        ParamSpec(name="time_bins", kind="int", default=1024),
        ParamSpec(name="frequency_bins", kind="int", default=512),
    ),
    apply=partial(fixed_q_map, "q_transform"),
    emit=partial(_science_emit, "fixed_q_map", "q_transform"),
)

# CWT and HHT share the same explicit GPS window parameters.  This is
# intentional: the maps may have different frequency grids, but their time
# axis must be comparable without relying on a plotting-layer crop.
_TIME_FREQUENCY_WINDOW_PARAMS = (
    ParamSpec(name="start", kind="gps"),
    ParamSpec(name="end", kind="gps"),
    ParamSpec(name="max_duration", kind="float", default=64.0),
    ParamSpec(name="edge_samples", kind="int", default=0),
)

_SCIENCE_SPECS["timeseries.cwt"] = OperationSpec(
    operation_id="timeseries.cwt",
    schema_version=1,
    input_roles=("self",),
    accepted_input_kinds={"self": ("TimeSeries",)},
    result_kind="Spectrogram",
    params=(
        ParamSpec(name="frequencies", kind="json", required=True),
        ParamSpec(name="wavelet", kind="str", default="cmor1.5-1.0"),
        ParamSpec(name="detrend", kind="bool", default=False),
        ParamSpec(name="chunk_size", kind="int"),
        *_TIME_FREQUENCY_WINDOW_PARAMS,
    ),
    apply=partial(science_time_frequency, "cwt"),
    emit=partial(_science_emit, "science_time_frequency", "cwt"),
)

_SCIENCE_SPECS["timeseries.hht"] = OperationSpec(
    operation_id="timeseries.hht",
    schema_version=1,
    input_roles=("self",),
    accepted_input_kinds={"self": ("TimeSeries",)},
    result_kind="Spectrogram",
    params=(
        ParamSpec(name="emd_kwargs", kind="json", default={}),
        ParamSpec(name="hilbert_kwargs", kind="json", default={}),
        ParamSpec(name="n_bins", kind="int", default=100),
        ParamSpec(name="freq_bins", kind="json"),
        ParamSpec(name="fmin", kind="quantity", canonical_unit="Hz"),
        ParamSpec(name="fmax", kind="quantity", canonical_unit="Hz"),
        ParamSpec(name="finite_only", kind="bool", default=True),
        *_TIME_FREQUENCY_WINDOW_PARAMS,
    ),
    apply=partial(science_time_frequency, "hht"),
    emit=partial(_science_emit, "science_time_frequency", "hht"),
)

_SCIENCE_SPECS["timeseries.lock_in"] = OperationSpec(
    operation_id="timeseries.lock_in",
    schema_version=1,
    input_roles=("self",),
    result_kind="input",
    accepted_input_kinds={"self": _TS_KINDS},
    params=(
        ParamSpec(name="f0", kind="quantity", canonical_unit="Hz", required=True),
        ParamSpec(name="stride", kind="quantity", canonical_unit="s", required=True),
        ParamSpec(
            name="component",
            kind="enum",
            choices=("amplitude", "phase", "I", "Q"),
            default="amplitude",
        ),
    ),
    apply=partial(science_lock_in, "lock_in"),
    emit=partial(_science_emit, "science_lock_in", "lock_in"),
)

for _name, _params in (
    ("envelope", ()),
    (
        "instantaneous_phase",
        (
            ParamSpec(name="deg", kind="bool", default=False),
            ParamSpec(name="unwrap", kind="bool", default=False),
        ),
    ),
    (
        "instantaneous_frequency",
        (ParamSpec(name="smooth", kind="int"),),
    ),
):
    _SCIENCE_SPECS["timeseries." + _name] = OperationSpec(
        operation_id="timeseries." + _name,
        schema_version=1,
        input_roles=("self",),
        result_kind="input",
        accepted_input_kinds={"self": _TS_KINDS},
        params=(ParamSpec(name="pad", kind="int", default=0),) + _params,
        apply=partial(science_hilbert, _name),
        emit=partial(_science_emit, "science_hilbert", _name),
    )

for _name in SCIENCE_FILTER_NAMES:
    if _name == "zpk":
        _params = (
            ParamSpec(name="zeros", kind="json", required=True),
            ParamSpec(name="poles", kind="json", required=True),
            ParamSpec(name="gain", kind="float", required=True),
            ParamSpec(name="analog", kind="bool", default=False),
            ParamSpec(
                name="unit", kind="enum", choices=("rad/s", "Hz"), default="rad/s"
            ),
            ParamSpec(name="normalize_gain", kind="bool", default=False),
        )
    else:
        _frequencies = ("flow", "fhigh") if _name == "bandpass" else ("frequency",)
        _params = tuple(
            ParamSpec(name=key, kind="quantity", canonical_unit="Hz", required=True)
            for key in _frequencies
        )
    _SCIENCE_SPECS["timeseries." + _name] = OperationSpec(
        operation_id="timeseries." + _name,
        schema_version=1,
        input_roles=("self",),
        result_kind="input",
        accepted_input_kinds={"self": _TS_KINDS},
        params=_params + _FILTER_PARAMS,
        apply=partial(science_filter, _name),
        emit=partial(_science_emit, "science_filter", _name),
    )

for _name in ("psd", "csd", "coherence", "transfer_function"):
    _params = _FFT_PARAMS
    _roles = ("self",) if _name == "psd" else ("self", "other")
    if _name == "psd":
        _params += (
            ParamSpec(
                name="method",
                kind="enum",
                choices=("welch", "bartlett", "median", "median-mean"),
            ),
        )
    elif _name == "transfer_function":
        _params += (
            ParamSpec(name="mode", kind="enum", choices=("steady",), default="steady"),
            ParamSpec(
                name="average", kind="enum", choices=("mean", "median"), default="mean"
            ),
        )
    _SCIENCE_SPECS["timeseries." + _name] = OperationSpec(
        operation_id="timeseries." + _name,
        schema_version=1,
        input_roles=_roles,
        result_kind="frequency",
        accepted_input_kinds={role: _TS_KINDS for role in _roles},
        params=_params,
        apply=partial(science_spectral, _name),
        emit=partial(_science_emit, "science_spectral", _name),
    )

_SCIENCE_SPECS["timeseries.resample"] = OperationSpec(
    operation_id="timeseries.resample",
    schema_version=1,
    input_roles=("self",),
    result_kind="input",
    accepted_input_kinds={"self": _TS_KINDS},
    params=(
        ParamSpec(name="rate", kind="quantity", canonical_unit="Hz", required=True),
        ParamSpec(name="window", kind="str"),
        ParamSpec(name="ftype", kind="enum", choices=("fir", "iir"), default="fir"),
        ParamSpec(name="n", kind="int"),
    ),
    apply=partial(science_resample, "resample"),
    emit=partial(_science_emit, "science_resample", "resample"),
)
for _kind, _native in (("time", "TimeSeries"), ("band", "FrequencySeries")):
    _SCIENCE_SPECS["selection." + _kind] = OperationSpec(
        operation_id="selection." + _kind,
        schema_version=1,
        input_roles=("self",),
        optional_input_roles=("reference",) if _kind == "time" else (),
        accepted_input_kinds={"self": (_native,), "reference": (_native,)},
        result_kind="input",
        params=(
            ParamSpec(name=_kind, kind="json", required=True),
            ParamSpec(name="channels", kind="json", required=True)
            if _kind == "time"
            else ParamSpec(name="label", kind="str", required=True),
        ),
        apply=partial(selected_slice, _kind),
        emit=partial(_science_emit, "selected_slice", _kind),
    )


def _emit_peak(context: Mapping[str, Any]) -> str:
    variable = context["variable"]
    psd = context["inputs"]["self"]
    return (
        f"{variable}_fit = fit_peak({{'self': {psd}}}, {context['params']!r})\n"
        f"{variable} = {variable}_fit.value"
    )


_SCIENCE_SPECS["fit.resonance"] = OperationSpec(
    operation_id="fit.resonance",
    schema_version=1,
    input_roles=("self",),
    accepted_input_kinds={"self": ("FrequencySeries",)},
    result_kind="FrequencySeriesDict",
    params=(
        ParamSpec(name="low", kind="float", required=True),
        ParamSpec(name="high", kind="float", required=True),
        ParamSpec(
            name="background_model",
            kind="enum",
            choices=("constant", "zero"),
            default="constant",
        ),
        ParamSpec(name="settings", kind="json"),
    ),
    apply=fit_peak,
    emit=_emit_peak,
)


def _emit_block_psd(context: Mapping[str, Any]) -> str:
    variable = context["variable"]
    receiver = context["inputs"]["self"]
    return (
        f"{variable}_evidence = block_mean_psd({{'self': {receiver}}}, "
        f"{context['params']!r})\n{variable} = {variable}_evidence.value"
    )


def _emit_resonance_comparison(context: Mapping[str, Any]) -> str:
    variable = context["variable"]
    inputs = "{" + ", ".join(
        f"{role!r}: {value}" for role, value in context["inputs"].items()
    ) + "}"
    return (
        f"{variable}_evidence = fit_resonance_comparison({inputs}, "
        f"{context['params']!r})\n{variable} = {variable}_evidence.value"
    )


def _emit_resonance_condition(context: Mapping[str, Any]) -> str:
    variable = context["variable"]
    inputs = "{" + ", ".join(
        f"{role!r}: {value}" for role, value in context["inputs"].items()
    ) + "}"
    return (
        f"{variable}_evidence = fit_resonance_condition({inputs}, "
        f"{context['params']!r})\n{variable} = {variable}_evidence.value"
    )


_BLOCK_PSD_PARAMS = (
    ParamSpec(name="fftlength", kind="quantity", canonical_unit="s", default=8.0),
    # S2 intentionally rejects overlap, but retaining the parameter in the
    # operation makes the no-overlap condition explicit in the saved graph.
    ParamSpec(name="overlap", kind="quantity", canonical_unit="s", default=0.0),
    ParamSpec(name="window", kind="str", default="hann"),
)
_BLOCK_PSD_SPEC = OperationSpec(
    operation_id="timeseries.block_psd",
    schema_version=1,
    input_roles=("self",),
    accepted_input_kinds={"self": ("TimeSeries",)},
    result_kind="FrequencySeriesDict",
    params=_BLOCK_PSD_PARAMS,
    apply=block_mean_psd,
    emit=_emit_block_psd,
)
_SCIENCE_SPECS["timeseries.block_psd"] = _BLOCK_PSD_SPEC


_COMPARISON_PARAMS = (
    ParamSpec(name="low", kind="float"),
    ParamSpec(name="high", kind="float"),
    ParamSpec(name="settings", kind="json"),
)
_COMPARISON_SPEC = OperationSpec(
    operation_id="fit.resonance_compare",
    schema_version=1,
    input_roles=("self",),
    optional_input_roles=("sem",),
    accepted_input_kinds={
        "self": ("FrequencySeries", "FrequencySeriesDict"),
        "sem": ("FrequencySeries",),
    },
    result_kind="FrequencySeriesDict",
    params=_COMPARISON_PARAMS,
    apply=fit_resonance_comparison,
    emit=_emit_resonance_comparison,
)
_SCIENCE_SPECS["fit.resonance_compare"] = _COMPARISON_SPEC

_CONDITION_PARAMS = (
    ParamSpec(
        name="branch",
        kind="enum",
        choices=(
            "constant_unweighted",
            "constant_absolute_sem",
            "linear_unweighted",
            "linear_absolute_sem",
        ),
        required=True,
    ),
    ParamSpec(name="low", kind="float"),
    ParamSpec(name="high", kind="float"),
    ParamSpec(name="settings", kind="json"),
)
_SCIENCE_SPECS["fit.resonance_condition"] = OperationSpec(
    operation_id="fit.resonance_condition",
    schema_version=1,
    input_roles=("self",),
    optional_input_roles=("sem",),
    accepted_input_kinds={
        "self": ("FrequencySeries", "FrequencySeriesDict"),
        "sem": ("FrequencySeries",),
    },
    result_kind="FrequencySeriesDict",
    params=_CONDITION_PARAMS,
    apply=fit_resonance_condition,
    emit=_emit_resonance_condition,
)


# S2 scientific-diagnosis operations intentionally consume the original
# multichannel input.  Frozen named selections and neutral channel metadata
# live in the JSON parameters, so replay never has to infer a condition from a
# plot or from a channel label.
_DIAGNOSIS_PARAMS = (
    ParamSpec(name="target_channel", kind="str", required=True),
    ParamSpec(name="candidate_channel", kind="str", required=True),
    ParamSpec(name="selections", kind="json", required=True),
    ParamSpec(name="channel_metadata", kind="json", default={}),
    ParamSpec(name="fftlength", kind="quantity", canonical_unit="s", default=8.0),
    ParamSpec(name="overlap", kind="quantity", canonical_unit="s", default=0.0),
    ParamSpec(name="parallel", kind="int", default=1),
    ParamSpec(name="n_jobs", kind="int", default=1),
    ParamSpec(name="threshold_witness", kind="float", default=1.0),
    ParamSpec(name="threshold_target", kind="float", default=1.0),
    ParamSpec(name="bootstrap_seed", kind="int", default=12002),
    ParamSpec(name="bootstrap_iterations", kind="int", default=64),
    ParamSpec(name="bootstrap_block_s", kind="quantity", canonical_unit="s", default=32.0),
)


def _emit_diagnosis(context: Mapping[str, Any]) -> str:
    """Emit a typed evidence result and its native value for standalone code."""

    variable = context["variable"]
    inputs = "{" + ", ".join(
        f"{role!r}: {value}" for role, value in context["inputs"].items()
    ) + "}"
    operation = context["operation"].removeprefix("diagnosis.")
    return (
        f"{variable}_evidence = science_diagnosis({operation!r}, {inputs}, "
        f"{context['params']!r})\n{variable} = {variable}_evidence.value"
    )


_SCIENCE_SPECS["diagnosis.bruco"] = OperationSpec(
    operation_id="diagnosis.bruco",
    schema_version=1,
    input_roles=("self",),
    accepted_input_kinds={"self": ("TimeSeriesDict", "TimeSeriesList", "TimeSeriesMatrix")},
    result_kind="FrequencySeriesDict",
    params=_DIAGNOSIS_PARAMS,
    apply=partial(science_diagnosis, "bruco"),
    emit=_emit_diagnosis,
)

_SCIENCE_SPECS["diagnosis.coupling"] = OperationSpec(
    operation_id="diagnosis.coupling",
    schema_version=1,
    input_roles=("self",),
    optional_input_roles=("bruco",),
    accepted_input_kinds={
        "self": ("TimeSeriesDict", "TimeSeriesList", "TimeSeriesMatrix"),
        "bruco": ("FrequencySeriesDict",),
    },
    result_kind="FrequencySeriesDict",
    params=_DIAGNOSIS_PARAMS,
    apply=partial(science_diagnosis, "coupling"),
    emit=_emit_diagnosis,
)

SCIENTIFIC_REGISTRY: Mapping[str, OperationSpec] = MappingProxyType(_SCIENCE_SPECS)
