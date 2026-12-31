"""Mean-speed ramp boxes: timeline, turbulence, naming and timing limits."""
import numpy as np
import pytest

from scripts.inflow import generate_ramp as ramps
from tests.test_gust_library import BASE, gusts, library  # noqa: F401 - shared library fixture
from wfrl import inflow
from wfrl.windcond import resolve_turbulence

NAME = "ts_u8_ti8_s42_r12_d40_t100"


def make(root, tmp_path, **changes):
    values = dict(end_speed=12, duration=40, start=100) | changes
    return ramps.generate_ramp(BASE, library_dir=root, scratch_root=tmp_path, **values)


def read(root, name):
    from openfast_toolbox.io import TurbSimFile

    return TurbSimFile(str(root / (name + ".bts")))


@pytest.mark.parametrize("end_speed", [12., 5.])
def test_mean_speed_follows_the_requested_timeline_and_returns_before_the_wrap(library, tmp_path, end_speed):
    entry = make(library, tmp_path, end_speed=end_speed)
    before, after = read(library, BASE), read(library, entry["name"])
    assert after["ID"] == 8 and after["uRef"] == before["uRef"]
    times, usable, returned = before["t"], entry["ramp"]["usable_until_s"], entry["ramp"]["returned_s"]
    hub = after["u"][0, :, 0, 8]

    def mean(start, end):
        return hub[(times >= start) & (times < end)].mean()

    assert mean(0, 100) == pytest.approx(8, abs=.05)
    assert mean(115, 125) == pytest.approx((8 + end_speed) / 2, abs=.25)
    assert mean(140, usable) == pytest.approx(end_speed, abs=.1)
    # The wind downstream of x=0 at time zero is the unchanged background.
    outside = (times <= 100) | (times >= returned)
    assert np.abs(after["u"] - before["u"])[:, outside].max() < 1e-3


def test_fluctuations_are_the_background_turbulence_times_the_selected_factor(library, tmp_path):
    entry = make(library, tmp_path)
    before, after = read(library, BASE), read(library, NAME)
    held = (before["t"] >= 140) & (before["t"] <= entry["ramp"]["usable_until_s"])
    factor = ramps.turbulence_factor(12., 8.)
    assert factor == pytest.approx(1.5)
    assert ramps.turbulence_factor(8., 8.) == pytest.approx(1)
    speeds = np.array([5., 8., 12.])
    scaled = ramps.turbulence_factor(speeds, 8.)
    assert scaled.shape == speeds.shape and scaled == pytest.approx([5. / 8., 1., 1.5])
    assert entry["ramp"]["end_turbulence_factor"] == pytest.approx(factor)
    mean = before["u"][0].mean(axis=(0, 1))
    expected = mean * 1.5 + (before["u"][0][held] - mean) * factor
    assert np.abs(after["u"][0][held] - expected).max() < 1e-3


def test_ramp_box_is_selected_by_name_and_reports_its_usable_time(library, tmp_path, monkeypatch):
    entry = make(library, tmp_path)
    monkeypatch.setenv("WFRL_TURBULENCE_DIR", str(library))
    path = str(library / (NAME + ".bts"))
    assert entry["name"] == NAME
    assert inflow.resolve_bts(NAME) == resolve_turbulence(NAME) == path
    assert inflow.resolve_bts("bts:8,8,42") == str(library / (BASE + ".bts"))
    usable = entry["ramp"]["usable_until_s"]
    assert inflow.ramp_usable_until(NAME) == inflow.ramp_usable_until(path) == usable
    assert inflow.ramp_usable_until(BASE) is None
    (library / "manifest.json").write_text("broken", encoding="utf-8")
    assert inflow.ramp_usable_until(path) is None


def test_a_changed_box_cannot_be_changed_again(library, tmp_path):
    make(library, tmp_path)
    with pytest.raises(FileExistsError, match="拒绝覆盖"):
        make(library, tmp_path)
    with pytest.raises(ValueError, match="未叠加"):
        gusts.generate_gust(NAME, amplitude=5, duration=10, start=20, library_dir=library, scratch_root=tmp_path)
    with pytest.raises(ValueError, match="一种"):
        inflow.turbulence_name(8, 8, 42, gust=(5, 10, 60), ramp=(12, 40, 100))


@pytest.mark.parametrize("changes,message", [
    (dict(end_speed=8), "相同"), (dict(end_speed=2), "之间"), (dict(end_speed=30), "之间"),
    (dict(end_speed=float("nan")), "有限"), (dict(duration=0), "正数"), (dict(start=-1), "负数"),
    (dict(start=140), "更长"),
])
def test_invalid_ramps_leave_the_library_unchanged(library, tmp_path, changes, message):
    before = sorted((p.name, p.read_bytes()) for p in library.iterdir())
    with pytest.raises(ValueError, match=message):
        make(library, tmp_path, **changes)
    assert sorted((p.name, p.read_bytes()) for p in library.iterdir()) == before
