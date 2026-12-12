"""Research workflow from native intake to independent replay of both band revisions."""

import json
import subprocess
import sys

import numpy as np
import pytest
from astropy import units as u
from gwexpy.timeseries import TimeSeries

from examples.resonance_reference import write_reference
from gwexpy_studio.application.selection_analysis import compare_selections
from gwexpy_studio.application.workspace_controller import WorkspaceController
from gwexpy_studio.domain.project import Project
from gwexpy_studio.errors import ProjectFormatError
from gwexpy_studio.ops.native_selection import selected_slice


def test_off_grid_interval_and_empty_band():
    raw = TimeSeries(np.arange(16.0), t0=10, sample_rate=4)
    params = {"time": {"name": "event", "value": [10.01, 10.75]}}
    result = selected_slice("time", {"self": raw}, params)
    assert result.details["indices"] == [1, 3]
    np.testing.assert_array_equal(result.value.times.value, [10.25, 10.5])
    with pytest.raises(ValueError, match="outside"):
        selected_slice(
            "time", {"self": raw}, {"time": {"name": "bad", "value": [9, 11]}}
        )
    with pytest.raises(ValueError, match="matching"):
        selected_slice(
            "time",
            {"self": raw, "reference": TimeSeries(raw.value, t0=11, sample_rate=4)},
            params,
        )
    with pytest.raises(ValueError, match="no samples or bins"):
        selected_slice(
            "band",
            {"self": raw.psd(fftlength=1)},
            {"band": {"name": "gap", "value": [0.2, 0.3]}, "label": "gap"},
        )


def test_selection_branches_restore_and_replay(tmp_path):
    directory = tmp_path / "reference"
    write_reference(directory)
    config = json.loads((directory / "reference.json").read_text())
    fft = {"fftlength": 8, "overlap": 4, "window": "hann"}
    drafts = {
        "time": {},
        "band": {"name": "Peak", "value": [114, 126]},
        "channels": {
            "name": "Sensors",
            "value": [{"key": k} for k in ("main", "witness", "control")],
        },
    }
    c = WorkspaceController(recovery=False)
    try:
        (source,) = c.read_io(
            c.inspect_io(
                {
                    "paths": [str(directory / "measurement.h5")],
                    "datatype": "TimeSeriesDict",
                    "format": "hdf5",
                }
            )
        )
        expected = {}
        with np.load(directory / "spectra.npz") as arrays:
            for interval, low, high in (
                ("baseline", 114, 126),
                ("target", 114, 126),
                ("target", 114.01, 125.99),
            ):
                drafts["time"] = {
                    "name": interval,
                    "value": config["time_gps_s"][interval],
                }
                drafts["band"]["value"] = [low, high]
                compare_selections(c, source.object_id, drafts)
                outputs = compare_selections(c, source.object_id, drafts, fft=fft)
                f = arrays["frequency_hz"]
                mask = (f >= low) & (f <= high)
                for index, key in (
                    (0, "main_psd"),
                    (1, "witness_coherence"),
                    (2, "transfer_main_over_witness"),
                    (3, "control_coherence"),
                ):
                    expected[outputs[index]] = (
                        f[mask],
                        arrays[f"{interval}_{key}"][mask],
                        {0: u.m**2 / u.Hz, 2: u.m / u.V}.get(index, u.one),
                    )
                if interval == "target":
                    parent = c.project.graph.producer_of(outputs[0]).inputs["self"]
                    if low == 114:
                        original_psd = parent
                    else:
                        assert original_psd == parent
        assert len(c.project.selections) == 5
        path = tmp_path / "investigation.gwxproj"
        c.save_workspace(path)
        c.open_workspace(path)
        c.restore_workspace(c.review_restore(), confirmed=True)
        for oid, (freq, values, unit) in expected.items():
            data = c.fetch_member_preview_payload(oid).preview
            np.testing.assert_array_equal(data.x_coordinates, freq)
            assert u.Unit(data.unit or "") == unit
            np.testing.assert_allclose(data.values, values, rtol=1e-9, atol=1e-12)
        script = tmp_path / "replay.py"
        c.export_script(script)
        probes = []
        for oid in expected:
            name = oid.replace("-", "_")
            probes.extend(
                [
                    f"{name}={name}.value",
                    f"{name}_hz={name}.frequencies.to_value('Hz')",
                    f"{name}_unit=str({name}.unit)",
                ]
            )
        with script.open("a", encoding="utf-8") as stream:
            stream.write(f"\nnp.savez('replayed.npz', {', '.join(probes)})\n")
        subprocess.run(
            [sys.executable, "-I", str(script)], cwd=tmp_path, check=True, timeout=90
        )
        with np.load(tmp_path / "replayed.npz") as replayed:
            for oid, (freq, values, unit) in expected.items():
                name = oid.replace("-", "_")
                np.testing.assert_array_equal(replayed[name + "_hz"], freq)
                assert u.Unit(replayed[name + "_unit"].item()) == unit
                np.testing.assert_allclose(
                    replayed[name], values, rtol=1e-9, atol=1e-12
                )
        broken = json.loads(path.read_text())
        broken["selections"][-1]["value"] = [115, 120]
        with pytest.raises(ProjectFormatError, match="altered"):
            Project.from_dict(broken)
    finally:
        c.finalize_workspace(clean=True)
