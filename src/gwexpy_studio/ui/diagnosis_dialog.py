"""S2 scientific-diagnosis editor and linked evidence views."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from matplotlib.backend_bases import FigureCanvasBase
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .time_frequency_view import LinkedCwtHhtView


class _SortItem(QTableWidgetItem):
    """QTableWidgetItem that keeps numeric evidence numerically sortable."""

    def __lt__(self, other):
        left = self.data(Qt.ItemDataRole.UserRole)
        right = other.data(Qt.ItemDataRole.UserRole)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            return left < right
        return super().__lt__(other)


def _number(text: str, label: str) -> float:
    try:
        value = float(text)
    except ValueError as exc:
        raise ValueError(f"{label} must be finite") from exc
    if not math.isfinite(value):
        raise ValueError(f"{label} must be finite")
    return value


class DiagnosisDialog(QDialog):
    """Select named S2 conditions, inspect CWT/HHT, and rank witnesses."""

    def __init__(self, project, source: str, members, parent=None):
        """Build the editor from detached workspace data."""
        super().__init__(parent)
        self.setWindowTitle("S2 scientific diagnosis")
        self.resize(1380, 900)
        self.project = project
        self.source = source
        self.members = list(members)
        self.records = [r for r in project.selections if r.get("source") == source]
        self.command: str | None = None
        self.request: dict[str, Any] | None = None
        self.map_view: LinkedCwtHhtView | None = None
        self.maps: dict[str, Any] | None = None
        self.ranking: list[dict[str, Any]] = []
        self._decisions = dict(project.comparison_decisions)

        root = QVBoxLayout(self)
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        root.addWidget(splitter, 1)
        left = QWidget(self)
        left_layout = QVBoxLayout(left)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(left)
        scroll.setMinimumWidth(400)
        splitter.addWidget(scroll)
        form = QFormLayout()
        left_layout.addLayout(form)

        self.background_name = self._named_combo("background", "Background")
        self.injection_name = self._named_combo("injection", "Injection")
        self.peak_band_name = self._named_combo("band", "Peak band")
        form.addRow("Background name", self.background_name)
        form.addRow("Injection name", self.injection_name)
        form.addRow("Peak band name", self.peak_band_name)
        self.window_name = QComboBox()
        self.window_name.setEditable(True)
        self.window_name.addItems(["Injection window", "Custom map window"])
        self.window_name.addItems(
            list(
                dict.fromkeys(
                    r["name"]
                    for r in self.records
                    if r["kind"] == "time"
                    and r["name"] + " band"
                    in [b["name"] for b in self.records if b["kind"] == "band"]
                )
            )
        )
        form.addRow("Map selection name", self.window_name)

        self.fields: dict[str, QLineEdit] = {}
        defaults = self._defaults()
        for key, label in (
            ("background_start", "Background start GPS"),
            ("background_stop", "Background stop GPS"),
            ("injection_start", "Injection start GPS"),
            ("injection_stop", "Injection stop GPS"),
            ("band_low", "Peak-band lower [Hz]"),
            ("band_high", "Peak-band upper [Hz]"),
            ("map_start", "Map window start GPS"),
            ("map_stop", "Map window stop GPS"),
            ("map_low", "Map display lower [Hz]"),
            ("map_high", "Map display upper [Hz]"),
            ("fftlength", "FFT length [s]"),
            ("overlap", "Overlap [s]"),
        ):
            field = QLineEdit(str(defaults[key]))
            self.fields[key] = field
            form.addRow(label, field)
        for key in ("injection_start", "injection_stop"):
            self.fields[key].textChanged.connect(self._sync_map_window)

        self.window_name.currentTextChanged.connect(self._sync_map_window)
        self.main = QComboBox()
        self.channels = QListWidget()
        self.channels.setMaximumHeight(120)
        for member in self.members:
            self.main.addItem(member.label, dict(member.selector))
            item = QListWidgetItem(member.label, self.channels)
            item.setData(Qt.ItemDataRole.UserRole, dict(member.selector))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
        form.addRow("Target channel", self.main)
        form.addRow("Witness selectors", self.channels)
        self.main.currentIndexChanged.connect(self._sync_channels)
        for index, member in enumerate(self.members):
            if member.selector == {"key": "main"}:
                self.main.setCurrentIndex(index)
                break
        self._sync_channels()
        for index in range(self.channels.count()):
            item = self.channels.item(index)
            if not item.isHidden():
                item.setCheckState(Qt.CheckState.Checked)

        buttons = QHBoxLayout()
        self.map_button = QPushButton("Save selection and open CWT/HHT")
        self.map_button.clicked.connect(self._request_maps)
        self.run_button = QPushButton("Run BruCo + coupling")
        self.run_button.clicked.connect(self._request_diagnosis)
        buttons.addWidget(self.map_button)
        buttons.addWidget(self.run_button)
        left_layout.addLayout(buttons)

        metadata_box = QGroupBox("Neutral sensor metadata (role / position)")
        metadata_layout = QFormLayout(metadata_box)
        self.role_fields: dict[str, QLineEdit] = {}
        self.position_fields: dict[str, QLineEdit] = {}
        for member in self.members:
            key = str(member.selector.get("key", member.label))
            role = QLineEdit("unspecified")
            position = QLineEdit("unspecified")
            self.role_fields[key] = role
            self.position_fields[key] = position
            metadata_layout.addRow(f"{member.label} role", role)
            metadata_layout.addRow(f"{member.label} position", position)
        left_layout.addWidget(metadata_box)
        self.message = QLabel()
        self.message.setWordWrap(True)
        left_layout.addWidget(self.message)
        left_layout.addStretch()

        right = QWidget(self)
        right_layout = QVBoxLayout(right)
        splitter.addWidget(right)
        self._right_layout = right_layout
        self.runs = []
        self.run_selector = QComboBox()
        self.run_selector.currentIndexChanged.connect(self._show_run)
        right_layout.addWidget(self.run_selector)
        self.fit_button = QPushButton("Prepare block PSD from recorded injection")
        self.fit_button.clicked.connect(self._request_psd)
        self.fit_button.setEnabled(False)
        right_layout.addWidget(self.fit_button)
        self.results_label = QLabel("No ranking run yet")
        right_layout.addWidget(self.results_label)
        self.table = QTableWidget(0, 11)
        self.table.setObjectName("bruco-ranking-table")
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setHorizontalHeaderLabels(
            [
                "Candidate / result ID",
                "BruCo score",
                "95% uncertainty",
                "Time window",
                "Peak band",
                "Control score",
                "Direction",
                "Role",
                "Position",
                "CF status",
                "Decision",
            ]
        )
        self.table.currentCellChanged.connect(lambda row, *_: self._inspect_row(row))
        right_layout.addWidget(self.table, 1)

        self.curve_label = QLabel("Select a ranking row to inspect CF / upper limit")
        self.curve_label.setWordWrap(True)
        right_layout.addWidget(self.curve_label)
        self.curve_figure = Figure(figsize=(7, 2.6), layout="constrained")
        self.curve_axis = self.curve_figure.subplots()
        self.curve_canvas = FigureCanvasQTAgg(self.curve_figure)
        self.curve_canvas.setMinimumHeight(180)
        right_layout.addWidget(self.curve_canvas)
        decision = QHBoxLayout()
        self.decision_status = QComboBox()
        self.decision_status.addItems(["candidate", "deferred"])
        self.decision_reason = QPlainTextEdit()
        self.decision_reason.setPlaceholderText(
            "Reason for candidate / deferred decision"
        )
        self.decision_reason.setMaximumHeight(65)
        self.save_decision = QPushButton("Save decision")
        self.save_decision.setEnabled(False)
        self.save_decision.clicked.connect(self._save_decision)
        decision.addWidget(self.decision_status)
        decision.addWidget(self.decision_reason, 1)
        decision.addWidget(self.save_decision)
        right_layout.addLayout(decision)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        root.addWidget(close)
        self._sync_map_window()

        for kind, combo in (
            ("background", self.background_name),
            ("injection", self.injection_name),
            ("band", self.peak_band_name),
        ):
            combo.currentTextChanged.connect(lambda _, k=kind: self._load_record(k))
            self._load_record(kind)

    def _defaults(self):
        axes = self.members[0].axes if self.members else {}
        start = axes.get("t0", {}).get("value", 0.0)
        dt = axes.get("dt", {}).get("value", 1.0 / 512.0)
        duration = (self.members[0].shape[0] * dt) if self.members else 512.0
        end = start + duration
        midpoint = start + duration / 2
        return {
            "background_start": start,
            "background_stop": midpoint,
            "injection_start": midpoint,
            "injection_stop": end,
            "band_low": 114.0,
            "band_high": 126.0,
            "map_start": midpoint,
            "map_stop": min(midpoint + 64.0, end),
            "map_low": 1.0,
            "map_high": min(0.5 / dt, 256.0),
            "fftlength": 8.0,
            "overlap": 0.0,
        }

    def _named_combo(self, kind, label):
        combo = QComboBox()
        combo.setEditable(True)
        names = list(
            dict.fromkeys(
                r["name"]
                for r in self.records
                if r["kind"] == ("band" if kind == "band" else "time")
            )
        )
        combo.addItems(names or [label])
        combo.setCurrentText(label)
        return combo

    def _load_record(self, kind):
        combo = {
            "background": self.background_name,
            "injection": self.injection_name,
            "band": self.peak_band_name,
        }[kind]
        expected_kind = "band" if kind == "band" else "time"
        record = next(
            (
                r
                for r in reversed(self.records)
                if r["kind"] == expected_kind and r["name"] == combo.currentText()
            ),
            None,
        )
        if record is None:
            return
        values = record["value"]
        keys = (
            ("band_low", "band_high")
            if kind == "band"
            else (
                ("background_start", "background_stop")
                if kind == "background"
                else ("injection_start", "injection_stop")
            )
        )
        for key, value in zip(keys, values, strict=True):
            self.fields[key].setText(str(value))

    def _sync_map_window(self):
        if self.window_name.currentText() == "Injection window":
            try:
                start = _number(
                    self.fields["injection_start"].text(), "Injection start"
                )
                stop = _number(self.fields["injection_stop"].text(), "Injection stop")
            except ValueError:
                return
            offset = 32 if stop - start >= 96 else 0
            self.fields["map_start"].setText(str(start + offset))
            self.fields["map_stop"].setText(str(min(start + offset + 64.0, stop)))
        else:
            name = self.window_name.currentText()
            for kind, label, keys in (
                ("time", name, ("map_start", "map_stop")),
                ("band", name + " band", ("map_low", "map_high")),
            ):
                record = next(
                    (
                        r
                        for r in reversed(self.records)
                        if r["kind"] == kind and r["name"] == label
                    ),
                    None,
                )
                if record:
                    for key, value in zip(keys, record["value"], strict=True):
                        self.fields[key].setText(str(value))

    def _sync_channels(self):
        target = self.main.currentData()
        for index in range(self.channels.count()):
            item = self.channels.item(index)
            selected = item.data(Qt.ItemDataRole.UserRole) == target
            item.setHidden(selected)
            if selected:
                item.setCheckState(Qt.CheckState.Unchecked)

    def _selected_channels(self):
        target = self.main.currentData()
        witnesses = []
        for index in range(self.channels.count()):
            item = self.channels.item(index)
            if not item.isHidden() and item.checkState() == Qt.CheckState.Checked:
                witnesses.append(dict(item.data(Qt.ItemDataRole.UserRole)))
        if target is None or not witnesses:
            raise ValueError("Choose one target and at least one witness selector")
        return [dict(target), *witnesses]

    def _bounds(self):
        values = {
            key: _number(field.text(), key.replace("_", " "))
            for key, field in self.fields.items()
        }
        if values["background_start"] >= values["background_stop"]:
            raise ValueError("Background start must be before stop")
        if values["injection_start"] >= values["injection_stop"]:
            raise ValueError("Injection start must be before stop")
        if (
            values["band_low"] > values["band_high"]
            or values["map_low"] >= values["map_high"]
        ):
            raise ValueError("Frequency boundaries must increase")
        if (
            values["map_start"] >= values["map_stop"]
            or values["map_stop"] - values["map_start"] > 64.0
        ):
            raise ValueError("Map window must be positive and at most 64 seconds")
        if not 0 <= values["overlap"] < values["fftlength"]:
            raise ValueError("Require 0 <= overlap < FFT length")
        return values

    def _request_maps(self):
        try:
            values = self._bounds()
            low, high = values["map_low"], values["map_high"]
            frequencies = np.linspace(low, high, 64).tolist()
            freq_bins = np.linspace(low, high, 65).tolist()
            selector = dict(self.main.currentData())
            if not selector:
                raise ValueError("Choose a target channel")
        except (TypeError, ValueError) as exc:
            self.message.setText(str(exc))
            return
        self.command = "diagnosis_maps"
        self.request = {
            "source": self.source,
            "selector": selector,
            "name": self.window_name.currentText().strip(),
            "channels": [
                selector,
                *(dict(m.selector) for m in self.members if m.selector != selector),
            ],
            "cwt": {
                "frequencies": frequencies,
                "wavelet": "cmor1.5-1.0",
                "detrend": False,
                "start": values["map_start"],
                "end": values["map_stop"],
                "max_duration": 64.0,
            },
            "hht": {
                "n_bins": 64,
                "freq_bins": freq_bins,
                "fmin": low,
                "fmax": high,
                "start": values["map_start"],
                "end": values["map_stop"],
                "max_duration": 64.0,
            },
        }
        self.accept()

    def _request_diagnosis(self):
        try:
            values = self._bounds()
            channels = self._selected_channels()
            metadata = {}
            for selector in channels:
                if "key" not in selector:
                    raise ValueError("BruCo requires a TimeSeriesDict input")
                key = str(selector["key"])
                metadata[key] = {
                    "role": self.role_fields[key].text().strip() or "unspecified",
                    "position": self.position_fields[key].text().strip()
                    or "unspecified",
                }
            drafts = {
                "background": {
                    "name": self.background_name.currentText().strip(),
                    "value": [values["background_start"], values["background_stop"]],
                },
                "injection": {
                    "name": self.injection_name.currentText().strip(),
                    "value": [values["injection_start"], values["injection_stop"]],
                },
                "band": {
                    "name": self.peak_band_name.currentText().strip(),
                    "value": [values["band_low"], values["band_high"]],
                },
                "channels": {
                    "name": " ".join((self.main.currentText(), "witnesses")),
                    "value": channels,
                },
            }
            if not all(item["name"] for item in drafts.values()):
                raise ValueError("Name background, injection, peak band and selectors")
        except (TypeError, ValueError) as exc:
            self.message.setText(str(exc))
            return
        self.command = "run_coupling_diagnosis"
        self.request = {
            "source": self.source,
            "drafts": drafts,
            "channel_metadata": metadata,
            "fft": {
                "fftlength": values["fftlength"],
                "overlap": values["overlap"],
            },
            "bootstrap_iterations": 64,
            "bootstrap_seed": 12002,
        }
        self.accept()

    def display_maps(self, payload):
        """Show the two native grids with a shared selection."""
        if self.map_view is not None:
            self.map_view.dispose()
        self.maps = payload
        self.map_view = LinkedCwtHhtView(payload, self.main.currentText(), self)
        self.map_view.selected.connect(self._set_map_bounds)
        self.map_view.cursor_moved.connect(
            lambda gps, hz: self.message.setText(
                f"Cursor: GPS {gps:.6f} s · {hz:.6g} Hz"
            )
        )
        self._right_layout.insertWidget(0, self.map_view, 2)
        self.map_view.show_bounds(self._map_bounds())
        self.resize(1600, 950)

    def _map_bounds(self):
        return {
            key: _number(self.fields["map_" + key].text(), key)
            for key in ("start", "stop", "low", "high")
        }

    def _set_map_bounds(self, bounds):
        for source_key, target_key in (
            ("start", "map_start"),
            ("stop", "map_stop"),
            ("low", "map_low"),
            ("high", "map_high"),
        ):
            self.fields[target_key].setText(str(bounds[source_key]))
        if self.map_view is not None:
            self.map_view.show_bounds(self._map_bounds())

    def display_ranking(self, payload):
        """Append a run without overwriting earlier evidence."""
        self.runs.append(payload)
        self.run_selector.addItem(
            "Recorded run "
            + str(len(self.runs))
            + " · "
            + payload["selections"]["injection"]["name"]
        )
        self.run_selector.setCurrentIndex(len(self.runs) - 1)

    def _request_psd(self):
        selections = self.runs[self.run_selector.currentIndex()]["selections"]
        self.command = "run_diagnosis_block_psd"
        self.request = {
            "source": self.source,
            "selector": selections["channels"]["value"][0],
            "selections": selections,
            "params": {"fftlength": 8.0, "overlap": 0.0, "window": "hann"},
        }
        self.accept()

    def _show_run(self, index):
        if index < 0:
            return
        payload = self.runs[index]
        self.fit_button.setEnabled(True)
        self.ranking = list(payload["ranking"])
        self.results_label.setText(
            f"BruCo ranking · {len(self.ranking)} candidates · saved selections"
        )
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        self.table.setRowCount(len(self.ranking))
        for row, item in enumerate(self.ranking):
            ci = item.get("score_ci_95")
            metadata = item.get("candidate_metadata", {})
            control = item.get("control_score")
            direction = item.get("direction", f"{item.get('candidate')} → target")
            coupling = item.get("coupling")
            values = (
                f"#{item['rank']}{' tie' if item['tie'] else ''} "
                f"{item['candidate']} / {item['result_id']}",
                f"{item.get('bruco_score', float('nan')):.6g}",
                (item.get("ci_reason") or "unavailable")
                if ci is None
                else f"[{ci[0]:.6g}, {ci[1]:.6g}]",
                f"{item.get('time_window', '—')}",
                f"{item.get('band_hz', '—')}",
                "unspecified" if control is None else f"{control:.6g}",
                direction,
                str(metadata.get("role", "unspecified")),
                str(metadata.get("position", "unspecified")),
                "CF / upper limit" if coupling is not None else "unavailable",
                self._decisions.get(item.get("decision_id"), {}).get("status", ""),
            )
            for col, value in enumerate(values):
                cell = _SortItem(str(value))
                if col == 0:
                    cell.setData(Qt.ItemDataRole.UserRole, item.get("result_id"))
                if col == 1:
                    try:
                        cell.setData(
                            Qt.ItemDataRole.UserRole, float(item["bruco_score"])
                        )
                    except (KeyError, TypeError, ValueError):
                        pass
                self.table.setItem(row, col, cell)
        self.table.sortItems(1, Qt.SortOrder.DescendingOrder)
        self.table.setSortingEnabled(True)
        self.table.resizeColumnsToContents()
        if self.ranking:
            self.table.setCurrentCell(0, 0)
        self._inspect_row(self.table.currentRow())

    def _item_result_id(self, row):
        if row < 0 or row >= self.table.rowCount():
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(value, str):
            return value
        text = item.text()
        return text.rsplit(" / ", 1)[-1]

    def _inspect_row(self, row):
        result_id = self._item_result_id(row)
        item = next(
            (entry for entry in self.ranking if entry.get("result_id") == result_id),
            None,
        )
        enabled = item is not None
        self.save_decision.setEnabled(enabled)
        self.decision_status.setEnabled(enabled)
        self.decision_reason.setEnabled(enabled)
        if not enabled:
            return
        coupling = item.get("coupling")
        upper = item.get("upper_limit")
        selected = item.get("ratio_median")
        unit = item.get("coupling_unit", "1")
        status = (
            "measured"
            if item.get("measurement_bins", 0)
            else "upper-limit"
            if item.get("upper_limit_bins", 0)
            else "unevaluable"
        )
        upper_selected = None
        try:
            band_low, band_high = item.get("band_hz", (None, None))
            if upper is not None and band_low is not None:
                mask = (upper.x_coordinates >= band_low) & (
                    upper.x_coordinates <= band_high
                )
                values = np.asarray(upper.values, dtype=float)[mask]
                if np.any(np.isfinite(values)):
                    upper_selected = float(np.nanmedian(values))
        except (AttributeError, TypeError, ValueError):
            upper_selected = None
        self.curve_label.setText(
            f"{item['direction']} · {item['valid_bins']} common bins · "
            f"selected CF median = {selected!r} [{unit}] · "
            f"selected upper limit = {upper_selected!r} [{unit}] · "
            f"status: {status} · {item.get('measurement_bins', 0)} measured / "
            f"{item.get('upper_limit_bins', 0)} upper-limit / "
            f"{item.get('unevaluable_bins', 0)} unevaluable bins"
        )
        self.curve_axis.clear()
        if coupling is not None:
            self.curve_axis.plot(
                coupling.x_coordinates,
                coupling.values,
                color="tab:blue",
                label="CF",
            )
        if upper is not None:
            self.curve_axis.plot(
                upper.x_coordinates,
                upper.values,
                color="tab:orange",
                linestyle="--",
                label="Upper limit",
            )
        try:
            band_low, band_high = item.get("band_hz")
            self.curve_axis.axvspan(band_low, band_high, color="tab:green", alpha=0.08)
        except (TypeError, ValueError):
            pass
        self.curve_axis.set_xlabel("Frequency [Hz]")
        self.curve_axis.set_ylabel(f"Coupling [{unit}]")
        self.curve_axis.set_title(f"{item.get('candidate')} · {result_id}", loc="left")
        self.curve_axis.legend(loc="best")
        self.curve_canvas.draw_idle()
        decision = self._decisions.get(result_id, {})
        self.decision_status.setCurrentText(decision.get("status", "candidate"))
        self.decision_reason.setPlainText(decision.get("reason", ""))

    def _save_decision(self):
        result_id = self._item_result_id(self.table.currentRow())
        reason = self.decision_reason.toPlainText().strip()
        if result_id is None:
            return
        if not reason:
            self.message.setText("Enter a reason for this decision")
            return
        self.command = "record_diagnosis_decision"
        self.request = {
            "result_id": result_id,
            "status": self.decision_status.currentText(),
            "reason": reason,
        }
        self.accept()

    def show_decisions(self, decisions):
        """Refresh candidate decisions using immutable result IDs."""
        self._decisions = dict(decisions)
        self.table.setSortingEnabled(False)
        for row in range(self.table.rowCount()):
            result_id = self._item_result_id(row)
            self.table.item(row, 10).setText(
                self._decisions.get(result_id, {}).get("status", "")
            )
        self.table.setSortingEnabled(True)
        self._inspect_row(self.table.currentRow())

    def dispose(self):
        """Disconnect the canvas before releasing the dialog."""
        if self.map_view is not None:
            self.map_view.dispose()
            self.map_view = None
        FigureCanvasBase(self.curve_canvas.figure)
        self.deleteLater()
        QCoreApplication.sendPostedEvents(self, QEvent.Type.DeferredDelete)


class ResonanceComparisonDialog(QDialog):
    """Compare two immutable S2 fit-condition IDs in a linked 2×2 view."""

    BRANCHES = (
        "constant_unweighted",
        "constant_absolute_sem",
        "linear_unweighted",
        "linear_absolute_sem",
    )

    def __init__(self, comparison, project=None, parent=None):
        """Build the editor from detached workspace data."""
        super().__init__(parent)
        self.setWindowTitle("S2 resonance condition comparison")
        self.resize(1240, 860)
        self.comparison = comparison
        self.project = project
        self._decisions = dict(getattr(project, "fit_decisions", {}) or {})
        self._branches = dict(comparison.get("branches", {}))
        self.psd = comparison.get("psd")
        self.observed = comparison.get("observed")
        self.command: str | None = None
        self.request: dict[str, Any] | None = None
        root = QVBoxLayout(self)
        root.addWidget(
            QLabel("Choose two conditions to compare on the same frequency bins.")
        )
        controls = QHBoxLayout()
        self.low = QLineEdit()
        self.high = QLineEdit()
        if self._branches:
            self.observed = next(iter(self._branches.values()))["observed"]
        if self.observed is not None:
            frequencies = np.asarray(self.observed.x_coordinates, dtype=float)
            low, high = comparison.get("band", (frequencies[0], frequencies[-1]))
            self.low.setText(str(float(low)))
            self.high.setText(str(float(high)))
        self.run_button = QPushButton("Run all four conditions")
        self.run_button.setVisible(self.psd is not None)
        self.run_button.clicked.connect(self._request_run)
        controls.addWidget(QLabel("Fit band [Hz]"))
        controls.addWidget(self.low)
        controls.addWidget(self.high)
        controls.addWidget(self.run_button)
        root.addLayout(controls)
        self.table = QTableWidget(0, 13)
        self.table.setHorizontalHeaderLabels(
            (
                "Condition ID",
                "Background",
                "Weight",
                "Center [Hz]",
                "Center SE",
                "FWHM [Hz]",
                "FWHM SE",
                "Q",
                "Q SE",
                "RMS",
                "Δ center / FWHM / Q vs constant unweighted",
                "Decision",
                "Diagnostics",
            )
        )
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._redraw)
        root.addWidget(self.table)
        figure = Figure(figsize=(9, 6), layout="constrained")
        self.axes = figure.subplots(2, 2, squeeze=False, sharex=True, sharey="row")
        self.canvas = FigureCanvasQTAgg(figure)
        root.addWidget(self.canvas, 1)
        self.message = QLabel()
        self.message.setWordWrap(True)
        root.addWidget(self.message)
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        root.addWidget(self.warning)
        row = QHBoxLayout()
        self.condition = QComboBox()
        self.status = QComboBox()
        self.status.addItems(["adopted", "deferred"])
        self.reason = QPlainTextEdit()
        self.reason.setMaximumHeight(56)
        self.reason.setPlaceholderText(
            "Reason for adopting or deferring this condition"
        )
        self.save_decision = QPushButton("Save fit decision")
        self.save_decision.clicked.connect(self._save_decision)
        self.condition.currentIndexChanged.connect(self._load_decision)
        for widget in (self.condition, self.status, self.reason, self.save_decision):
            row.addWidget(widget)
        root.addLayout(row)
        self.display_comparison(comparison)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        root.addWidget(close)

    def _request_run(self):
        try:
            low = _number(self.low.text(), "Fit lower frequency")
            high = _number(self.high.text(), "Fit upper frequency")
            if not low < high:
                raise ValueError("Fit band must increase")
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        self.command = "run_resonance_comparison"
        self.request = {"psd": self.psd, "params": {"low": low, "high": high}}
        self.accept()

    def display_comparison(self, comparison):
        """Show estimates and diagnostics for a single fit run."""
        self.comparison = comparison
        self.table.clearSelection()
        self._branches = dict(comparison.get("branches", {}))
        self.table.setRowCount(len(self._branches))
        self.condition.clear()
        failures = [f"{k}: {v}" for k, v in comparison.get("failures", {}).items()]
        baseline = self._branches.get("constant_unweighted", {}).get("details", {})
        for row, (name, branch) in enumerate(self._branches.items()):
            d = branch["details"]
            result_id = branch["result_id"]
            self.condition.addItem(name, result_id)
            params = d["parameters"]
            errors = dict(zip(d["parameter_order"], d["parameter_errors"], strict=True))
            warnings = []
            if params["width"] <= (d.get("df_hz") or 0):
                warnings.append("FWHM at or below one bin")
            if d.get("boundary_parameters"):
                warnings.append("Boundary solution: SE indicative only")
            if not d.get("covariance_reliable", True):
                warnings.append("Unreliable covariance")
            if warnings:
                failures.append(name + ": " + ", ".join(warnings))
            values = (
                result_id,
                d["background_model"],
                d["weighting"],
                params["center"],
                errors["center"],
                params["width"],
                errors["width"],
                d["q_res"],
                d.get("q_std_err"),
                d["residual_rms"],
                self._difference(d, baseline),
                self._decisions.get(result_id, {}).get("status", ""),
                ", ".join(warnings),
            )
            for col, value in enumerate(values):
                self.table.setItem(
                    row,
                    col,
                    QTableWidgetItem(
                        "—"
                        if value is None
                        else f"{value:.7g}"
                        if isinstance(value, float)
                        else str(value)
                    ),
                )
        self.warning.setText(" · ".join(failures))
        self.table.resizeColumnsToContents()
        self._load_decision()
        self._redraw()

    @staticmethod
    def _difference(right, left):
        if not left:
            return "—"

        def values(details):
            return np.array(
                [
                    details["parameters"]["center"],
                    details["parameters"]["width"],
                    details["q_res"],
                ]
            )

        return " / ".join(f"{v:+.6g}" for v in values(right) - values(left))

    def _load_decision(self):
        oid = self.condition.currentData()
        self.save_decision.setEnabled(bool(oid))
        decision = self._decisions.get(oid, {})
        self.status.setCurrentText(decision.get("status", "deferred"))
        self.reason.setPlainText(decision.get("reason", ""))

    def show_decision(self, decisions):
        """Refresh the active fit decision and table."""
        self._decisions = dict(decisions)
        for row in range(self.table.rowCount()):
            oid = self.table.item(row, 0).text()
            self.table.item(row, 11).setText(decisions.get(oid, {}).get("status", ""))
        self._load_decision()

    def _save_decision(self):
        reason = self.reason.toPlainText().strip()
        if not reason:
            self.message.setText("Enter a reason for this decision")
            return
        self.command = "record_fit_decision"
        self.request = {
            "fit_id": self.condition.currentData(),
            "status": self.status.currentText(),
            "reason": reason,
        }
        self.accept()

    def _redraw(self):
        chosen = [item.row() for item in self.table.selectedItems()]
        rows = []
        for row in chosen:
            if row not in rows:
                rows.append(row)
        if len(rows) > 2:
            rows = []
        for axis in self.axes.flat:
            axis.clear()
        for col, row in enumerate(rows):
            name = list(self._branches)[row]
            branch = self._branches[name]
            observed = branch.get("observed")
            model = branch.get("model")
            residual = branch.get("residual")
            if observed is None:
                continue
            top, bottom = self.axes[0][col], self.axes[1][col]
            top.plot(observed.x_coordinates, observed.values, ".", label="Observed")
            if model is not None:
                top.plot(model.x_coordinates, model.values, label="Model")
            if residual is not None:
                bottom.plot(
                    residual.x_coordinates, residual.values, label="Observed − model"
                )
            top.set_title(name)
            top.set_ylabel(f"PSD [{observed.unit or '1'}]")
            bottom.set_xlabel("Frequency [Hz]")
            bottom.set_ylabel("Residual")
            top.legend()
            bottom.axhline(0, color="0.5", linewidth=0.8)
        if len(rows) == 2:
            left, right = [
                list(self._branches.values())[row]["details"] for row in rows
            ]
            self.message.setText(
                "Right − left (center [Hz] / FWHM [Hz] / Q) = "
                + self._difference(right, left)
                + ". Conditional SE assumes independent bins. "
                + right.get("covariance_assumption", "")
            )
        else:
            self.message.setText("Select exactly two rows for the comparison.")
        self.canvas.draw_idle()

    def dispose(self):
        """Disconnect the canvas before releasing the dialog."""
        FigureCanvasBase(self.canvas.figure)
        self.deleteLater()
        QCoreApplication.sendPostedEvents(self, QEvent.Type.DeferredDelete)


ComparisonDialog = ResonanceComparisonDialog
