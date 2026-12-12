"""Workspace operations for fitting a saved main-channel PSD comparison."""

from __future__ import annotations

from collections.abc import Mapping

from ..domain.history import active_object_ids
from ..errors import OperationError
from ..ops.registry import REGISTRY
from ..ops.spec import normalize_params


def _psd_band(controller, psd):
    controller._require_available(psd)
    graph = controller.project.graph
    band = graph.producer_of(psd)
    spectrum = (
        graph.producer_of(band.inputs["self"])
        if (band and band.operation_id == "selection.band")
        else None
    )
    if spectrum is None or spectrum.operation_id != "timeseries.psd":
        raise OperationError("Select a main-channel PSD from the comparison results")
    return band


def peak_workspace(controller, psd):
    """Read the observed bins and active fitted curves derived from this PSD."""
    band = _psd_band(controller, psd)

    def preview(oid, key=None):
        selector = {"key": key} if key else None
        bundle = controller._signal_request(
            "preview_data", {"object_id": oid, "selector": selector}
        )
        return controller._detach_bundles([bundle])[0]

    active = active_object_ids(controller.project)
    executions = {
        e.op_id: e.details
        for e in controller.project.executions
        if e.status == "succeeded"
    }
    branches = []
    for op in controller.project.graph.operations:
        if (
            op.operation_id == "fit.resonance"
            and op.inputs == {"self": psd}
            and op.outputs[0] in active
        ):
            oid = op.outputs[0]
            branches.append(
                {
                    "id": oid,
                    "params": op.params,
                    "details": executions[op.op_id],
                    "decision": controller.project.fit_decisions.get(oid, {}),
                    "model": preview(oid, "model"),
                    "residual": preview(oid, "residual"),
                }
            )
    return {
        "psd": psd,
        "observed": preview(psd),
        "label": band.params["label"],
        "band": band.params["band"]["value"],
        "branches": branches,
    }


def run_peak_fit(controller, psd, params):
    """Append a fit to a saved band PSD without changing its input or siblings."""
    band = _psd_band(controller, psd)
    low, high = band.params["band"]["value"]
    if not low <= params["low"] <= params["high"] <= high:
        raise OperationError(
            f"Fit band must lie inside the saved PSD band {low}–{high} Hz"
        )
    return controller._gesture(
        f"Lorentzian · {band.params['label']}",
        lambda: controller._execute_signal("fit.resonance", {"self": psd}, params),
        lambda obj: (obj.object_id,),
    )


def run_block_mean_psd(controller, timeseries, params=None):
    """Create the common S2 block-mean PSD/SEM evidence object."""
    controller._require_available(timeseries)
    source = controller._object(timeseries)
    if source.kind != "TimeSeries":
        raise OperationError(
            "Choose one TimeSeries for block PSD", code="invalid_input_kind"
        )
    try:
        normalized = normalize_params(
            params or {}, spec=REGISTRY["timeseries.block_psd"]
        )
    except (ValueError, TypeError) as exc:
        raise OperationError(str(exc), code="invalid_params") from exc
    return controller._gesture(
        "S2 common block-mean PSD",
        lambda: controller._execute_signal(
            "timeseries.block_psd", {"self": timeseries}, normalized
        ),
        lambda obj: (obj.object_id,),
    )


def resonance_comparison_workspace(controller, psd, *, single=False):
    """Return detached S2 curves and inference details for application/UI use."""
    if isinstance(psd, Mapping):
        branch_ids = dict(psd.get("branches", {}))
        if not branch_ids:
            raise OperationError("Comparison has no branch results")
        branches = {}
        failures = dict(psd.get("failures", {}))
        from .diagnosis import _execution_details

        for branch, result_id in branch_ids.items():
            details = _execution_details(controller, result_id)
            if details.get("status") == "failed":
                failures[branch] = details["failure_reason"]
                continue
            workspace = resonance_comparison_workspace(
                controller, result_id, single=True
            )
            branches[branch] = workspace
        return {
            "branch_ids": branch_ids,
            "branches": branches,
            "failures": failures,
        }

    controller._require_available(psd)
    operation = controller.project.graph.producer_of(psd)
    if operation is None or operation.operation_id not in {
        "timeseries.block_psd",
        "fit.resonance_compare",
        "fit.resonance_condition",
    }:
        raise OperationError("Select a common block-mean PSD")
    if not single:
        # A comparison is one gesture. Never mix branches across repeated fits.
        active = active_object_ids(controller.project) & controller._resident
        candidates = {
            op.op_id: op
            for op in controller.project.graph.operations
            if op.operation_id == "fit.resonance_condition" and op.outputs[0] in active
        }
        for group in reversed(controller.project.history.groups):
            if (
                operation.operation_id == "fit.resonance_condition"
                and operation.op_id not in group.operation_ids
            ):
                continue
            ids = {
                op.params["branch"]: op.outputs[0]
                for oid in group.operation_ids
                if (op := candidates.get(oid))
                and (op.inputs["self"] == psd or operation.op_id in group.operation_ids)
            }
            if ids:
                data = resonance_comparison_workspace(controller, {"branches": ids})
                data["psd"] = next(iter(data["branches"].values()))["psd"]
                return data
    if operation.operation_id.startswith("fit."):
        source_psd = operation.inputs["self"]
        result_id = psd
    else:
        source_psd = psd
        result_id = None

    def preview(object_id, key):
        bundle = controller._signal_request(
            "preview_data", {"object_id": object_id, "selector": {"key": key}}
        )
        return controller._detach_bundles([bundle])[0]

    details = {}
    if result_id is not None:
        producer = controller.project.graph.producer_of(result_id)
        for execution in reversed(controller.project.executions):
            if (
                producer is not None
                and execution.op_id == producer.op_id
                and execution.status == "succeeded"
            ):
                details = dict(execution.details)
                break
    return {
        "psd": source_psd,
        "result_id": result_id,
        "branch": (
            operation.params.get("branch")
            if result_id is not None and operation is not None
            else None
        ),
        "details": details,
        "observed": (
            preview(result_id, "observed") if result_id else preview(source_psd, "psd")
        ),
        "model": preview(result_id, "model") if result_id else None,
        "residual": preview(result_id, "residual") if result_id else None,
        "decision": controller.project.fit_decisions.get(result_id, {})
        if result_id
        else {},
        "sem": preview(psd, "sem") if details.get("sem_available", True) else None,
    }


def run_resonance_comparison(controller, psd, params=None):
    """Fit all four S2 branches, giving each successful branch its own ID."""
    controller._require_available(psd)
    source = controller._object(psd)
    if source.kind not in {"FrequencySeriesDict", "FrequencySeries"}:
        raise OperationError("Choose a block-mean PSD", code="invalid_input_kind")
    try:
        normalized = normalize_params(
            params or {}, spec=REGISTRY["fit.resonance_compare"]
        )
    except (ValueError, TypeError) as exc:
        raise OperationError(str(exc), code="invalid_params") from exc
    branches = (
        "constant_unweighted",
        "constant_absolute_sem",
        "linear_unweighted",
        "linear_absolute_sem",
    )

    failed_ids = []

    def execute():
        successful = {}
        failures = {}
        for branch in branches:
            condition = {**normalized, "branch": branch}
            condition_params = normalize_params(
                condition, spec=REGISTRY["fit.resonance_condition"]
            )
            result = controller._execute_signal(
                "fit.resonance_condition", {"self": psd}, condition_params
            )
            from .diagnosis import _execution_details

            details = _execution_details(controller, result.object_id)
            if details.get("status") == "failed":
                failures[branch] = details["failure_reason"]
                failed_ids.append(result.object_id)
                continue
            successful[branch] = result.object_id
        if not successful:
            raise OperationError(
                "No Lorentzian comparison branch converged. "
                + " / ".join(dict.fromkeys(failures.values())),
                code="fit_failed",
            )
        return {"branches": successful, "failures": failures}

    result = controller._gesture(
        "S2 four-condition Lorentzian comparison",
        execute,
        lambda payload: (*failed_ids, *payload["branches"].values()),
    )
    return result


# Alias names keep the API discoverable for callers using the task language.
run_peak_fit_comparison = run_resonance_comparison
fit_comparison_workspace = resonance_comparison_workspace


def record_fit_decision(controller, oid, status, reason):
    """Associate the researcher's interpretation with one immutable fit result."""
    controller._require_available(oid)
    op = controller.project.graph.producer_of(oid)
    if op is None or op.operation_id not in {
        "fit.resonance",
        "fit.resonance_compare",
        "fit.resonance_condition",
    }:
        raise OperationError("Select a fitted peak")
    if op.operation_id == "fit.resonance_condition":
        from .diagnosis import _execution_details

        if _execution_details(controller, oid).get("status") == "failed":
            raise OperationError("Failed conditions have no estimate to adopt")
    if status not in ("adopted", "deferred") or not reason.strip():
        raise OperationError("Choose a decision and enter its reason")
    controller.project.fit_decisions = {
        **controller.project.fit_decisions,
        oid: {"status": status, "reason": reason.strip()},
    }
    controller._changed()
