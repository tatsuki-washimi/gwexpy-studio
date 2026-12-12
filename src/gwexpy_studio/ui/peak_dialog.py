"""Inspect and compare single-peak fits from a saved PSD selection."""

from __future__ import annotations

import math

from matplotlib.backend_bases import FigureCanvasBase
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..ops.native_peak import peak_defaults


class PeakDialog(QDialog):
    """Show the worker's fitted curves and keep interpretations keyed by result."""

    def __init__(self, peak, parent=None):
        """Start with the selected PSD's original frequency bins and saved branches."""
        super().__init__(parent)
        self.setWindowTitle("Resonance peak fit")
        self.resize(1060, 740)
        self.psd = peak["psd"]
        self.observed = peak["observed"]
        self.band = peak["band"]
        self.request = None
        self.command = "run_peak_fit"
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(peak["label"]))
        body = QHBoxLayout()
        layout.addLayout(body, 1)
        controls = QVBoxLayout()
        body.addLayout(controls)
        form = QFormLayout()
        controls.addLayout(form)
        limits = QHBoxLayout()
        self.low, self.high = (QLineEdit(str(v)) for v in self.band)
        for field in (self.low, self.high):
            limits.addWidget(field)
            field.editingFinished.connect(self._update_band)
        form.addRow("Fit band (Hz), inclusive", limits)
        self.background = QComboBox()
        self.background.addItem("Fitted constant", "constant")
        self.background.addItem("Fixed at zero", "zero")
        form.addRow("Background", self.background)
        controls.addWidget(
            QLabel("Single Lorentzian · unweighted least squares on linear PSD")
        )
        grid = QGridLayout()
        controls.addLayout(grid)
        for col, text in enumerate(("Parameter", "Initial", "Lower", "Upper")):
            grid.addWidget(QLabel(text), 0, col)
        unit = self.observed.unit or "1"
        self.fields = {}
        for row, (key, label) in enumerate(
            (
                ("background", f"Background [{unit}]"),
                ("height", f"Peak height [{unit}]"),
                ("center", "Center [Hz]"),
                ("width", "FWHM [Hz]"),
            ),
            1,
        ):
            grid.addWidget(QLabel(label), row, 0)
            self.fields[key] = [QLineEdit() for _ in range(3)]
            for col, field in enumerate(self.fields[key], 1):
                field.setMaximumWidth(100)
                grid.addWidget(field, row, col)
            self.fields[key][2].setPlaceholderText("Unbounded")
        self.zero_label = QLabel(f"Fixed to 0 {unit}")
        grid.addWidget(self.zero_label, 1, 1, 1, 3)
        self.background.currentIndexChanged.connect(self._background_changed)
        self.run_button = QPushButton("Fit as new result")
        self.run_button.clicked.connect(self._run)
        controls.addWidget(self.run_button)
        self.message = QLabel()
        self.message.setWordWrap(True)
        controls.addWidget(self.message)
        controls.addStretch()
        figure = Figure(figsize=(5, 4), layout="constrained")
        self.model_axis, self.residual_axis = figure.subplots(
            2, 1, sharex=True, gridspec_kw={"height_ratios": [2, 1]}
        )
        self.canvas = FigureCanvasQTAgg(figure)
        body.addWidget(self.canvas, 1)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            [
                "Fit",
                "Fit band [Hz]",
                "Background",
                "Center [Hz]",
                "FWHM [Hz]",
                "Resonance Q",
                "Decision",
                "Reason",
            ]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.currentCellChanged.connect(lambda row, *_: self._inspect(row))
        self.table.setMaximumHeight(155)
        layout.addWidget(self.table)
        self.status = QComboBox()
        self.status.addItems(["adopted", "deferred"])
        self.reason = QPlainTextEdit()
        self.reason.setMaximumHeight(55)
        self.reason.setPlaceholderText("Reason for adopting or deferring this fit")
        decision = QHBoxLayout()
        layout.addLayout(decision)
        decision.addWidget(self.status)
        decision.addWidget(self.reason, 1)
        self.save_button = QPushButton("Save decision")
        self.save_button.clicked.connect(self._save)
        decision.addWidget(self.save_button)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self._loaded_band = None
        self._update_band()
        self.display_branches(peak["branches"])

    def _update_band(self):
        try:
            low, high = float(self.low.text()), float(self.high.text())
            if not self.band[0] <= low <= high <= self.band[1]:
                raise ValueError(
                    f"Fit inside the saved band {self.band[0]}–{self.band[1]} Hz"
                )
            if self._loaded_band == (low, high):
                return
            defaults = peak_defaults(
                self.observed.x_coordinates, self.observed.values, low, high
            )
            self._set_parameters(defaults)
            self._loaded_band = (low, high)
            self.message.clear()
        except ValueError as exc:
            self.message.setText(str(exc))

    def _set_parameters(self, settings):
        for key, values in settings.items():
            values = list(values)
            # An empty center upper bound means the upper edge of the original
            # PSD selection, not an unbounded Minuit parameter.  Keep the
            # effective physical Hz value visible and in the persisted request
            # so replay does not depend on a later UI default.
            if key == "center" and len(values) >= 3 and values[2] is None:
                try:
                    values[2] = float(self.observed.x_coordinates[-1])
                except (TypeError, IndexError, ValueError):
                    pass
            for field, value in zip(self.fields[key], values, strict=True):
                text = "" if value is None else format(value, ".7g")
                field.setProperty("displayValue", text)
                field.setProperty("originalValue", value)
                field.setToolTip("Unbounded" if value is None else str(value))
                field.setText(text)
                field.setCursorPosition(0)
        self._background_changed()

    def _background_changed(self):
        free = self.background.currentData() == "constant"
        self.zero_label.setVisible(not free)
        for field in self.fields["background"]:
            field.setVisible(free)

    @staticmethod
    def _number(field, *, optional=False):
        if field.text() == field.property("displayValue"):
            return field.property("originalValue")
        if optional and not field.text().strip():
            return None
        return float(field.text())

    def _run(self):
        try:
            low, high = float(self.low.text()), float(self.high.text())
            self._update_band()
            if (low, high) != self._loaded_band:
                return
            settings = {}
            for key, (initial, lower, upper) in self.fields.items():
                if key == "background" and self.background.currentData() == "zero":
                    settings[key] = [0.0, 0.0, None]
                    continue
                values = [
                    self._number(initial),
                    self._number(lower),
                    self._number(upper, optional=True),
                ]
                if key == "center" and values[2] is None:
                    # The blank field is a convenience for the user, but the
                    # operation graph must receive a concrete Hz bound.
                    values[2] = float(self.observed.x_coordinates[-1])
                    upper.setText(format(values[2], ".7g"))
                if not all(math.isfinite(v) for v in values if v is not None):
                    raise ValueError(
                        "Enter finite parameters or leave an upper limit blank"
                    )
                settings[key] = values
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        self.command = "run_peak_fit"
        self.request = {
            "psd": self.psd,
            "params": {
                "low": low,
                "high": high,
                "background_model": self.background.currentData(),
                "settings": settings,
            },
        }
        self.accept()

    def display_branches(self, branches, selected=None):
        """Populate one comparison row per immutable fit and inspect the latest."""
        self.branches = branches
        self.table.blockSignals(True)
        self.table.setRowCount(len(branches))
        row = len(branches) - 1
        for i, branch in enumerate(branches):
            if branch["id"] == selected:
                row = i
            p, d, decision = branch["params"], branch["details"], branch["decision"]
            cells = (
                branch["id"],
                f"{p['low']:g}–{p['high']:g}",
                p["background_model"],
                f"{d['center']:.8g}",
                f"{d['width']:.8g}",
                f"{d['q_res']:.8g}",
                decision.get("status", "Unreviewed"),
                decision.get("reason", ""),
            )
            for col, value in enumerate(cells):
                self.table.setItem(i, col, QTableWidgetItem(value))
        if branches:
            self.table.setCurrentCell(row, 0)
        self.table.blockSignals(False)
        self.table.resizeColumnsToContents()
        self._inspect(row)

    def _inspect(self, row):
        branch = self.branches[row] if row >= 0 else None
        for widget in (self.save_button, self.status, self.reason):
            widget.setEnabled(branch is not None)
        top, bottom = self.model_axis, self.residual_axis
        top.clear()
        bottom.clear()
        unit = self.observed.unit or "1"
        top.plot(
            self.observed.x_coordinates,
            self.observed.values,
            ".",
            label="Observed PSD",
            color="tab:blue",
        )
        top.set_ylabel(f"PSD [{unit}]")
        bottom.set_ylabel(f"Observed − model [{unit}]")
        bottom.set_xlabel("Frequency [Hz]")
        bottom.axhline(0, color="0.55", linewidth=0.8)
        if branch:
            p, d = branch["params"], branch["details"]
            self.low.setText(str(p["low"]))
            self.high.setText(str(p["high"]))
            self._loaded_band = (p["low"], p["high"])
            self.background.setCurrentIndex(
                self.background.findData(p["background_model"])
            )
            self._set_parameters(d["settings"])
            for axis, key in ((top, "model"), (bottom, "residual")):
                curve = branch[key]
                axis.plot(
                    curve.x_coordinates,
                    curve.values,
                    label="Lorentzian",
                    color="tab:orange" if key == "model" else "tab:blue",
                )
            text = (
                f"Converged · {d['bins']} bins · "
                f"{d['first_hz']:g}–{d['last_hz']:g} Hz\n"
                f"Bin spacing {d['df_hz']:g} Hz\n"
                f"Background {d['background']:.7g} {unit}\n"
                f"Peak height {d['height']:.7g} {unit}"
            )
            if d["resolution_limited"]:
                text += (
                    "\nFWHM is at or below one bin. Width and resonance Q "
                    "are resolution limited."
                )
            self.message.setText(text)
            decision = branch["decision"]
            self.status.setCurrentText(decision.get("status", "adopted"))
            self.reason.setPlainText(decision.get("reason", ""))
        top.legend()
        self.canvas.draw_idle()

    def _save(self):
        reason = self.reason.toPlainText().strip()
        if not reason:
            self.message.setText("Enter a reason for this decision")
            return
        self.command = "record_fit_decision"
        self.request = {
            "fit_id": self.branches[self.table.currentRow()]["id"],
            "status": self.status.currentText(),
            "reason": reason,
        }
        self.accept()

    def show_decision(self, decisions):
        """Display the committed decision on its corresponding comparison row."""
        oid = self.branches[self.table.currentRow()]["id"]
        for branch in self.branches:
            branch["decision"] = decisions.get(branch["id"], {})
        self.display_branches(self.branches, oid)

    def dispose(self):
        """Release the Qt-owned canvas on the GUI thread before another command."""
        FigureCanvasBase(self.canvas.figure)
        self.deleteLater()
        QCoreApplication.sendPostedEvents(self, QEvent.Type.DeferredDelete)
