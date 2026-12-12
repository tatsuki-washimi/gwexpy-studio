"""Edit named scientific selections and inspect band comparisons."""

from __future__ import annotations

import math

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..domain.history import active_object_ids


class SelectionDialog(QDialog):
    """One measurement's named conditions, channel roles and analysis results."""

    def __init__(self, project, source, members, parent=None):
        """Populate fields from native channel metadata and saved revisions."""
        super().__init__(parent)
        self.setWindowTitle("Compare spectral selections")
        self.resize(820, 650)
        self.records = [r for r in project.selections if r["source"] == source]
        self.source = source
        self.members = members
        self.request = None
        self.command = "compare_selections"
        self.map_view = None
        self.psd_canvas = None
        self.columns = QHBoxLayout(self)
        layout = QVBoxLayout()
        self.columns.addLayout(layout, 1)
        form = QFormLayout()
        layout.addLayout(form)
        self.names = {}
        for kind, label, default in (
            ("time", "Time interval", "Target"),
            ("band", "Frequency band", "Peak"),
            ("channels", "Channel set", "Sensors"),
        ):
            combo = QComboBox()
            combo.setEditable(True)
            names = list(
                dict.fromkeys(r["name"] for r in self.records if r["kind"] == kind)
            )
            combo.addItems(names or [default])
            if names:
                combo.setCurrentText(
                    next(r["name"] for r in reversed(self.records) if r["kind"] == kind)
                )
            form.addRow(label, combo)
            self.names[kind] = combo
        axes = members[0].axes if members else {}
        start = axes.get("t0", {}).get("value")
        step = axes.get("dt", {}).get("value")
        stop = (
            start + members[0].shape[0] * step if start is not None and step else None
        )
        self.fields = {}
        for key, label, number in (
            ("start", "Start GPS (s), inclusive", start),
            ("stop", "End GPS (s), exclusive", stop),
            ("low", "Lower frequency (Hz), inclusive", 0),
            ("high", "Upper frequency (Hz), inclusive", 0.5 / step if step else None),
            ("fft", "FFT length (s)", 8),
            ("overlap", "Overlap (s)", 4),
        ):
            field = QLineEdit("" if number is None else str(number))
            form.addRow(label, field)
            self.fields[key] = field
            if key in ("start", "stop", "low", "high"):
                field.textChanged.connect(self._redraw_bounds)
        self.main = QComboBox()
        self.sensors = QListWidget()
        for member in members:
            self.main.addItem(member.label, dict(member.selector))
            item = QListWidgetItem(member.label, self.sensors)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
        form.addRow("Main channel (output)", self.main)
        form.addRow("Comparison channels (inputs)", self.sensors)
        self.sensors.setMaximumHeight(85)
        map_controls = QHBoxLayout()
        self.map_stride = QLineEdit("4")
        self.tile_q = QLineEdit("16")
        self.map_button = QPushButton("Show time–frequency maps")
        self.map_button.clicked.connect(self._request_maps)
        for widget in (
            QLabel("Stride (s)"),
            self.map_stride,
            QLabel("Tile Q"),
            self.tile_q,
            self.map_button,
        ):
            map_controls.addWidget(widget)
        form.addRow(map_controls)
        self.main.currentIndexChanged.connect(self._sync_sensors)
        self._sync_sensors()
        for kind, combo in self.names.items():
            combo.currentTextChanged.connect(lambda _, k=kind: self._load(k))
            self._load(kind)

        active = active_object_ids(project)
        objects = {o.object_id: o for o in project.objects}
        details = {
            r.op_id: r.details for r in project.executions if r.status == "succeeded"
        }
        results = [
            op
            for op in project.graph.operations
            if op.operation_id == "selection.band"
            and op.params["band"]["source"] == source
            and op.outputs[0] in active
        ]
        table = QTableWidget(len(results), 7)
        self.table = table
        table.setHorizontalHeaderLabels(
            [
                "Result",
                "Bins [start, stop)",
                "First / last (Hz)",
                "Band mean¹",
                "Unit",
                "FFT / overlap (s)",
                "Candidate decision",
            ]
        )
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.psd_rows = {}
        self.comparison_rows = {}
        for row, op in enumerate(results):
            info = details.get(op.op_id, {})
            spectrum = project.graph.producer_of(op.inputs["self"])
            if spectrum and spectrum.operation_id == "timeseries.psd":
                self.psd_rows[row] = op.outputs[0]
            if spectrum and spectrum.operation_id in (
                "timeseries.coherence",
                "timeseries.transfer_function",
            ):
                self.comparison_rows[row] = op.outputs[0]
            fft = spectrum.params if spectrum else {}
            for col, value in enumerate(
                (
                    op.params["label"],
                    info.get("indices"),
                    f"{info.get('first')} / {info.get('last')}",
                    info.get("band_mean", "—"),
                    objects[op.outputs[0]].unit or "1",
                    f"{fft.get('fftlength')} / {fft.get('overlap')}",
                    project.comparison_decisions.get(op.outputs[0], {}).get(
                        "status", ""
                    ),
                )
            ):
                table.setItem(row, col, QTableWidgetItem(str(value)))
            if row in self.psd_rows:
                item = table.item(row, 0)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Unchecked)
        table.resizeColumnsToContents()
        layout.addWidget(table)
        self.fit_button = QPushButton("Fit peak in selected PSD…")
        self.fit_button.setEnabled(False)
        table.currentCellChanged.connect(lambda row, *_: self._select_result(row))
        self.fit_button.clicked.connect(lambda: self._open_fit(table.currentRow()))
        if self.psd_rows:
            table.setCurrentCell(next(reversed(self.psd_rows)), 0)
        layout.addWidget(self.fit_button)
        self.overlay_button = QPushButton("Overlay checked PSDs")
        self.overlay_button.clicked.connect(self._request_psds)
        layout.addWidget(self.overlay_button)
        decision = QHBoxLayout()
        self.candidate_status = QComboBox()
        self.candidate_status.addItems(["candidate", "deferred"])
        self.candidate_reason = QPlainTextEdit()
        self.candidate_reason.setMaximumHeight(55)
        self.candidate_reason.setPlaceholderText("Reason for the sensor assessment")
        self.candidate_save = QPushButton("Save candidate decision")
        self.candidate_save.clicked.connect(self._save_candidate)
        for widget in (
            self.candidate_status,
            self.candidate_reason,
            self.candidate_save,
        ):
            decision.addWidget(widget)
        layout.addLayout(decision)
        self.decisions = dict(project.comparison_decisions)
        self._select_result(table.currentRow())
        layout.addWidget(
            QLabel("¹ Mean across bins. Transfer uses magnitude (output / input).")
        )
        self.message = QLabel("Welch mean · Hann window")
        layout.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        for label, run in (("Save selections", False), ("Compare spectra", True)):
            button = buttons.addButton(label, QDialogButtonBox.ButtonRole.ActionRole)
            button.clicked.connect(lambda _, compare=run: self._submit(compare))
        layout.addWidget(buttons)

    def _open_fit(self, row):
        self.command = "peak_workspace"
        self.request = {"psd": self.psd_rows[row]}
        self.accept()

    def _select_result(self, row):
        self.fit_button.setEnabled(row in self.psd_rows)
        if not hasattr(self, "candidate_save"):
            return
        oid = self.comparison_rows.get(row)
        for widget in (
            self.candidate_status,
            self.candidate_reason,
            self.candidate_save,
        ):
            widget.setEnabled(oid is not None)
        saved = self.decisions.get(oid, {})
        self.candidate_status.setCurrentText(saved.get("status", "candidate"))
        self.candidate_reason.setPlainText(saved.get("reason", ""))

    def _save_candidate(self):
        reason = self.candidate_reason.toPlainText().strip()
        if not reason:
            self.message.setText("Enter a reason for this sensor assessment")
            return
        self.command = "record_comparison_decision"
        self.request = {
            "object_id": self.comparison_rows[self.table.currentRow()],
            "status": self.candidate_status.currentText(),
            "reason": reason,
        }
        self.accept()

    def show_decisions(self, decisions):
        """Refresh saved decisions without losing the current comparison."""
        self.decisions = dict(decisions)
        for row, oid in self.comparison_rows.items():
            self.table.item(row, 6).setText(
                self.decisions.get(oid, {}).get("status", "")
            )
        self._select_result(self.table.currentRow())

    def _request_psds(self):
        ids = [
            oid
            for row, oid in self.psd_rows.items()
            if self.table.item(row, 0).checkState() == Qt.CheckState.Checked
        ]
        if len(ids) < 2:
            self.message.setText("Check at least two PSD results")
            return
        self.command = "comparison_psds"
        self.request = {"object_ids": ids}
        self.accept()

    def display_psds(self, psds):
        """Plot each selected PSD on its own original frequency coordinates."""
        from matplotlib.backend_bases import FigureCanvasBase
        from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
        from matplotlib.figure import Figure

        if self.psd_canvas is not None:
            self.columns.removeWidget(self.psd_canvas)
            FigureCanvasBase(self.psd_canvas.figure)
            self.psd_canvas.deleteLater()
        figure = Figure(figsize=(6, 4), layout="constrained")
        axis = figure.subplots()
        for item in psds:
            data = item["preview"]
            axis.plot(data.x_coordinates, data.values, label=item["label"])
        axis.set_xlabel("Frequency [Hz]")
        axis.set_ylabel(f"PSD [{psds[0]['preview'].unit or '1'}]")
        axis.legend()
        self.psd_canvas = FigureCanvasQTAgg(figure)
        self.columns.addWidget(self.psd_canvas, 2)
        self.psd_canvas.draw_idle()
        self.resize(1300, 750)

    def _sync_sensors(self):
        for index in range(self.sensors.count()):
            self.sensors.item(index).setHidden(index == self.main.currentIndex())
        if self.map_view is not None:
            self.map_view.setVisible(self.main.currentData() == self.map_view.selector)

    def _request_maps(self):
        try:
            stride, q = float(self.map_stride.text()), float(self.tile_q.text())
            if not all(math.isfinite(v) and v > 0 for v in (stride, q)):
                raise ValueError("Stride and tile Q must be positive and finite")
            if self.main.currentIndex() < 0:
                raise ValueError("Choose a main channel")
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        self.command = "time_frequency_maps"
        self.request = {
            "source": self.source,
            "selector": self.main.currentData(),
            "stride": stride,
            "q": q,
        }
        self.accept()

    def display_maps(self, maps):
        """Show the requested member alongside the current draft conditions."""
        from .time_frequency_view import TimeFrequencyView

        self.release_maps()
        self.map_view = TimeFrequencyView(maps, self.main.currentText(), self)
        self.columns.addWidget(self.map_view, 2)
        self.map_view.selected.connect(self._set_bounds)
        self.map_view.show_bounds(self.fields)
        self.resize(1300, 750)

    def release_maps(self):
        """Dispose of map callbacks before replacing or closing their editor."""
        if self.map_view is not None:
            self.columns.removeWidget(self.map_view)
            self.map_view.dispose()
            self.map_view = None

    def dispose(self):
        """Finish Qt child destruction before starting another bridge command."""
        self.release_maps()
        if self.psd_canvas is not None:
            from matplotlib.backend_bases import FigureCanvasBase

            FigureCanvasBase(self.psd_canvas.figure)
        self.deleteLater()
        QCoreApplication.sendPostedEvents(self, QEvent.Type.DeferredDelete)

    def _set_bounds(self, bounds):
        for key, value in bounds.items():
            self.fields[key].setText(str(float(value)))

    def _redraw_bounds(self):
        if self.map_view is not None:
            self.map_view.show_bounds(self.fields)

    def _load(self, kind):
        record = next(
            (
                r
                for r in reversed(self.records)
                if r["kind"] == kind and r["name"] == self.names[kind].currentText()
            ),
            None,
        )
        if record is None:
            return
        values = record["value"]
        if kind == "channels":
            for i, member in enumerate(self.members):
                if member.selector == values[0]:
                    self.main.setCurrentIndex(i)
                self.sensors.item(i).setCheckState(
                    Qt.CheckState.Checked
                    if member.selector in values[1:]
                    else Qt.CheckState.Unchecked
                )
        else:
            keys = ("start", "stop") if kind == "time" else ("low", "high")
            for key, value in zip(keys, values, strict=True):
                self.fields[key].setText(str(value))

    def _submit(self, run):
        try:
            main = self.main.currentIndex()
            selected = [
                dict(m.selector)
                for i, m in enumerate(self.members)
                if i != main
                and self.sensors.item(i).checkState() == Qt.CheckState.Checked
            ]
            if main < 0 or not selected:
                raise ValueError(
                    "Choose a main channel and at least one comparison channel"
                )
            values = {
                k: float(field.text())
                for k, field in self.fields.items()
                if run or k not in ("fft", "overlap")
            }
            if not all(map(math.isfinite, values.values())):
                raise ValueError("Enter finite boundaries and FFT settings")
            if values["start"] >= values["stop"] or values["low"] > values["high"]:
                raise ValueError("Check time and frequency boundaries")
            if (
                run
                and not 0
                <= values["overlap"]
                < values["fft"]
                <= values["stop"] - values["start"]
            ):
                raise ValueError("Require 0 ≤ overlap < FFT length ≤ interval duration")
            definitions = {
                "time": [values["start"], values["stop"]],
                "band": [values["low"], values["high"]],
                "channels": [dict(self.members[main].selector), *selected],
            }
            drafts = {
                k: {"name": combo.currentText().strip(), "value": definitions[k]}
                for k, combo in self.names.items()
            }
            if not all(d["name"] for d in drafts.values()):
                raise ValueError("Name each selection")
            self.request = {"source": self.source, "drafts": drafts}
            self.command = "compare_selections"
            if run:
                self.request["fft"] = {
                    "fftlength": values["fft"],
                    "overlap": values["overlap"],
                    "window": "hann",
                }
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        self.accept()
