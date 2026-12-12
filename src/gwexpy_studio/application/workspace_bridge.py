"""Closed workspace command interface and detached GUI result snapshots."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from typing import Any

from ..errors import OperationError
from .diagnosis import (
    diagnosis_time_frequency_maps,
    record_diagnosis_decision,
    run_coupling_diagnosis,
    run_diagnosis_block_psd,
    saved_diagnoses,
)
from .peak_analysis import (
    peak_workspace,
    record_fit_decision,
    resonance_comparison_workspace,
    run_block_mean_psd,
    run_peak_fit,
    run_resonance_comparison,
)
from .selection_analysis import (
    compare_selections,
    comparison_psds,
    record_comparison_decision,
    selection_members,
)
from .time_frequency import time_frequency_maps
from .workspace_controller import WorkspaceController
from .workspace_document import detached


def workspace_snapshot(controller: WorkspaceController) -> dict[str, Any]:
    """Detach the canonical project and its availability status for Qt."""
    return {
        "project": detached(controller.project),
        "workspace_status": controller.workspace_status(),
    }


def execute_workspace_command(
    controller: WorkspaceController,
    kind: str,
    payload: Mapping[str, Any],
    *,
    progress: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """Dispatch an explicitly supported document command."""
    result: dict[str, Any] = {}
    if kind == "selection_members":
        result["members"] = selection_members(controller, payload["source"])
        result["source"] = payload["source"]
        if payload.get("diagnosis"):
            result["runs"] = saved_diagnoses(controller, payload["source"])
    elif kind == "comparison_psds":
        result["psds"] = comparison_psds(controller, payload["object_ids"])
    elif kind == "record_comparison_decision":
        record_comparison_decision(
            controller, payload["object_id"], payload["status"], payload["reason"]
        )
    elif kind == "peak_workspace":
        result["peak"] = peak_workspace(controller, payload["psd"])
    elif kind == "run_peak_fit":
        output = run_peak_fit(controller, payload["psd"], payload["params"])
        result["peak"] = peak_workspace(controller, payload["psd"])
        result["fit_id"] = output.object_id
    elif kind == "record_fit_decision":
        record_fit_decision(
            controller, payload["fit_id"], payload["status"], payload["reason"]
        )
    elif kind == "run_block_mean_psd":
        output = run_block_mean_psd(
            controller, payload["timeseries"], payload.get("params")
        )
        result["psd"] = resonance_comparison_workspace(controller, output.object_id)
        result["psd_id"] = output.object_id
    elif kind == "resonance_comparison_workspace":
        result["comparison"] = resonance_comparison_workspace(
            controller, payload["psd"]
        )
    elif kind == "run_resonance_comparison":
        output = run_resonance_comparison(
            controller, payload["psd"], payload.get("params")
        )
        result["fit_ids"] = dict(output["branches"])
        result["fit_failures"] = dict(output["failures"])
        result["comparison"] = resonance_comparison_workspace(controller, output)
    elif kind == "time_frequency_maps":
        result["maps"] = time_frequency_maps(
            controller,
            payload["source"],
            payload["selector"],
            payload["stride"],
            payload["q"],
        )
    elif kind == "diagnosis_maps":
        result["diagnosis_maps"] = diagnosis_time_frequency_maps(
            controller,
            payload["source"],
            payload["selector"],
            cwt=payload["cwt"],
            hht=payload["hht"],
            name=payload.get("name"),
            channels=payload.get("channels"),
        )
    elif kind == "run_coupling_diagnosis":
        result["diagnosis"] = run_coupling_diagnosis(
            controller,
            payload["source"],
            payload["drafts"],
            channel_metadata=payload.get("channel_metadata"),
            fft=payload.get("fft"),
            bootstrap_iterations=payload.get("bootstrap_iterations", 64),
            bootstrap_seed=payload.get("bootstrap_seed", 12002),
        )
    elif kind == "run_diagnosis_block_psd":
        output = run_diagnosis_block_psd(
            controller,
            payload["source"],
            payload["selector"],
            payload.get("params"),
            selections=payload["selections"],
        )
        result["psd_id"] = output.object_id
        result["comparison"] = resonance_comparison_workspace(
            controller, output.object_id
        )
        result["comparison"]["band"] = payload["selections"]["band"]["value"]
    elif kind == "record_diagnosis_decision":
        record_diagnosis_decision(
            controller,
            payload["result_id"],
            payload["status"],
            payload["reason"],
        )
    elif kind == "compare_selections":
        result["outputs"] = compare_selections(
            controller, payload["source"], payload["drafts"], fft=payload.get("fft")
        )
    elif kind in {"new_project", "close_project"}:
        controller.new_workspace()
    elif kind == "open_project":
        controller.open_workspace(payload["path"])
    elif kind == "save_project":
        controller.save_workspace(payload.get("path"), ui_state=payload.get("ui_state"))
    elif kind == "set_ui_state":
        controller.set_ui_state(payload["ui_state"])
    elif kind == "undo_analysis":
        controller.undo_analysis()
    elif kind == "redo_analysis":
        controller.redo_analysis()
    elif kind == "review_restore":
        result["review"] = controller.review_restore(
            redo=payload.get("redo", False),
            progress=progress,
            cancel_event=cancel_event,
            deadline_monotonic=deadline_monotonic,
        )
    elif kind == "restore_project":
        controller.restore_workspace(
            payload["review"],
            confirmed=payload.get("confirmed") is True,
            progress=progress,
            cancel_event=cancel_event,
            deadline_monotonic=deadline_monotonic,
        )
    elif kind == "list_recoveries":
        result["recoveries"] = controller.list_recoveries()
    elif kind == "recover_project":
        controller.recover_workspace(payload["run_id"])
    elif kind == "discard_recovery":
        controller.discard_recovery(payload["run_id"])
    else:
        raise OperationError(
            f"Unknown workspace command: {kind}", code="invalid_command"
        )
    return {**result, **workspace_snapshot(controller)}
