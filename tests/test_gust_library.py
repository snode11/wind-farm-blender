"""Gust boxes: naming, selection, superposition and timing limits."""
import json

import numpy as np
import pytest

from scripts.inflow import generate_gust as gusts
from wfrl import inflow
from wfrl.windcond import resolve_turbulence

BASE = "ts_u8_ti8_s42"
NAME = "ts_u8_ti8_s42_g5_d10_t60"


@pytest.fixture
def library(tmp_path):
    """A coarse periodic 300 s box covering the turb3_row domain."""
    from openfast_toolbox.io import TurbSimFile

    root = tmp_path / "library"
    root.mkdir()
    wind = TurbSimFile()
    wind["ID"], wind["zRef"], wind["uRef"] = 8, 180., 9.19
    wind["t"], wind["y"], wind["z"] = np.arange(1500) * .2, np.arange(-340., 341., 10.), np.arange(10., 351., 10.)
    wind["u"] = np.zeros((3, 1500, 69, 35))
    wind["u"][0] = 8. + .6 * np.sin(np.arange(1500) * .37)[:, None, None]
    path = root / (BASE + ".bts")
    wind.write(str(path))
    entry = dict(name=BASE, file=path.name, wind_speed_mps=8., ti=8., seed=42, target_hub_ti_percent=8.,
                 size_bytes=path.stat().st_size, sha256=inflow.file_sha256(path),
                 coverage=dict(simulation_seconds=60., advection_speed_mps=9.19,
                               high_domain=dict(X0_High=[-76.4, 427.6, 931.6], NX_High=33, dX_High=4.8)))
    (root / "manifest.json").write_text(
        json.dumps({"schema": inflow.MANIFEST_SCHEMA, "boxes": [entry]}), encoding="utf-8")
    return root


def make(root, tmp_path, **changes):
    values = dict(amplitude=5, duration=10, start=60) | changes
    return gusts.generate_gust(BASE, library_dir=root, scratch_root=tmp_path, **values)


def test_profile_starts_and_ends_at_zero_and_peaks_at_the_requested_amplitude():
    profile = gusts.gust_profile(np.linspace(0, 1, 1001))
    assert profile[[0, 500, -1]] == pytest.approx([0, 1, 0], abs=1e-9)
    assert (profile >= 0).all() and profile == pytest.approx(profile[::-1], abs=1e-12)
    assert profile.max() == pytest.approx(1, abs=1e-9)
    signal = gusts.gust_signal(np.arange(0, 100, .1), 5, 10, 60)
    assert not signal[:600].any() and not signal[702:].any()
    assert signal.max() == pytest.approx(5, abs=.01)


def test_gust_box_is_selected_by_name_string_and_tuple(library, tmp_path, monkeypatch):
    background = (library / (BASE + ".bts")).read_bytes()
    entry = make(library, tmp_path)
    path = str(library / (NAME + ".bts"))
    assert entry["name"] == NAME
    monkeypatch.setenv("WFRL_TURBULENCE_DIR", str(library))
    for selection in (NAME, NAME + ".bts", "bts:8,8,42,5,10,60", (8, 8, 42, 5, 10, 60)):
        assert inflow.resolve_bts(selection) == path
    assert resolve_turbulence(wind_speed=8, ti=8, seed=42, gust=(5, 10, 60)) == path
    # The background keeps its own identity and bytes.
    assert inflow.resolve_bts("bts:8,8,42") == str(library / (BASE + ".bts"))
    assert (library / (BASE + ".bts")).read_bytes() == background
    with pytest.raises(FileExistsError, match="拒绝覆盖"):
        make(library, tmp_path)
    with pytest.raises(ValueError, match="未叠加阵风"):
        gusts.generate_gust(NAME, amplitude=5, duration=10, start=20, library_dir=library, scratch_root=tmp_path)


def test_only_the_longitudinal_wind_changes_and_only_during_the_gust(library, tmp_path):
    from openfast_toolbox.io import TurbSimFile

    make(library, tmp_path, amplitude=5.5)
    before = TurbSimFile(str(library / (BASE + ".bts")))
    after = TurbSimFile(str(library / "ts_u8_ti8_s42_g5p5_d10_t60.bts"))
    assert after["ID"] == 8 and after["uRef"] == before["uRef"]
    difference = after["u"] - before["u"]
    expected = gusts.gust_signal(before["t"], 5.5, 10, 60)
    assert np.abs(difference[0] - expected[:, None, None]).max() < 1e-3
    assert np.abs(difference[1:]).max() < 1e-3


@pytest.mark.parametrize("changes,message", [
    (dict(amplitude=0), "正数"), (dict(duration=-1), "正数"), (dict(start=-1), "负数"),
    (dict(amplitude=float("nan")), "有限"), (dict(start=True), "有限"),
    (dict(duration=1), "时间步"), (dict(start=180), "下游"),
])
def test_invalid_gusts_leave_the_library_unchanged(library, tmp_path, changes, message):
    before = sorted((p.name, p.read_bytes()) for p in library.iterdir())
    with pytest.raises(ValueError, match=message):
        make(library, tmp_path, **changes)
    assert sorted((p.name, p.read_bytes()) for p in library.iterdir()) == before


@pytest.mark.parametrize("selection", ["bts:8,8,42,5", "bts:8,8,42,5,10", (8, 8, 42, 5), (8, 8, 42, 0, 10, 60)])
def test_incomplete_gust_selection_is_rejected(library, selection):
    with pytest.raises(ValueError):
        inflow.resolve_bts(selection, library_dir=library)
