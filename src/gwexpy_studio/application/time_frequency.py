"""Compute and reopen linked discovery maps for a recording member."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..domain.history import active_object_ids
from ..ops.registry import REGISTRY
from ..ops.spec import normalize_params

if TYPE_CHECKING:
    from .workspace_controller import WorkspaceController


def time_frequency_maps(
    controller: WorkspaceController,
    source: str,
    selector: dict[str, Any],
    stride: float,
    q: float,
) -> dict[str, Any]:
    """Retain native map results in history and detach their coordinates for display."""
    controller._require_available(source)
    configs: dict[str, dict[str, Any]] = {
        "timeseries.spectrogram": {
            "stride": stride,
            "fftlength": stride / 2,
            "overlap": stride / 4,
            "window": "hann",
            "method": "welch",
        },
        "timeseries.q_transform": {"q": q},
    }
    params = {
        name: normalize_params(config, spec=REGISTRY[name])
        for name, config in configs.items()
    }
    active = active_object_ids(controller.project) & controller._resident

    def existing(name, parent, parameters):
        return next(
            (
                op.outputs[0]
                for op in controller.project.graph.operations
                if op.operation_id == name
                and op.inputs == {"self": parent}
                and op.params == parameters
                and op.outputs[0] in active
            ),
            None,
        )

    leaf = existing("data.extract", source, {"selector": selector})
    maps = {
        name: existing(name, leaf, parameters) for name, parameters in params.items()
    }

    def compute():
        nonlocal leaf
        leaf = controller._materialize_handle(
            {"object_id": source, "selector": selector}
        )
        created = []
        for name, parameters in params.items():
            if maps[name] is None:
                output = controller._execute_signal(name, {"self": leaf}, parameters)
                maps[name] = output.object_id
                created.append(output.object_id)
        return tuple(created)

    if not all(maps.values()):
        controller._gesture("Time–frequency maps", compute, lambda ids: ids)

    def preview(object_id):
        bundle = controller._signal_request("preview_data", {"object_id": object_id})
        return controller._detach_bundles([bundle])[0]

    return {
        "waveform": preview(leaf),
        "spectrogram": preview(maps["timeseries.spectrogram"]),
        "energy": preview(maps["timeseries.q_transform"]),
        "stride": stride,
        "q": q,
        "selector": selector,
    }
