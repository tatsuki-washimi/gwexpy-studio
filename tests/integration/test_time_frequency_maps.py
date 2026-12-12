"""Reopen native maps and reproduce their full arrays outside Studio."""

import subprocess
import sys

import numpy as np
from gwexpy.timeseries import TimeSeriesDict

from examples.resonance_reference import write_reference
from gwexpy_studio.application.time_frequency import time_frequency_maps
from gwexpy_studio.application.workspace_controller import WorkspaceController


def test_linked_maps_restore_and_export(tmp_path):
    write_reference(tmp_path / "reference")
    path = tmp_path / "reference" / "measurement.h5"
    raw = TimeSeriesDict.read(path, format="hdf5")["main"]
    expected = {
        "spectrogram": raw.spectrogram(
            4, fftlength=2, overlap=1, window="hann", method="welch"
        ),
        "energy": raw.q_transform(
            qrange=(16, 16), tres=0.5, fres=0.5, norm="median", whiten=False
        ),
    }
    controller = WorkspaceController(recovery=False)
    try:
        (source,) = controller.read_io(
            controller.inspect_io(
                {"paths": [str(path)], "datatype": "TimeSeriesDict", "format": "hdf5"}
            )
        )

        def open_maps(q=16):
            return time_frequency_maps(
                controller, source.object_id, {"key": "main"}, 4, q
            )

        first = open_maps()
        group_count = len(controller.project.history.groups)
        changed = open_maps(24)
        assert first["spectrogram"].ref == changed["spectrogram"].ref
        assert first["energy"].ref != changed["energy"].ref
        project = tmp_path / "maps.gwxproj"
        controller.save_workspace(project)
        controller.open_workspace(project)
        controller.restore_workspace(controller.review_restore(), confirmed=True)
        maps = open_maps()
        assert len(controller.project.history.groups) == group_count + 1
        script = tmp_path / "maps.py"
        controller.export_script(script)
        with script.open("a", encoding="utf-8") as out:
            for key, oracle in expected.items():
                data = maps[key]
                assert data.ref.object_id == first[key].ref.object_id
                assert data.unit == str(oracle.unit)
                np.testing.assert_array_equal(data.x_coordinates, oracle.times.value)
                np.testing.assert_array_equal(
                    data.y_coordinates, oracle.frequencies.value
                )
                np.testing.assert_allclose(
                    data.values, oracle.value, rtol=1e-9, atol=1e-12
                )
                band = (data.y_coordinates >= 114) & (data.y_coordinates <= 126)
                target = data.x_coordinates >= 1400000256
                assert (
                    data.values[target][:, band].mean()
                    > data.values[~target][:, band].mean()
                )
                var = data.ref.object_id.replace("-", "_")
                out.write(
                    f"\nnp.savez('{key}.npz', values={var}.value,"
                    f" time={var}.times.value,"
                    f" hz={var}.frequencies.value, unit=str({var}.unit))\n"
                )
        subprocess.run(
            [sys.executable, "-I", str(script)], cwd=tmp_path, check=True, timeout=90
        )
        for key, oracle in expected.items():
            with np.load(tmp_path / f"{key}.npz") as replay:
                assert replay["unit"].item() == str(oracle.unit)
                np.testing.assert_array_equal(replay["time"], oracle.times.value)
                np.testing.assert_array_equal(replay["hz"], oracle.frequencies.value)
                np.testing.assert_allclose(
                    replay["values"], oracle.value, rtol=1e-9, atol=1e-12
                )
    finally:
        controller.finalize_workspace(clean=True)
