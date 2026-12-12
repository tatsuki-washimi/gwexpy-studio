"""Linked waveform, PSD and normalized Q energy with native-coordinate brushing."""

from __future__ import annotations

import numpy as np
from matplotlib.backend_bases import FigureCanvasBase, MouseButton
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.colors import LogNorm
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from matplotlib.widgets import RectangleSelector, SpanSelector
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


def _edges(centres, step):
    """Construct display-cell boundaries from native bin coordinates."""
    if len(centres) == 1:
        return centres[0] + np.array([-0.5, 0.5]) * step
    mid = (centres[1:] + centres[:-1]) / 2
    return np.r_[2 * centres[0] - mid[0], mid, 2 * centres[-1] - mid[-1]]


class TimeFrequencyView(QWidget):
    """Only selection gestures write back to the named condition editor."""

    selected = Signal(dict)

    def __init__(self, maps, label, parent=None):
        """Build aligned axes and install selectors on the scientific panels."""
        super().__init__(parent)
        wave, psd, energy = (maps[k] for k in ("waveform", "spectrogram", "energy"))
        stride = maps["stride"]
        self.selector = maps["selector"]
        self.epoch = float(wave.x_coordinates[0])
        times = wave.x_coordinates - self.epoch
        dt = wave.ref.axes.get("dt", {}).get("value", times[-1] / (len(times) - 1))
        self.duration = times[-1] + dt
        self.nyquist = 0.5 / dt
        figure = Figure(figsize=(7, 6), layout="constrained")
        grid = figure.add_gridspec(
            3, 2, width_ratios=[1, 0.04], height_ratios=[0.7, 1, 1]
        )
        self.wave = figure.add_subplot(grid[0, 0])
        self.psd = figure.add_subplot(grid[1, 0], sharex=self.wave)
        self.energy = figure.add_subplot(grid[2, 0], sharex=self.wave, sharey=self.psd)
        self.canvas = FigureCanvasQTAgg(figure)
        self.toolbar = NavigationToolbar2QT(self.canvas, self)
        self.wave.plot(times, wave.values, linewidth=0.5)
        self.wave.set_title(label, loc="left")
        self.wave.set_ylabel(f"Signal [{wave.unit or '1'}]")
        self.psd.set_title(
            f"Spectrogram · Welch PSD · Hann · stride {stride:g} s\n"
            f"FFT {stride / 2:g} s · overlap {stride / 4:g} s",
            loc="left",
            fontsize=10,
        )
        # Welch times label the start of each display bin. Q is sampled at t.
        t = psd.x_coordinates - self.epoch
        image = self.psd.pcolormesh(
            np.r_[t, t[-1] + stride],
            _edges(psd.y_coordinates, 2 / stride),
            psd.values.T,
            norm=LogNorm() if np.any(psd.values > 0) else None,
        )
        figure.colorbar(image, cax=figure.add_subplot(grid[1, 1])).set_label(
            psd.unit or "1"
        )
        self.energy.set_title(
            f"Q transform · tile Q {maps['q']:g} · median normalized · whitening off",
            loc="left",
            fontsize=10,
        )
        image = self.energy.pcolormesh(
            _edges(energy.x_coordinates - self.epoch, dt),
            _edges(energy.y_coordinates, self.nyquist / 512),
            energy.values.T,
            cmap="magma",
        )
        figure.colorbar(image, cax=figure.add_subplot(grid[2, 1])).set_label(
            "Normalized energy [1]"
        )
        for axis in (self.psd, self.energy):
            axis.set_ylabel("Frequency [Hz]")
        self.wave.tick_params(labelbottom=False)
        self.psd.tick_params(labelbottom=False)
        self.energy.set_xlabel(f"Time since GPS {self.epoch} [s]")
        self.wave.set_xlim(0, self.duration)
        self.psd.set_ylim(0, self.nyquist)
        self.overlays = []
        for axis in (self.wave, self.psd, self.energy):
            axis.set_autoscale_on(False)
            patch = Rectangle(
                (0, 0),
                0,
                0,
                edgecolor="tab:cyan",
                linewidth=2,
                facecolor="none",
                transform=axis.get_xaxis_transform()
                if axis is self.wave
                else axis.transData,
            )
            axis.add_patch(patch)
            self.overlays.append(patch)
        self.brushes: list[SpanSelector | RectangleSelector] = [
            SpanSelector(self.wave, self._span, "horizontal", button=MouseButton.LEFT)
        ]
        self.brushes.extend(
            RectangleSelector(
                axis,
                self._rectangle,
                button=[MouseButton.LEFT],
                minspanx=2,
                minspany=2,
                spancoords="pixels",
            )
            for axis in (self.psd, self.energy)
        )
        layout = QVBoxLayout(self)
        layout.addWidget(self.toolbar)
        layout.addWidget(self.canvas, 1)
        layout.addWidget(
            QLabel(
                "Drag on a map to set time and band. Drag on the waveform to set time."
            )
        )

    def _bounds(self, left, right):
        left, right = np.clip(sorted((left, right)), 0, self.duration)
        return (
            {"start": self.epoch + left, "stop": self.epoch + right}
            if right > left
            else {}
        )

    def dispose(self):
        """Release selector callbacks and figure links on the GUI thread."""
        for brush in self.brushes:
            brush.disconnect_events()
        self.brushes.clear()
        self.canvas.figure.clear()
        FigureCanvasBase(self.canvas.figure)
        self.canvas.toolbar = None
        self.hide()
        self.deleteLater()

    def _span(self, left, right):
        if not self.toolbar.mode and (bounds := self._bounds(left, right)):
            self.selected.emit(bounds)

    def _rectangle(self, start, end):
        if self.toolbar.mode or None in (
            start.xdata,
            end.xdata,
            start.ydata,
            end.ydata,
        ):
            return
        bounds = self._bounds(start.xdata, end.xdata)
        low, high = np.clip(sorted((start.ydata, end.ydata)), 0, self.nyquist)
        if bounds and low < high:
            self.selected.emit({**bounds, "low": low, "high": high})

    def show_bounds(self, fields):
        """Redraw overlays while preserving toolbar view limits."""
        try:
            start, stop, low, high = (
                float(fields[k].text()) for k in ("start", "stop", "low", "high")
            )
            valid = (
                np.isfinite([start, stop, low, high]).all()
                and start < stop
                and low <= high
            )
        except ValueError:
            valid = False
        for i, patch in enumerate(self.overlays):
            patch.set_visible(bool(valid))
            if valid:
                patch.set_bounds(
                    start - self.epoch,
                    low if i else 0,
                    stop - start,
                    high - low if i else 1,
                )
        self.canvas.draw_idle()


class LinkedCwtHhtView(QWidget):
    """Native-axis CWT/HHT maps with one physical cursor and shared brush.

    CWT and HHT generally have different frequency grids.  The view therefore
    never shares a Matplotlib axis; events are converted to GPS seconds and Hz
    and then projected independently onto both native axes.  This keeps the
    crosshair and saved selection physically meaningful after reload.
    """

    selected = Signal(dict)
    cursor_moved = Signal(float, float)

    def __init__(self, maps, label="", parent=None):
        """Plot native grids on independent axes."""
        super().__init__(parent)
        self.maps = maps
        self._epoch = 0.0
        self._cursor = None
        self._bounds = None
        cwt, hht = maps["cwt"], maps["hht"]
        self._epoch = float(np.asarray(cwt.x_coordinates, dtype=float)[0])
        figure = Figure(figsize=(8, 7), layout="constrained")
        self.axes = {
            "cwt": figure.add_subplot(2, 1, 1),
            "hht": figure.add_subplot(2, 1, 2),
        }
        self.canvas = FigureCanvasQTAgg(figure)
        self.toolbar = NavigationToolbar2QT(self.canvas, self)
        self._artists = {}
        for name, data, title, cmap in (
            ("cwt", cwt, "CWT magnitude", "viridis"),
            ("hht", hht, "HHT ia²", "magma"),
        ):
            axis = self.axes[name]
            x = np.asarray(data.x_coordinates, dtype=float)
            y = np.asarray(data.y_coordinates, dtype=float)
            # Native maps have cell centres.  pcolormesh accepts a centre grid
            # when shading=nearest, preserving the exact physical coordinates.
            image = axis.pcolormesh(
                x - self._epoch,
                y,
                np.asarray(data.values).T,
                shading="nearest",
                cmap=cmap,
            )
            axis.set_title(
                f"{title} · {data.unit or '1'} · native grid {len(x)}×{len(y)}",
                loc="left",
                fontsize=10,
            )
            axis.set_ylabel("Frequency [Hz]")
            axis.set_xlim(float(x[0] - self._epoch), float(x[-1] - self._epoch))
            axis.set_ylim(float(y[0]), float(y[-1]))
            colorbar = figure.colorbar(image, ax=axis, pad=0.01)
            colorbar.set_label(data.unit or "1")
            self._artists[name] = {"axis": axis, "image": image}
        self.axes["hht"].set_xlabel(f"Time since GPS {self._epoch:.6f} [s]")
        self._lines = {}
        self._patches = {}
        for name, record in self._artists.items():
            axis = record["axis"]
            self._lines[name] = (
                axis.axvline(0, color="tab:cyan", linewidth=1.0, visible=False),
                axis.axhline(0, color="tab:cyan", linewidth=1.0, visible=False),
            )
            self._patches[name] = Rectangle(
                (0, 0),
                0,
                0,
                edgecolor="white",
                linewidth=1.8,
                facecolor="none",
                visible=False,
            )
            axis.add_patch(self._patches[name])
        self._selectors = [
            RectangleSelector(
                record["axis"],
                self._rectangle,
                button=[MouseButton.LEFT],
                minspanx=2,
                minspany=2,
                spancoords="pixels",
            )
            for record in self._artists.values()
        ]
        self.canvas.mpl_connect("motion_notify_event", self._motion)
        layout = QVBoxLayout(self)
        layout.addWidget(self.toolbar)
        layout.addWidget(self.canvas, 1)
        suffix = f" · {label}" if label else ""
        layout.addWidget(
            QLabel(
                "Drag either map, then save the selection to record its bounds."
                + suffix
            )
        )

    @property
    def epoch(self):
        """Return the common GPS time origin in seconds."""
        return self._epoch

    def _physical(self, event):
        if (
            event.inaxes not in self.axes.values()
            or event.xdata is None
            or event.ydata is None
        ):
            return None
        return float(event.xdata + self._epoch), float(event.ydata)

    def _motion(self, event):
        physical = self._physical(event)
        if physical is None:
            return
        gps, frequency = physical
        self._cursor = physical
        for name, record in self._artists.items():
            xline, yline = self._lines[name]
            xline.set_xdata([gps - self._epoch, gps - self._epoch])
            yline.set_ydata([frequency, frequency])
            xline.set_visible(True)
            yline.set_visible(True)
        self.cursor_moved.emit(gps, frequency)
        self.canvas.draw_idle()

    def _rectangle(self, start, end):
        if self.toolbar.mode or start.xdata is None or end.xdata is None:
            return
        left, right = sorted((float(start.xdata), float(end.xdata)))
        low, high = sorted((float(start.ydata), float(end.ydata)))
        if left == right or low == high:
            return
        bounds = {
            "start": self._epoch + left,
            "stop": self._epoch + right,
            "low": low,
            "high": high,
        }
        self.show_bounds(bounds)
        self.selected.emit(bounds)

    def show_bounds(self, bounds):
        """Show a saved selection on both maps without changing view limits."""
        try:
            start, stop, low, high = (
                float(bounds[key]) for key in ("start", "stop", "low", "high")
            )
            valid = bool(
                np.isfinite([start, stop, low, high]).all()
                and start < stop
                and low < high
            )
        except (KeyError, TypeError, ValueError):
            valid = False
        self._bounds = (
            {"start": start, "stop": stop, "low": low, "high": high} if valid else None
        )
        for patch in self._patches.values():
            patch.set_visible(valid)
            if valid:
                patch.set_bounds(start - self._epoch, low, stop - start, high - low)
        self.canvas.draw_idle()

    def dispose(self):
        """Disconnect both rectangle selectors."""
        for selector in self._selectors:
            selector.disconnect_events()
        self._selectors.clear()
        self.canvas.figure.clear()
        FigureCanvasBase(self.canvas.figure)
        self.canvas.toolbar = None
        self.hide()
        self.deleteLater()
