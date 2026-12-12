"""Headless interaction checks for the S2 diagnosis views."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from matplotlib.backend_bases import MouseEvent
from PySide6.QtCore import QItemSelectionModel

from gwexpy_studio.application.preview import PreviewData
from gwexpy_studio.domain.model import DataObjectRef
from gwexpy_studio.ui.diagnosis_dialog import DiagnosisDialog, ResonanceComparisonDialog
from gwexpy_studio.ui.time_frequency_view import LinkedCwtHhtView


def _map(name, values, *, unit="m"):
    data = np.asarray(values, dtype=float)
    ref = DataObjectRef(
        object_id=name,
        kind="Spectrogram",
        shape=data.shape,
        dtype=str(data.dtype),
        unit=unit,
        axes={},
    )
    return PreviewData(
        ref=ref,
        values=data,
        unit=unit,
        x_coordinates=np.linspace(1000.0, 1001.0, data.shape[0]),
        y_coordinates=np.linspace(110.0, 130.0, data.shape[1]),
    )


@pytest.mark.gui
def test_linked_cwt_hht_cursor_and_brush_are_physical(qapp):
    """Check cursor and brush on independent axes."""
    maps = {"cwt": _map("cwt", np.ones((8, 6))), "hht": _map("hht", np.ones((5, 4)))}
    view = LinkedCwtHhtView(maps)
    selected = []
    view.selected.connect(selected.append)
    try:
        view.show()
        view.canvas.draw()
        axis = view.axes["cwt"]
        x0, y0 = axis.transData.transform((0.25, 120.0))
        view.canvas.callbacks.process(
            "motion_notify_event",
            MouseEvent("motion_notify_event", view.canvas, x0, y0),
        )
        assert view._lines["hht"][0].get_visible()
        assert view._lines["hht"][1].get_visible()
        start = axis.transData.transform((0.1, 115.0))
        stop = axis.transData.transform((0.6, 125.0))
        for event_name, point in (
            ("button_press_event", start),
            ("motion_notify_event", stop),
            ("button_release_event", stop),
        ):
            view.canvas.callbacks.process(
                event_name,
                MouseEvent(event_name, view.canvas, *point, button=1),
            )
        assert selected
        assert selected[-1]["start"] < selected[-1]["stop"]
        assert selected[-1]["low"] == pytest.approx(115.0)
    finally:
        view.dispose()
        qapp.processEvents()


@pytest.mark.gui
def test_diagnosis_dialog_exposes_named_s2_inputs(qapp):
    """Verify named selections and synchronized times."""
    member = SimpleNamespace(
        label="main",
        selector={"key": "main"},
        axes={"t0": {"value": 1000.0}, "dt": {"value": 1 / 256}},
        shape=(256 * 8,),
    )
    other = SimpleNamespace(
        label="witness",
        selector={"key": "witness"},
        axes=member.axes,
        shape=member.shape,
    )
    dialog = DiagnosisDialog(
        SimpleNamespace(selections=[], comparison_decisions={}),
        "obj-source",
        [member, other],
    )
    try:
        assert dialog.background_name.currentText()
        assert dialog.injection_name.currentText()
        assert dialog.peak_band_name.currentText()
        assert dialog.window_name.currentText()
        dialog._request_maps()
        assert dialog.command == "diagnosis_maps"
        assert dialog.request["cwt"]["start"] == float(
            dialog.fields["map_start"].text()
        )
        assert dialog.request["hht"]["start"] == dialog.request["cwt"]["start"]
    finally:
        dialog.dispose()
        qapp.processEvents()


@pytest.mark.gui
def test_resonance_dialog_renders_two_condition_columns(qapp):
    """Compare the same bins and record the selected branch."""
    observed = _map("observed", np.ones((8, 1)), unit="m2 / Hz")
    model = _map("model", np.ones((8, 1)), unit="m2 / Hz")
    residual = _map("residual", np.zeros((8, 1)), unit="m2 / Hz")
    details = {
        "parameters": {"center": 120.0, "width": 1.2},
        "parameter_order": ["center", "width"],
        "parameter_errors": [0.1, 0.2],
        "background_model": "constant",
        "weighting": "unweighted",
        "q_res": 100.0,
        "residual_rms": 0.01,
    }
    comparison = {
        "branches": {
            name: {
                "result_id": name,
                "details": details,
                "observed": observed,
                "model": model,
                "residual": residual,
            }
            for name in ("constant_unweighted", "linear_unweighted")
        }
    }
    dialog = ResonanceComparisonDialog(comparison)
    try:
        dialog.table.selectRow(0)
        dialog.table.setCurrentCell(
            1,
            0,
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Rows,
        )
        assert len(dialog.axes[0][0].lines) >= 2
        assert "exactly two" not in dialog.message.text().lower()
        dialog.condition.setCurrentIndex(1)
        dialog.save_decision.click()
        assert dialog.request is None
        dialog.reason.setPlainText("Sensitivity")
        dialog.save_decision.click()
        assert dialog.request["fit_id"] == "linear_unweighted"
    finally:
        dialog.dispose()
        qapp.processEvents()
