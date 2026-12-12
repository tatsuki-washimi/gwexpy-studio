"""Application workflow for S2 candidate ranking and coupling evidence."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..domain.history import active_object_ids
from ..domain.model import PlotSpec
from ..domain.selections import selection_revisions
from ..errors import OperationError
from ..ops.registry import REGISTRY
from ..ops.spec import normalize_params
from .selection_analysis import selection_members


def _preview_member(controller, object_id: str, key: str | None = None):
    """Detach one native result member for the diagnosis editor.

    Keeping this helper here is intentional: the GUI receives immutable
    preview snapshots and never reaches into a worker-owned native object.
    """
    selector = {"key": key} if key is not None else None
    bundle = controller._signal_request(
        "preview_data", {"object_id": object_id, "selector": selector}
    )
    return controller._detach_bundles([bundle])[0]


def diagnosis_time_frequency_maps(
    controller,
    source: str,
    selector: Mapping[str, Any],
    *,
    cwt: Mapping[str, Any],
    hht: Mapping[str, Any],
    name=None,
    channels=None,
) -> dict[str, Any]:
    """Compute/reopen native CWT and HHT maps for one frozen channel.

    The operation parameters are the replay contract.  Before calculating we
    look for matching active graph nodes, so reopening a recovered project
    uses the stored IDs/settings and never silently recomputes a different
    map.  Both maps are created from the same extracted TimeSeries and the
    same explicit GPS window; their frequency grids are allowed to differ.
    """
    from ..ops.registry import REGISTRY

    controller._require_available(source)
    source_ref = controller._object(source)
    if source_ref.kind not in {"TimeSeriesDict", "TimeSeriesList", "TimeSeriesMatrix"}:
        raise OperationError(
            "CWT/HHT diagnosis requires a multichannel source",
            code="invalid_input_kind",
        )
    try:
        cwt_params = normalize_params(dict(cwt), spec=REGISTRY["timeseries.cwt"])
        hht_params = normalize_params(dict(hht), spec=REGISTRY["timeseries.hht"])
    except (ValueError, TypeError) as exc:
        raise OperationError(str(exc), code="invalid_params") from exc
    if cwt_params.get("start") != hht_params.get("start") or cwt_params.get(
        "end"
    ) != hht_params.get("end"):
        raise OperationError(
            "CWT and HHT must use the same GPS window", code="invalid_selection"
        )

    if name is not None:
        if not name.strip():
            raise OperationError("Name the map selection")
        records, _ = selection_revisions(
            controller.project,
            source,
            {
                "time": {"name": name, "value": [cwt["start"], cwt["end"]]},
                "band": {"name": name + " band", "value": [hht["fmin"], hht["fmax"]]},
                "channels": {"name": name + " channels", "value": channels},
            },
        )
    active = active_object_ids(controller.project) & controller._resident
    leaf = next(
        (
            op.outputs[0]
            for op in controller.project.graph.operations
            if op.operation_id == "data.extract"
            and op.inputs == {"self": source}
            and op.params == {"selector": dict(selector)}
            and op.outputs[0] in active
        ),
        None,
    )

    def existing(
        operation_id: str, parent: str, params: Mapping[str, Any]
    ) -> str | None:
        return next(
            (
                op.outputs[0]
                for op in controller.project.graph.operations
                if op.operation_id == operation_id
                and op.inputs == {"self": parent}
                and op.params == dict(params)
                and op.outputs[0] in active
            ),
            None,
        )

    cwt_id = existing("timeseries.cwt", leaf, cwt_params) if leaf else None
    hht_id = existing("timeseries.hht", leaf, hht_params) if leaf else None

    def execute():
        nonlocal leaf, cwt_id, hht_id
        leaf = controller._materialize_handle(
            {"object_id": source, "selector": dict(selector)}
        )
        if cwt_id is None:
            cwt_id = controller._execute_signal(
                "timeseries.cwt", {"self": leaf}, cwt_params
            ).object_id
        if hht_id is None:
            hht_id = controller._execute_signal(
                "timeseries.hht", {"self": leaf}, hht_params
            ).object_id
        return tuple(
            item for item in (cwt_id, hht_id) if item is not None and item not in active
        )

    if cwt_id is None or hht_id is None:
        controller._gesture("S2 CWT/HHT maps", execute, lambda ids: ids)

    assert leaf is not None and cwt_id is not None and hht_id is not None
    if name is not None and controller.project.selections != records:
        controller.project.selections = records
        controller._changed()
    return {
        "source": source,
        "selector": dict(selector),
        "leaf_id": leaf,
        "map_ids": {"cwt": cwt_id, "hht": hht_id},
        "settings": {"cwt": dict(cwt_params), "hht": dict(hht_params)},
        "waveform": _preview_member(controller, leaf),
        "cwt": _preview_member(controller, cwt_id),
        "hht": _preview_member(controller, hht_id),
    }


def run_diagnosis_block_psd(
    controller,
    source: str,
    selector: Mapping[str, Any],
    params: Mapping[str, Any] | None = None,
    *,
    selections,
):
    """Materialize the selected injection channel and create common PSD bins."""
    controller._require_available(source)
    if controller._object(source).kind not in {
        "TimeSeriesDict",
        "TimeSeriesList",
        "TimeSeriesMatrix",
    }:
        raise OperationError(
            "Choose a multichannel TimeSeries source", code="invalid_input_kind"
        )
    time = selections["injection"]
    channels = selections["channels"]
    if (
        any(
            r not in controller.project.selections or r["source"] != source
            for r in (time, channels)
        )
        or channels["value"][0] != selector
    ):
        raise OperationError("Select the recorded injection and target channel")
    normalized = normalize_params(params or {}, spec=REGISTRY["timeseries.block_psd"])

    def execute():
        leaf = controller._materialize_handle(
            {"object_id": source, "selector": dict(selector)}
        )
        interval = controller._execute_signal(
            "selection.time", {"self": leaf}, {"time": time, "channels": channels}
        )
        return controller._execute_signal(
            "timeseries.block_psd", {"self": interval.object_id}, normalized
        )

    return controller._gesture(
        "S2 injection block PSD", execute, lambda obj: (obj.object_id,)
    )


def _record_selections(controller, source: str, drafts: Mapping[str, Any]):
    """Persist two named time windows plus one band/channel definition."""
    required = {"background", "injection", "band", "channels"}
    if set(drafts) != required:
        raise OperationError(
            "Choose background, injection, band and channel selections",
            code="invalid_selection",
        )
    records, background = selection_revisions(
        controller.project,
        source,
        {
            "time": drafts["background"],
            "band": drafts["band"],
            "channels": drafts["channels"],
        },
    )
    # ``selection_revisions`` is intentionally pure from the caller's point
    # of view, but this second call must see the just-created band/channel
    # revisions in order to retain their immutable identity.
    previous = controller.project.selections
    controller.project.selections = records
    try:
        records, injection = selection_revisions(
            controller.project,
            source,
            {
                "time": drafts["injection"],
                "band": drafts["band"],
                "channels": drafts["channels"],
            },
        )
    finally:
        controller.project.selections = previous
    return records, {
        "background": background["time"],
        "injection": injection["time"],
        "band": injection["band"],
        "channels": injection["channels"],
    }


def _channel_key(selector: Mapping[str, Any]) -> str:
    if not isinstance(selector, Mapping) or set(selector) != {"key"}:
        raise OperationError(
            "S2 diagnosis requires dictionary channel selectors",
            code="invalid_selection",
        )
    key = selector["key"]
    if not isinstance(key, str) or not key.strip():
        raise OperationError(
            "Channel key must be a nonempty string", code="invalid_selection"
        )
    return key


def _execution_details(controller, object_id: str) -> Mapping[str, Any]:
    operation = controller.project.graph.producer_of(object_id)
    if operation is None:
        raise OperationError("Diagnosis result has no producer", code="invalid_result")
    for execution in reversed(controller.project.executions):
        if execution.op_id == operation.op_id and execution.status == "succeeded":
            return execution.details
    raise OperationError(
        "Diagnosis result has no successful execution", code="invalid_result"
    )


def _plot_for(result_id: str, candidate: str, *, title: str, member: str) -> PlotSpec:
    return PlotSpec(
        plot_id=f"plot-{result_id.removeprefix('obj-')}-{member}",
        kind="line",
        object_ids=(result_id,),
        xscale="linear",
        yscale="linear",
        xlim=None,
        ylim=None,
        title=f"{title}: {candidate}",
        xlabel="Frequency [Hz]",
        ylabel="Coupling [m/V]" if member == "coupling" else "BruCo coherence",
        legend=True,
        styles={"label": candidate, "member": member},
        selectors={result_id: {"key": member}},
    )


def run_coupling_diagnosis(
    controller,
    source: str,
    drafts: Mapping[str, Any],
    *,
    channel_metadata: Mapping[str, Mapping[str, str]] | None = None,
    fft: Mapping[str, Any] | None = None,
    bootstrap_iterations: int = 64,
    bootstrap_seed: int = 12002,
) -> dict[str, Any]:
    """Run BruCo and coupling for every selected candidate.

    The returned IDs are stable graph object IDs, suitable for GUI row
    selection and for ``record_comparison_decision``.  Every coupling output
    depends on its BruCo output, keeping both typed evidence branches active
    after save/reload and standalone export.
    """
    controller._require_available(source)
    source_ref = controller._object(source)
    if source_ref.kind != "TimeSeriesDict":
        raise OperationError(
            "S2 diagnosis requires a multichannel TimeSeries", code="invalid_input_kind"
        )
    records, selections = _record_selections(controller, source, drafts)
    members = selection_members(controller, source)
    selected_channels = selections["channels"]["value"]
    labels = [_channel_key(selector) for selector in selected_channels]
    if len(labels) < 2:
        raise OperationError(
            "Choose one target and at least one candidate", code="invalid_selection"
        )
    known = {
        str(member.selector.get("key")): member
        for member in members
        if "key" in member.selector
    }
    if any(label not in known for label in labels):
        raise OperationError(
            "Selected channel is missing from this measurement",
            code="invalid_selection",
        )
    metadata = {
        label: {
            "role": "unspecified",
            "position": "unspecified",
            **dict((channel_metadata or {}).get(label, {})),
        }
        for label in labels
    }
    for label, item in metadata.items():
        if (
            not isinstance(item["role"], str)
            or not item["role"].strip()
            or not isinstance(item["position"], str)
            or not item["position"].strip()
        ):
            raise OperationError(
                f"Channel {label!r} requires neutral role and position metadata",
                code="invalid_selection",
            )
    previous_selections = controller.project.selections
    base = {
        "target_channel": labels[0],
        "selections": selections,
        "channel_metadata": metadata,
        **dict(fft or {"fftlength": 8.0, "overlap": 0.0}),
        "bootstrap_iterations": bootstrap_iterations,
        "bootstrap_seed": bootstrap_seed,
    }
    # Normalize once at the application seam.  The worker receives exactly
    # the same canonical params that standalone export replays.
    try:
        for name in ("diagnosis.bruco", "diagnosis.coupling"):
            normalize_params(
                {**base, "candidate_channel": labels[1]}, spec=REGISTRY[name]
            )
    except (ValueError, TypeError) as exc:
        raise OperationError(str(exc), code="invalid_params") from exc

    active_before = active_object_ids(controller.project)

    def execute():
        # Selection catalog changes and scientific operations are one gesture;
        # the caller restores the prior catalog if any worker operation fails.
        controller.project.selections = records
        output = []
        for candidate in labels[1:]:
            params = {
                **base,
                "candidate_channel": candidate,
            }
            bruco_params = normalize_params(params, spec=REGISTRY["diagnosis.bruco"])
            bruco = controller._execute_signal(
                "diagnosis.bruco", {"self": source}, bruco_params
            )
            coupling_params = normalize_params(
                params, spec=REGISTRY["diagnosis.coupling"]
            )
            coupling = controller._execute_signal(
                "diagnosis.coupling",
                {"self": source, "bruco": bruco.object_id},
                coupling_params,
            )
            details = _execution_details(controller, coupling.object_id)
            if output and details["ranking_hz"] != output[0][3]["ranking_hz"]:
                raise OperationError("Candidates have different valid frequency bins")
            output.append((candidate, bruco.object_id, coupling.object_id, details))
        return tuple(output)

    try:
        result = controller._gesture(
            "S2 candidate coupling diagnosis",
            execute,
            lambda rows: tuple(item[2] for item in rows),
            selection=({"object_id": source},),
            details={"source": source, "candidate_count": len(labels) - 1},
        )
    except BaseException:
        # Failed operations remain in the audit graph and still reference
        # their frozen revisions. Never leave a dangling selection reference.
        if not any(
            op.operation_id.startswith("diagnosis.")
            and op.params.get("selections") == selections
            for op in controller.project.graph.operations
        ):
            controller.project.selections = previous_selections
        controller._changed()
        raise
    if active_before and not active_before <= active_object_ids(controller.project):
        # The gesture should only add evidence.  This defensive assertion
        # catches accidental history replacement before IDs escape to the UI.
        raise OperationError(
            "Diagnosis changed unrelated active objects", code="history_error"
        )
    return _ranking_workspace(controller, source, selections, result)


def saved_diagnoses(controller, source):
    """Group active evidence by the original gesture, even after edits."""
    active = active_object_ids(controller.project) & controller._resident
    operations = {
        op.op_id: op
        for op in controller.project.graph.operations
        if op.operation_id == "diagnosis.coupling"
        and op.inputs["self"] == source
        and op.outputs[0] in active
    }
    runs = []
    for group in controller.project.history.groups:
        rows = []
        for oid in group.operation_ids:
            if oid in operations:
                op = operations[oid]
                result_id = op.outputs[0]
                rows.append(
                    (
                        op.params["candidate_channel"],
                        op.inputs["bruco"],
                        result_id,
                        _execution_details(controller, result_id),
                    )
                )
        if rows:
            runs.append(
                _ranking_workspace(controller, source, op.params["selections"], rows)
            )
    return runs


def _ranking_workspace(controller, source, selections, result):
    labels = [_channel_key(item) for item in selections["channels"]["value"]]
    controls = [
        d["score"]
        for _, _, _, d in result
        if "control" in d["candidate_metadata"]["role"].lower()
    ]
    ranking = []
    plots = []
    for candidate, bruco_id, coupling_id, details in result:
        score = float(details["score"])
        ranking.append(
            {
                "candidate": candidate,
                "bruco_score": score,
                "score_ci_95": (
                    list(details["score_ci_95"])
                    if details.get("score_ci_95") is not None
                    else None
                ),
                "valid_bins": int(details["common_valid_bins"]),
                "coupling_unit": details["coupling_unit"],
                "ratio_median": details.get("ratio_median"),
                "measurement_bins": int(details.get("measurement_bins", 0)),
                "upper_limit_bins": int(details.get("upper_limit_bins", 0)),
                "unevaluable_bins": int(details.get("unevaluable_bins", 0)),
                "candidate_metadata": dict(details["candidate_metadata"]),
                "band_hz": list(details.get("band_hz", selections["band"]["value"])),
                "time_window": list(selections["injection"]["value"]),
                "control_score": controls[0] if len(controls) == 1 else None,
                "ci_reason": details.get("bootstrap", {}).get("reason"),
                "direction": f"{candidate} -> {labels[0]}",
                "bruco_id": bruco_id,
                "result_id": coupling_id,
                "decision_id": coupling_id,
                # Keep the selected CF and upper-limit curves attached to the
                # immutable result ID.  The editor uses these snapshots for a
                # row-detail view and does not infer a value from the ranking
                # scalar or from the current sort order.
                "coupling": _preview_member(controller, coupling_id, "coupling"),
                "upper_limit": _preview_member(controller, coupling_id, "upper_limit"),
            }
        )
        plots.extend(
            (
                _plot_for(coupling_id, candidate, title="Coupling", member="coupling"),
                _plot_for(coupling_id, candidate, title="BruCo", member="coherence"),
            )
        )
    ranking.sort(key=lambda row: (-row["bruco_score"], row["candidate"]))
    current = None
    rank = 0
    for index, row in enumerate(ranking, start=1):
        if current is None or row["bruco_score"] != current:
            rank = index
            current = row["bruco_score"]
        row["rank"] = rank
        row["tie"] = sum(item["bruco_score"] == current for item in ranking) > 1
    return {
        "ranking": ranking,
        "plots": tuple(plots),
        "decision_ids": tuple(row["decision_id"] for row in ranking),
        "selections": selections,
        "source": source,
    }


def record_diagnosis_decision(
    controller, result_id: str, status: str, reason: str
) -> None:
    """Persist one candidate decision using the shared v3 comparison map."""
    from .selection_analysis import record_comparison_decision

    record_comparison_decision(controller, result_id, status, reason)
