"""Native worker integration through real modeless I/O and signal controls."""

from __future__ import annotations

import subprocess
import sys
import time

import pytest
from PySide6.QtTest import QTest

from gwexpy_studio.ui.bridge import BridgeState
from gwexpy_studio.ui.window import MainWindow


@pytest.mark.gui
@pytest.mark.parametrize(
    ("method", "fields", "unit", "expected"),
    [
        ("instantaneous_frequency", {"smooth": "5"}, "Hz", 16),
        ("lock_in", {"f0": "16", "stride": "250 ms"}, "", 1),
    ],
)
def test_sample_measurement_and_python_replay(
    qapp, tmp_path, method, fields, unit, expected
):
    """Read the sample, measure it through the menu and execute the exported script."""
    window = MainWindow()
    try:
        window.initialize_workspace()
        _idle(window, qapp)
        window.welcome_panel.try_sample_button.click()
        _idle(window, qapp)
        panel = window.open_data_panel
        panel.inspect_button.click()
        _idle(window, qapp)
        panel.confirm_button.click()
        _idle(window, qapp)
        action = window.signal_actions["timeseries." + method]
        assert action.isEnabled(), window.statusBar().currentMessage()
        action.trigger()
        operation = window.parameter_panel
        for name, value in fields.items():
            operation.fields[name].setText(value)
        operation.apply_button.click()
        _idle(window, qapp)
        obj = window.project.objects[-1]
        assert (
            window.project.graph.operations[-1].operation_id == "timeseries." + method
        )
        assert (obj.unit or "") == unit, operation.error_label.text()
        assert window.plot_canvas._preview.ref.object_id == obj.object_id
        target = tmp_path / "frequency.py"
        window.export_to_file(str(target))
        _idle(window, qapp)
        check = """
import runpy, sys
import numpy as np
result = runpy.run_path(sys.argv[1])[sys.argv[2]]
assert str(result.unit) == sys.argv[3]
np.testing.assert_allclose(result.value, float(sys.argv[4]), atol=0.001)
"""
        subprocess.run(
            [
                sys.executable,
                "-c",
                check,
                str(target),
                obj.object_id.replace("-", "_"),
                unit,
                str(expected),
            ],
            check=True,
            timeout=30,
        )
    finally:
        window._workspace_close_authorized = True
        window.close()
        qapp.processEvents()


def _idle(window, qapp):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        qapp.processEvents()
        if window.bridge.state is BridgeState.IDLE and not window._command_reserved:
            return
        if window.bridge.state is BridgeState.FAILED:
            pytest.fail(window.statusBar().currentMessage())
        QTest.qWait(10)
    pytest.fail(f"Native command did not finish: {window.statusBar().currentMessage()}")


@pytest.mark.gui
def test_peak_dialog_shows_resolution_warning(qapp):
    """A resolution-limited result makes the width and Q warning visible."""
    from types import SimpleNamespace

    import numpy as np

    from gwexpy_studio.ui.peak_dialog import PeakDialog

    frequency = np.arange(40.0, 61.0)
    values = 0.1 + 1 / (1 + 4 * ((frequency - 50) / 0.75) ** 2)
    observed = SimpleNamespace(x_coordinates=frequency, values=values, unit="m2 / Hz")
    settings = {
        "background": [0.1, 0.0, None],
        "height": [1.0, 0.0, None],
        "center": [50.0, 40.0, 60.0],
        "width": [0.75, 0.0, None],
    }
    branch = {
        "id": "obj-1",
        "params": {"low": 40.0, "high": 60.0, "background_model": "constant"},
        "details": {
            "center": 50.0,
            "width": 0.75,
            "q_res": 50 / 0.75,
            "background": 0.1,
            "height": 1.0,
            "settings": settings,
            "bins": len(frequency),
            "first_hz": 40,
            "last_hz": 60,
            "df_hz": 1.0,
            "resolution_limited": True,
        },
        "decision": {},
        "model": observed,
        "residual": observed,
    }
    dialog = PeakDialog(
        {
            "psd": "psd",
            "observed": observed,
            "band": [40, 60],
            "label": "Test PSD",
            "branches": [branch],
        }
    )
    try:
        dialog.show()
        qapp.processEvents()
        assert dialog.message.isVisible()
        assert "Width and resonance Q are resolution limited" in dialog.message.text()
    finally:
        dialog.dispose()
        qapp.processEvents()


@pytest.mark.gui
def test_named_resonance_comparison(qapp, tmp_path, monkeypatch):
    """Use the actual intake, selection form and result table on the S1 recording."""
    from pathlib import Path

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QPushButton, QTableWidget

    from gwexpy_studio.ui.peak_dialog import PeakDialog
    from gwexpy_studio.ui.selection_dialog import SelectionDialog

    directory = tmp_path / "reference"
    generator = Path(__file__).resolve().parents[1] / "examples/resonance_reference.py"
    subprocess.run(
        [sys.executable, str(generator), str(directory)], check=True, timeout=60
    )
    visits = []
    comparison_steps = []

    def interact(dialog):
        table = dialog.findChild(QTableWidget)
        if len(visits) == 2 and dialog.map_view is None:
            dialog.map_button.click()
            return dialog.result()
        visits.append(
            [
                [table.item(r, col).text() for col in range(table.columnCount())]
                for r in range(table.rowCount())
            ]
        )
        if len(visits) > 3:
            if not comparison_steps:
                comparison_steps.append("overlay")
                for row in (0, 5):
                    table.item(row, 0).setCheckState(Qt.CheckState.Checked)
                dialog.overlay_button.click()
                return dialog.result()
            if len(comparison_steps) == 1:
                assert len(dialog.psd_canvas.figure.axes[0].lines) == 2
                comparison_steps.append("decision")
                table.setCurrentCell(6, 0)
                dialog.candidate_reason.setPlainText("Witness coherence is elevated.")
                dialog.candidate_save.click()
                return dialog.result()
            assert table.item(6, 6).text() == "candidate"
            assert (
                dialog.candidate_reason.toPlainText()
                == "Witness coherence is elevated."
            )
            table.setCurrentCell(6, 0)
            assert not dialog.fit_button.isEnabled()
            table.setCurrentCell(5, 0)
            dialog.fit_button.click()
            return dialog.result()
        baseline = len(visits) == 1
        dialog.names["time"].setCurrentText("Baseline" if baseline else "Target")
        dialog.main.setCurrentIndex(dialog.main.findText("main"))
        if len(visits) == 3:
            from matplotlib.backend_bases import MouseEvent

            view = dialog.map_view
            dialog.show()
            qapp.processEvents()
            view.canvas.draw()

            def drag(axis, begin, finish):
                for name, point in (
                    ("button_press_event", begin),
                    ("motion_notify_event", finish),
                    ("button_release_event", finish),
                ):
                    x, y = axis.transData.transform(point)
                    event = MouseEvent(name, view.canvas, x, y, button=1)
                    view.canvas.callbacks.process(name, event)

            def bounds():
                return tuple(
                    float(dialog.fields[k].text())
                    for k in ("start", "stop", "low", "high")
                )

            current = bounds()
            view.toolbar.pan()
            drag(view.psd, (260, 130), (240, 125))
            view.toolbar.pan()
            assert bounds() == current
            view.wave.set_xlim(100, 500)
            view.psd.set_ylim(110, 140)
            assert view.energy.get_xlim() == view.psd.get_xlim() == (100, 500)
            assert view.energy.get_ylim() == (110, 140)
            assert bounds() == current
            drag(view.psd, (460, 130), (280, 115))
            assert bounds() == pytest.approx(
                (1400000280, 1400000460, 115, 130), abs=1e-5, rel=0
            )
            drag(view.wave, (270, 0), (480, 0))
            assert bounds() == pytest.approx(
                (1400000270, 1400000480, 115, 130), abs=1e-5, rel=0
            )
            drag(view.energy, (275, 114.01), (465, 125.99))
            assert bounds() == pytest.approx(
                (1400000275, 1400000465, 114.01, 125.99), abs=1e-5, rel=0
            )
            assert all(p.get_x() == pytest.approx(275) for p in view.overlays)
        else:
            for key, value in {
                "start": 1400000000 if baseline else 1400000256,
                "stop": 1400000256 if baseline else 1400000512,
                "low": 114,
                "high": 126,
            }.items():
                dialog.fields[key].setText(str(value))
        next(
            b for b in dialog.findChildren(QPushButton) if b.text() == "Compare spectra"
        ).click()
        return dialog.result()

    fit_visits = []

    def fit_interact(dialog):
        fit_visits.append(len(dialog.branches))
        if len(fit_visits) == 1:
            dialog.run_button.click()
        elif len(fit_visits) == 2:
            fit = dialog.branches[0]["details"]
            assert fit["center"] == pytest.approx(120, abs=0.10)
            assert fit["width"] == pytest.approx(1.2, abs=0.25)
            dialog.low.setText("116")
            dialog.high.setText("124")
            dialog.high.editingFinished.emit()
            dialog.fields["width"][0].setText("1.8")
            dialog.fields["width"][2].setText("4")
            dialog.background.setCurrentIndex(1)
            dialog.run_button.click()
        elif len(fit_visits) == 3:
            assert dialog.branches[1]["details"]["background"] == 0
            assert dialog.branches[1]["details"]["settings"]["width"] == [1.8, 0.0, 4.0]
            dialog.table.setCurrentCell(0, 0)
            assert dialog.low.text() == "114.0"
            dialog.reason.setPlainText("The wider band includes the measured floor.")
            dialog.save_button.click()
        else:
            assert dialog.table.item(0, 6).text() == "adopted"
            assert (
                dialog.reason.toPlainText()
                == "The wider band includes the measured floor."
            )
            return dialog.DialogCode.Rejected
        return dialog.result()

    monkeypatch.setattr(PeakDialog, "exec", fit_interact)
    monkeypatch.setattr(SelectionDialog, "exec", interact)
    window = MainWindow()
    try:
        window.initialize_workspace()
        _idle(window, qapp)
        window.show_open_data()
        _idle(window, qapp)
        panel = window.open_data_panel
        panel.datatype_combo.setCurrentText("TimeSeriesDict")
        _idle(window, qapp)
        panel.paths_edit.setPlainText(str(directory / "measurement.h5"))
        panel.format_combo.setEditText("hdf5")
        panel.inspect_button.click()
        _idle(window, qapp)
        panel.confirm_button.click()
        _idle(window, qapp)
        assert window.selection_action.isEnabled(), window.statusBar().currentMessage()
        window.selection_action.trigger()
        _idle(window, qapp)
        assert [len(rows) for rows in visits] == [0, 5, 10, 15, 15, 15], (
            window.statusBar().currentMessage()
        )
        rows = visits[-1]
        assert fit_visits == [0, 1, 2, 2], window.statusBar().currentMessage()
        assert comparison_steps == ["overlay", "decision"]
        psd = [row for row in rows if "PSD main" in row[0]]
        assert float(psd[1][3]) / float(psd[0][3]) == pytest.approx(29.08798, rel=1e-5)
        assert psd[2][2] == "114.125 / 125.875"
        assert "Peak v1" in psd[1][0] and "Peak v2" in psd[2][0]
        witness = next(
            row
            for row in rows
            if "Target" in row[0] and "Coherence witness / main" in row[0]
        )
        assert float(witness[3]) == pytest.approx(0.79472, abs=1e-5)
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QMessageBox

        from gwexpy_studio.ui.workspace_window import WorkspaceTools

        project_path = tmp_path / "investigation.gwxproj"
        window.save_project_to(str(project_path))
        _idle(window, qapp)
        decisions = dict(window.project.comparison_decisions)
        fits = dict(window.project.fit_decisions)
        selections = window.project.selections
        window._request_document_change("open_project", {"path": str(project_path)})
        _idle(window, qapp)

        def approve(review):
            def confirm():
                QApplication.activeModalWidget().button(
                    QMessageBox.StandardButton.Ok
                ).click()

            QTimer.singleShot(0, confirm)
            WorkspaceTools._review_restore_response(window, review)

        monkeypatch.setattr(window, "_review_restore_response", approve)
        window.review_restore()
        _idle(window, qapp)
        assert window.project.selections == selections
        assert window.project.comparison_decisions == decisions
        assert window.project.fit_decisions == fits
        script_path = tmp_path / "investigation.py"
        window.export_to_file(str(script_path))
        _idle(window, qapp)
        assert "gwexpy_studio" not in script_path.read_text(encoding="utf-8")
        subprocess.run([sys.executable, "-I", str(script_path)], check=True, timeout=90)
    finally:
        window._workspace_close_authorized = True
        window.close()
        qapp.processEvents()


@pytest.mark.contract(id="GUI-SIG-E2E-001")
@pytest.mark.gui
def test_native_open_filter_csd_bode_and_data_export(qapp, tmp_path):
    """Run real widget requests while scientific imports stay in child processes."""
    source = tmp_path / "source.h5"
    script = """
import sys
import numpy as np
import gwexpy
from gwexpy.timeseries import TimeSeries
gwexpy.register_all()
t = np.arange(2048) / 256
TimeSeries(np.sin(2*np.pi*10*t) + .1*np.sin(2*np.pi*60*t), dt=1/256,
           t0=0, unit='m', name='Input A').write(sys.argv[1], format='hdf5')
"""
    subprocess.run(
        [sys.executable, "-c", script, str(source)],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    window = MainWindow()
    try:
        window.initialize_workspace()
        _idle(window, qapp)
        assert window._io_capability_ready is True
        window.show_open_data()
        _idle(window, qapp)
        panel = window.open_data_panel
        assert panel is not None
        assert panel.format_combo.count() > 1, panel.error_label.text()
        panel.paths_edit.setPlainText(str(source))
        panel.format_combo.setEditText("hdf5")
        panel.inspect_button.click()
        _idle(window, qapp)
        assert panel.confirm_button.isEnabled(), panel.error_label.text()
        panel.confirm_button.click()
        _idle(window, qapp)
        assert len(window.project.objects) == 1, window.statusBar().currentMessage()
        assert window.plot_canvas._preview is not None
        original = window.project.objects[0].object_id

        window.show_parameter_panel("timeseries.lowpass")
        operation = window.parameter_panel
        operation.fields["frequency"].setText("0.02 kHz")
        assert operation.request()["params"]["frequency"] == {
            "value": 0.02,
            "unit": "kHz",
        }
        history = len(window.project.graph.operations)
        operation.preview_button.click()
        _idle(window, qapp)
        assert not operation.error_label.text(), operation.error_label.text()
        assert len(operation.response_canvas.figure.axes) == 2
        assert len(window.project.graph.operations) == history
        operation.apply_button.click()
        _idle(window, qapp)
        assert len(window.project.objects) == 2, window.statusBar().currentMessage()
        filtered = window.project.objects[-1].object_id
        window._show_applied_response()
        _idle(window, qapp)
        assert not operation.error_label.text(), operation.error_label.text()
        assert len(window.project.graph.operations) == history + 1
        recorded = window.project.graph.operations[-1].params["frequency"]
        assert recorded == 20.0  # Native recipe stores the converted cutoff in Hz.
        assert operation.request()["params"]["frequency"] == {
            "value": recorded,
            "unit": "Hz",
        }

        window.show_parameter_panel("timeseries.csd")
        operation.self_combo.setCurrentIndex(
            operation.self_combo.findData({"object_id": original})
        )
        operation.other_combo.setCurrentIndex(
            operation.other_combo.findData({"object_id": filtered})
        )
        operation.fields["fftlength"].setText("1")
        operation.apply_button.click()
        _idle(window, qapp)
        assert len(window.project.objects) == 3, window.statusBar().currentMessage()
        assert window.plot_canvas._spec.kind == "bode"
        assert len(window.plot_canvas.figure.axes) == 2
        window.plot_canvas.magnitude_combo.setCurrentText("linear")
        _idle(window, qapp)
        assert window.project.plots[-1].magnitude_scale == "linear"

        target = tmp_path / "csd.h5"
        window._show_export_data()
        _idle(window, qapp)
        output = window.export_data_panel
        output.paths_edit.setPlainText(str(target))
        output.format_combo.setEditText("hdf5")
        output.inspect_button.click()
        output.confirm_button.click()
        _idle(window, qapp)
        assert target.exists(), window.statusBar().currentMessage()
        assert window.project.activities[-1].status == "succeeded"
        assert (
            "Data write:"
            in window.history_list.item(window.history_list.count() - 1).text()
        )
        assert not window.include_writes_action.isChecked()
        python_file = tmp_path / "export.py"
        window.export_to_file(str(python_file))
        _idle(window, qapp)
        assert python_file.exists(), window.statusBar().currentMessage()
        assert str(target) not in python_file.read_text()
        replay = """
import runpy
import sys
import matplotlib
matplotlib.use('Agg')
import numpy as np
from gwexpy.timeseries import TimeSeries
from gwexpy.frequencyseries import FrequencySeries
namespace = runpy.run_path(sys.argv[1])
a = TimeSeries.read(sys.argv[2], format='hdf5')
oracle = a.csd(a.lowpass(20, filtfilt=True), fftlength=1)
written = FrequencySeries.read(sys.argv[3], format='hdf5')
replayed = namespace[sys.argv[4]]
for result in (written, replayed):
    np.testing.assert_allclose(result.value, oracle.value, rtol=1e-10, atol=1e-14)
    np.testing.assert_array_equal(result.frequencies.value, oracle.frequencies.value)
    assert result.unit == oracle.unit
figure = namespace['figures'][sys.argv[5]]
assert len(figure.axes) == 2
assert 'dB' not in figure.axes[0].get_ylabel()
"""
        checked = subprocess.run(
            [
                sys.executable,
                "-c",
                replay,
                str(python_file),
                str(source),
                str(target),
                window.project.objects[-1].object_id.replace("-", "_"),
                window.project.plots[-1].plot_id,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert checked.returncode == 0, checked.stderr
        window.include_writes_action.setChecked(True)
        window.export_to_file(str(python_file))
        _idle(window, qapp)
        assert str(target) in python_file.read_text()
    finally:
        window._workspace_close_authorized = True
        window.close()
        qapp.processEvents()
    assert "gwexpy" not in sys.modules
    assert "gwpy" not in sys.modules


@pytest.mark.gui
def test_s2_injection_decisions(qapp, tmp_path, monkeypatch):
    """Run S2 actions through the actual bridge and revisit recorded decisions."""
    from PySide6.QtCore import Qt

    from gwexpy_studio.ui.diagnosis_dialog import (
        DiagnosisDialog,
        ResonanceComparisonDialog,
    )

    path = tmp_path / "measurement.h5"
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, gwexpy; "
            "from examples.s2_diagnosis_reference import measurement; "
            "gwexpy.register_all(); "
            "measurement(12001).write(sys.argv[1], format='hdf5')",
            str(path),
        ],
        check=True,
        timeout=60,
    )
    steps = []

    def diagnose(d):
        steps.append(d.message.text())
        if len(steps) == 1:
            d.main.setCurrentIndex(
                next(
                    i
                    for i in range(d.main.count())
                    if d.main.itemData(i) == {"key": "main"}
                )
            )
            for i in range(d.channels.count()):
                if not d.channels.item(i).isHidden():
                    d.channels.item(i).setCheckState(Qt.CheckState.Checked)
            d.role_fields["control"].setText("independent control")
            d.window_name.setCurrentText("Sweep")
            d.fields["map_start"].setText("1400000304")
            d.fields["map_stop"].setText("1400000312")
            d.fields["map_low"].setText("30")
            d.fields["map_high"].setText("140")
            d.map_button.click()
        elif len(steps) == 2:
            if d.map_view is None:
                return d.DialogCode.Rejected
            d.run_button.click()
        elif len(steps) == 3:
            if not d.ranking:
                return d.DialogCode.Rejected
            d.table.sortItems(1, Qt.SortOrder.AscendingOrder)
            d.table.setCurrentCell(1, 0)
            steps.append(d.curve_label.text())
            d.decision_reason.setPlainText("Shared peak")
            d.save_decision.click()
        elif len(steps) == 5:
            steps.append(d.decision_reason.toPlainText())
            d.fit_button.click()
        else:
            return d.DialogCode.Rejected
        return d.result()

    def fit(d):
        steps.append(d.message.text())
        if len(steps) == 7:
            d.run_button.click()
        elif len(steps) == 8 and d.table.rowCount() == 4:
            d.condition.setCurrentIndex(3)
            d.reason.setPlainText("Slope sensitivity")
            d.save_decision.click()
        else:
            if len(steps) == 11:
                d.condition.setCurrentIndex(3)
            steps.append(d.reason.toPlainText())
            return d.DialogCode.Rejected
        return d.result()

    monkeypatch.setattr(DiagnosisDialog, "exec", diagnose)
    monkeypatch.setattr(ResonanceComparisonDialog, "exec", fit)
    window = MainWindow()
    try:
        window.initialize_workspace()
        _idle(window, qapp)
        window.show_open_data()
        _idle(window, qapp)
        panel = window.open_data_panel
        panel.datatype_combo.setCurrentText("TimeSeriesDict")
        _idle(window, qapp)
        panel.paths_edit.setPlainText(str(path))
        panel.format_combo.setEditText("hdf5")
        panel.inspect_button.click()
        _idle(window, qapp)
        panel.confirm_button.click()
        _idle(window, qapp)
        window.scientific_diagnosis_action.trigger()
        _idle(window, qapp)
        assert len(steps) == 10, (steps, window.statusBar().currentMessage())
        assert "witness" in steps[3]
        assert steps[5] == "Shared peak"
        assert steps[-1] == "Slope sensitivity"
        assert len(window.project.fit_decisions) == 1
        assert len(window.project.comparison_decisions) == 1
        saved = tmp_path / "s2.gwxproj"
        window.save_project_to(str(saved))
        _idle(window, qapp)
        assert saved.is_file(), window.statusBar().currentMessage()
        assert any(record["name"] == "Sweep" for record in window.project.selections)
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QMessageBox

        from gwexpy_studio.ui.workspace_window import WorkspaceTools

        def approve(review):
            def confirm():
                QApplication.activeModalWidget().button(
                    QMessageBox.StandardButton.Ok
                ).click()

            QTimer.singleShot(0, confirm)
            WorkspaceTools._review_restore_response(window, review)

        window._request_document_change("open_project", {"path": str(saved)})
        _idle(window, qapp)
        monkeypatch.setattr(window, "_review_restore_response", approve)
        window.review_restore()
        _idle(window, qapp)
        assert window.resonance_comparison_action.isEnabled(), (
            window._current_object_id,
            window.statusBar().currentMessage(),
        )
        window.resonance_comparison_action.trigger()
        _idle(window, qapp)
        assert len(steps) == 12 and steps[-1] == "Slope sensitivity", steps
    finally:
        window._workspace_close_authorized = True
        window.close()
        qapp.processEvents()
