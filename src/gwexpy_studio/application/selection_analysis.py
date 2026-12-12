"""Workspace workflow for comparing named intervals on multichannel recordings."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ..domain.history import active_object_ids
from ..domain.model import MemberRef
from ..domain.selections import selection_revisions
from ..errors import OperationError
from ..ops.registry import REGISTRY
from ..ops.spec import normalize_params

if TYPE_CHECKING:
    from .workspace_controller import WorkspaceController


def selection_members(controller: WorkspaceController, source: str) -> list[MemberRef]:
    """Read native selectors and axes in pages, including saved lazy members."""
    members: list[MemberRef] = []
    while True:
        page = controller.list_members(source, offset=len(members), limit=100)
        members.extend(page)
        if len(page) < 100:
            return members


def record_comparison_decision(controller, oid, status, reason):
    """Attach a candidate assessment to a specific spectral comparison."""
    controller._require_available(oid)
    graph = controller.project.graph
    band = graph.producer_of(oid)
    spectrum = (
        graph.producer_of(band.inputs["self"])
        if band and band.operation_id == "selection.band"
        else None
    )
    producer = graph.producer_of(oid)
    is_diagnosis = producer is not None and producer.operation_id == "diagnosis.coupling"
    if not is_diagnosis and (
        spectrum is None
        or spectrum.operation_id
        not in ("timeseries.coherence", "timeseries.transfer_function")
    ):
        raise OperationError("Select a coherence, transfer, or coupling comparison")
    if (
        status not in ("candidate", "deferred")
        or not isinstance(reason, str)
        or not reason.strip()
    ):
        raise OperationError("Choose a decision and enter its reason")
    controller.project.comparison_decisions = {
        **controller.project.comparison_decisions,
        oid: {"status": status, "reason": reason.strip()},
    }
    controller._changed()


def comparison_psds(controller, object_ids):
    """Fetch the original selected PSD bins for an overlay."""
    from .peak_analysis import _psd_band

    if len(object_ids) < 2 or len(set(object_ids)) != len(object_ids):
        raise OperationError("Choose at least two different PSD results")
    result = []
    for oid in object_ids:
        band = _psd_band(controller, oid)
        bundle = controller._signal_request("preview_data", {"object_id": oid})
        preview = controller._detach_bundles([bundle])[0]
        result.append({"id": oid, "label": band.params["label"], "preview": preview})
    if len({item["preview"].unit for item in result}) != 1:
        raise OperationError("PSD results must have matching units for an overlay")
    return result


def compare_selections(
    controller: WorkspaceController,
    source: str,
    drafts: Mapping[str, Any],
    *,
    fft: Mapping[str, Any] | None = None,
):
    """Save named definitions and optionally run one atomic spectral comparison."""
    controller._require_available(source)
    records, chosen = selection_revisions(controller.project, source, drafts)
    members = selection_members(controller, source)
    selectors = chosen["channels"]["value"]
    labels = [
        next((m.label for m in members if m.selector == s), None) for s in selectors
    ]
    if None in labels:
        raise OperationError("Selected channel is missing from this measurement")
    if records != controller.project.selections:
        controller.project.selections = records
        controller._changed()
    if fft is None:
        return ()
    spectral = {
        name: normalize_params({**fft, **extras}, spec=REGISTRY["timeseries." + name])
        for name, extras in (
            ("psd", {"method": "welch"}),
            ("coherence", {}),
            ("transfer_function", {"mode": "steady", "average": "mean"}),
        )
    }
    active = active_object_ids(controller.project) & controller._resident
    time, channels, band = (chosen[k] for k in ("time", "channels", "band"))
    label = " · ".join(f"{r['name']} v{r['revision']}" for r in (time, channels, band))

    def reusable(name, inputs, params):
        for op in controller.project.graph.operations:
            if (
                op.operation_id == name
                and op.inputs == inputs
                and op.params == params
                and op.outputs[0] in active
            ):
                return op.outputs[0]
        return controller._execute_signal(name, inputs, params).object_id

    def execute():
        leaves = [
            controller._materialize_handle({"object_id": source, "selector": s})
            for s in selectors
        ]
        intervals = [
            reusable(
                "selection.time",
                {"self": leaf, **({"reference": leaves[0]} if i else {})},
                {"time": time, "channels": channels},
            )
            for i, leaf in enumerate(leaves)
        ]
        comparisons = [("psd", {"self": intervals[0]}, f"PSD {labels[0]}")]
        for sensor, member in zip(labels[1:], intervals[1:], strict=True):
            pair = {"self": member, "other": intervals[0]}
            comparisons.extend(
                [
                    ("coherence", pair, f"Coherence {sensor} / {labels[0]}"),
                    ("transfer_function", pair, f"Transfer {sensor} → {labels[0]}"),
                ]
            )
        outputs = []
        for method, pair, title in comparisons:
            spectrum = reusable("timeseries." + method, pair, spectral[method])
            output = controller._execute_signal(
                "selection.band",
                {"self": spectrum},
                {"band": band, "label": f"{label} · {title}"},
            )
            outputs.append(output.object_id)
        return tuple(outputs)

    return controller._gesture(label, execute, lambda result: result)
