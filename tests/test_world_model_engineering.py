"""Clock, coordinate-frame and native input contracts for the local wind-farm models."""

import os
from pathlib import Path

import numpy as np
import pytest

from wfcrl.fastfarm_live_wind import LiveWind
from wfcrl.fastfarm_physics import configure_physics, BEAMDYN_FILES, BEAMDYN_NODES
from wfcrl.fastfarm_direction import direction_state
from wfcrl.fastfarm_substructure import wave_rotation_inputs
from wfcrl.simul_utils import FASTInputFile, create_ff_case
from wfrl.scene.schema import from_dict, SceneError
from wfrl.solver_outputs import prepare_case


def test_compact_blade_keeps_true_gauge_radii_and_tip_node(tmp_path):
    physics = dict(blade_torsion=True, blade_torsion_fidelity='compact24')
    farm = create_ff_case(
        dict(
            num_turbines=1,
            xcoords=[0.0],
            ycoords=[0.0],
            dt=3,
            max_iter=6,
            speed=8.0,
            wind_time_series=None,
            physics=physics,
        ),
        str(tmp_path),
    )
    definitions = prepare_case(farm, physics)
    record = configure_physics(farm, physics)
    spec = record['turbines'][0]['checks']['beamdyn']
    assert spec['dt_seconds'] == pytest.approx(1 / 520)
    assert spec['nodes'] == [1, 6, 10, 16, 21, 24]
    assert definitions[0]['beamdyn_tip_node'] == spec['nodes'][-1]
    base = tmp_path / '5MW_Baseline'
    original = FASTInputFile(str(base / BEAMDYN_FILES[1]))['BeamProperties']
    blade = base / 'NRELOffshrBsline5MW_BeamDyn_Blade24.dat'
    compact = FASTInputFile(str(blade))['BeamProperties']
    index = np.searchsorted(original['span'], compact['span'])
    for prop in ('span', 'K', 'M'):
        np.testing.assert_allclose(compact[prop], original[prop][index], rtol=1.0e-7)
    np.testing.assert_array_equal(
        compact['span'][np.array(spec['nodes']) - 1], original['span'][np.array(BEAMDYN_NODES) - 1]
    )
    blade.write_bytes(blade.read_bytes() + b' ')
    with pytest.raises(ValueError, match='compact24 sectional'):
        configure_physics(farm, physics)


def test_offshore_wave_phase_uses_site_origin_and_combined_modules(tmp_path):
    sea = dict(model='oc3_monopile', hs_m=2.0, tp_s=8.0, direction_deg=155.0, seed=31)
    physics = dict(tower_flex=True, blade_torsion=True, blade_torsion_fidelity='reference')
    farm = create_ff_case(
        dict(
            num_turbines=3,
            xcoords=[-100.0, 404.0, 908.0],
            ycoords=[10.0, -20.0, 32.0],
            dt=3,
            max_iter=6,
            speed=8.0,
            wind_time_series=None,
            direction=305.0,
            physics=physics,
            substructure=sea,
        ),
        str(tmp_path),
    )
    f = FASTInputFile(farm)
    transform = direction_state(farm, f)['transform']
    np.testing.assert_array_equal(transform['translation_m'], [0.0, 0.0])
    current, marine, files = wave_rotation_inputs(farm)
    assert marine['direction_deg'] == 155.0 and current['blade_torsion']
    assert len(files) == 3
    site_deg = np.radians(155.0)
    k_site = np.array([np.cos(site_deg), np.sin(site_deg)])
    for i, hydro in enumerate(files):
        bearing = FASTInputFile(str(hydro))['WaveDir']
        assert bearing == pytest.approx(-170.0)
        k = np.array([np.cos(np.radians(bearing)), np.sin(np.radians(bearing))])
        assert np.dot(k, f['WindTurbines'][i, :2].astype(float)) == pytest.approx(
            k_site @ np.array(transform['world_positions_m'][i][:2]), abs=0.001
        )
        p = FASTInputFile(str(Path(farm).parent / f['WindTurbines'][i, 3].strip('"')))
        assert [p[x] for x in ('CompHydro', 'CompSub', 'CompMooring', 'CompElast')] == [1, 1, 0, 2]


@pytest.fixture
def live_farm():
    farm = dict(
        DT_Low=3.0,
        DT_High=1.0,
        TMax=12.0,
        WindTurbines=np.array([[0, 0, 0, 'T.fst', -10, -10, 0, 10, 10, 10]], dtype=object),
    )
    for axis in 'XYZ':
        farm.update(
            {
                f'N{axis}_High': 3,
                f'N{axis}_Low': 4,
                f'{axis}0_Low': -10 if axis != 'Z' else 0,
                f'd{axis}_Low': 10,
            }
        )
    return farm


def test_live_wind_publishes_only_future_frames(tmp_path, live_farm):
    farm = live_farm
    wind = LiveWind(tmp_path / 'case.fstf', farm, dict(RefHt=10.0, PLExp=0.0), 8.0, 270.0)
    first = wind.directory / 'HighT1' / 'Amb.t8.vtk'
    before = first.read_bytes()
    assert wind.command(450.0) == dict(bearing_deg=90.0, effective_native_time_s=9.0)
    with pytest.raises(ValueError):
        wind.command(float('nan'))
    assert not (first.parent / 'Amb.t9.vtk').exists()
    wind.publish(4)
    assert first.read_bytes() == before
    for path in [first.parent / 'Amb.t9.vtk', wind.directory / 'Low' / 'Amb.t3.vtk']:
        np.testing.assert_allclose(np.loadtxt(path, skiprows=9)[0], [-8, 0, 0], atol=1.0e-6)
    assert (first.parent / 'Amb.t12.vtk').exists() and not (first.parent / 'Amb.t13.vtk').exists()
    with pytest.raises(ValueError, match='No future'):
        wind.command(359.0)

    farm['TMax'] = 18.0
    turn = LiveWind(tmp_path / 'case.fstf', farm, dict(RefHt=10.0, PLExp=0.0), 8.0, 359.0, 359.0)
    with pytest.raises(ValueError, match='exceeds the remaining'):
        turn.command(180.0, transition_s=30.0)
    receipt = turn.command(2.0, transition_s=9.0)
    assert receipt['first_change_native_time_s'] == 9.0 and receipt['effective_native_time_s'] == 15.0
    turn.publish(5)
    np.testing.assert_allclose(turn.headings[3:6], [0.0, 1.0, 2.0], atol=1.0e-10)
    u = np.loadtxt(turn.directory / 'Low' / 'Amb.t5.vtk', skiprows=9)[0]
    assert np.degrees(np.arctan2(u[1], u[0])) == pytest.approx(-3.0)


def test_live_wind_recovers_from_incomplete_interval(tmp_path, live_farm, monkeypatch):
    case = tmp_path / 'case.fstf'
    inflow = dict(RefHt=10.0, PLExp=0.0)
    link = os.link

    def fail_second_link(template, frame):
        if frame.name in {'Amb.t1.vtk', 'Amb.t10.vtk'}:
            raise OSError('frame write failed')
        link(template, frame)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'link', fail_second_link)
        with pytest.raises(OSError, match='frame write failed'):
            LiveWind(case, live_farm, inflow, 8, 270)
    assert list(tmp_path.iterdir()) == []

    wind = LiveWind(case, live_farm, inflow, 8, 270)
    grid = wind.directory / 'HighT1'
    previous = (grid / 'Amb.t8.vtk').read_bytes()
    wind.command(300)
    with monkeypatch.context() as patch:
        patch.setattr(os, 'link', fail_second_link)
        with pytest.raises(OSError, match='frame write failed'):
            wind.publish(3)
    assert wind.published == 2 and list(wind.pending) == [300]
    assert not (grid / 'Amb.t9.vtk').exists()
    wind.command(270)
    wind.publish(3)
    assert (grid / 'Amb.t9.vtk').read_bytes() == previous
    wind.command(80)
    wind.publish(4)
    assert wind.describe()['initial_bearing_deg'] == 270
    assert wind.headings == [270, 270, 270, 270, 80]


def test_scene_live_direction_uses_a_fixed_layout_and_preserves_initial_bearing():
    layout = [dict(id='T1', x=0.0, y=0.0)]
    scene = from_dict(dict(layout=layout, inflow=dict(live_direction=True, direction=320.0)))
    assert scene.to_dict()['inflow']['live_direction']
    args = scene.make_case(5).dict()
    assert args['live_wind_bearing'] == 320.0 and args['direction'] == 320.0
    for invalid in (dict(live_direction='true'), dict(live_direction=True, turbulence='example.bts')):
        with pytest.raises(SceneError, match='live_direction'):
            from_dict(dict(layout=layout, inflow=invalid))


def test_live_wind_retires_only_confirmed_frames_and_unused_templates(tmp_path, live_farm):
    live_farm['TMax'] = 60
    args = (tmp_path / 'Case.fstf', live_farm, dict(RefHt=10., PLExp=0.), 8., 270.)
    rolling = LiveWind(*args)
    archive = LiveWind(*args, keep_frames=True)
    assert rolling.describe()['frame_retention'] == 'rolling_window'
    assert archive.describe()['frame_retention'] == 'full_episode'
    for completed in range(1, rolling.end):
        for wind in (rolling, archive):
            if wind.published < wind.end:
                wind.command(270 + completed % 7)
            wind.retire_consumed(completed)
            wind.publish(completed + 2)
        assert rolling.headings == archive.headings
        first, last = max(0, completed - 2), rolling.published
        assert set(rolling.templates) == set(rolling.headings[first:])
        for name in rolling.grids:
            start = first if name == 'Low' else first * rolling.ratio
            end = last if name == 'Low' else min((last + 1) * rolling.ratio - 1, rolling.end * rolling.ratio)
            frames = sorted((rolling.directory / name).glob('Amb.t*.vtk'))
            indices = {int(p.name[5:-4]) for p in frames}
            assert indices == set(range(start, end + 1))
            assert len(list((rolling.directory / name).glob('field-*.vtk'))) == len(rolling.templates)
            for path in frames:
                assert path.read_bytes() == (archive.directory / name / path.name).read_bytes()
            assert len(list((archive.directory / name).glob('Amb.t*.vtk'))) == end + 1


def test_retiring_live_frames_can_retry_after_an_unlink_error(tmp_path, live_farm, monkeypatch):
    wind = LiveWind(tmp_path / 'case.fstf', live_farm, dict(RefHt=10., PLExp=0.), 8., 270.)
    wind.command(290.)
    wind.publish(4)
    original = Path.unlink

    def fail_one_frame(path, *args, **kwargs):
        if path.name == 'Amb.t1.vtk':
            raise OSError('busy frame')
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'unlink', fail_one_frame)
        with pytest.raises(OSError, match='busy frame'):
            wind.retire_consumed(3)
    wind.retire_consumed(3)
    assert not (wind.directory / 'Low' / 'Amb.t0.vtk').exists()
    assert (wind.directory / 'Low' / 'Amb.t1.vtk').exists()
    assert (wind.directory / 'HighT1' / 'Amb.t3.vtk').exists()
    assert wind.headings == [270., 270., 270., 290., 290.]
