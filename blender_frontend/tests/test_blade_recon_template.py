"""Fixed-section geometry, companion validation and analytic atlas boundaries."""
import copy
import json

import numpy as np
import pytest

from blade_recon import model
from blade_recon.healthy_template import build_template
from blender_frontend.tests.test_blade_recon_data import sample_camera
from blender_frontend.tests.test_cc_reconstruction_data_resources import surface_files
from blender_frontend.tests.test_cc_reconstruction_lifecycle import runtime, Scene
from wfrl_blender.blade_recon_data import MODEL_SHA256, ReconSequence, TexturePackage


@pytest.fixture
def design():
    cfg = model.TurbineConfig(prebend_tip_m=1., spin=-1)
    cfg.healthy_template = build_template(cfg.to_dict())
    cfg.healthy_template_sha256 = model.healthy_template_sha256(cfg.healthy_template)
    rng = np.random.default_rng(753)
    frames = []
    for i in range(20):
        state = np.r_[rng.uniform(-720, 720), rng.uniform(-5, 90, 3), rng.uniform(-3, 12, 3),
                      rng.uniform(-2, 2, 3), rng.uniform(-3, 3, 3)]
        frames.append(dict(frame=i, t=i / 10, state=state.tolist(), observed_sections=[[0]*cfg.n_sections]*3))
    return dict(turbine=cfg.to_dict(), fps=10, state_names=model.STATE_NAMES, frames=frames)


def test_saved_and_embedded_design_matches_solver_at_twenty_states(design, tmp_path):
    path = tmp_path / 'recon.json'
    path.write_text(json.dumps(design), encoding='utf-8')
    sequence = ReconSequence(path)
    truth = dict(turbine=design['turbine'], frames=design['frames'])
    cameras = dict(sample_camera(), turbine=design['turbine'])
    restored = ReconSequence.from_data(json.loads(json.dumps(sequence.data)), truth, cameras)
    solver = model.Rotor(model.TurbineConfig.from_dict(design['turbine']))
    for i, state in enumerate(sequence.states):
        expected = solver.forward(state)
        for actual in (sequence.geometry(i), restored.geometry(i), restored.truth_geometry(i)):
            for points, reference in zip(actual, expected, strict=True):
                assert np.linalg.norm(points - reference, axis=-1).max() <= 1e-9


@pytest.mark.parametrize('fault', ['hash', 'dimension', 'extra', 'degenerate', 'radius', 'contract'])
def test_invalid_design_is_rejected(design, fault):
    turbine = design['turbine']
    payload = turbine['healthy_template']
    if fault == 'hash':
        payload['offsets_m'][0][0][0] += 1.
    elif fault == 'dimension':
        turbine['n_ring'] += 2
    elif fault == 'extra':
        payload['states'] = []
    elif fault == 'degenerate':
        payload['offsets_m'][0] = [[0., 0.]] * turbine['n_ring']
    elif fault == 'radius':
        payload['radii_m'][2] = payload['radii_m'][1]
    else:
        payload['ring_contract'] = 'reversed'
    if fault != 'hash':
        turbine['healthy_template_sha256'] = model.healthy_template_sha256(payload)
    with pytest.raises(ValueError, match='integrity' if fault == 'hash' else 'healthy template'):
        ReconSequence.from_data(design)


@pytest.mark.parametrize('label', ['truth', 'cameras'])
@pytest.mark.parametrize('missing', [False, True])
def test_companions_must_match_the_design(design, label, missing):
    turbine = copy.deepcopy(design['turbine'])
    if missing:
        del turbine['healthy_template'], turbine['healthy_template_sha256']
    else:
        turbine['healthy_template']['offsets_m'][0][0][0] += 1.
        turbine['healthy_template_sha256'] = model.healthy_template_sha256(turbine['healthy_template'])
    companion = sample_camera() if label == 'cameras' else dict(frames=design['frames'])
    companion['turbine'] = turbine
    with pytest.raises(ValueError, match=label + '.turbine does not match'):
        ReconSequence.from_data(design, **{label + '_data': companion})


def test_design_rejects_texture_and_rgb_evidence_before_decode(runtime, design, tmp_path):
    rotor = ReconSequence.from_data(design).rotor
    with pytest.raises(ValueError, match='analytic.*healthy_template'):
        TexturePackage(tmp_path, rotor)
    surface = runtime.load('blade_recon_surface')
    path, _ = surface_files(tmp_path, design)
    with pytest.raises(ValueError, match='analytic.*healthy_template'):
        surface._read_surface_sequence(path)


def test_saved_evidence_atlas_cannot_bind_to_design(runtime, design, monkeypatch):
    surface = runtime.load('blade_recon_surface')
    scene = Scene('blade_recon_surface')
    scene.update(surface_model_sha256=MODEL_SHA256, surface_recon_sha256='source')
    metadata = dict(model_sha256=MODEL_SHA256, recon_sha256='source')
    monkeypatch.setattr(surface, '_embedded', lambda scene, key: design if key == 'recon' else metadata)
    with pytest.raises(ValueError, match='analytic.*healthy_template'):
        surface.restore(scene)


@pytest.mark.parametrize('use_design', [False, True])
def test_mappo_section_mapping_and_display_uv(design, tmp_path, use_design):
    from blade_recon.atlas import Atlas
    from blender_frontend.tests.test_blade_recon_texture_data import png
    from wfrl_blender.blade_recon_template import corner_uv, validate_mappo_atlas

    if not use_design:
        del design['turbine']['healthy_template'], design['turbine']['healthy_template_sha256']
    rotor = ReconSequence.from_data(design).rotor
    solver = model.Rotor(model.TurbineConfig.from_dict(design['turbine']))
    atlas = Atlas(solver.tpl, dr=1., n_cols=12)
    meta = dict(atlas=atlas.meta(), n_sections=rotor.cfg.n_sections, n_ring=rotor.cfg.n_ring)
    path = tmp_path / 'texture.json'
    path.write_text(json.dumps(meta), encoding='utf-8')
    for blade in (1, 2, 3):
        (tmp_path / f'blade{blade}_tex.png').write_bytes(png(atlas.W, atlas.H))
    package = TexturePackage(tmp_path, rotor, mappo=True)
    validate_mappo_atlas(rotor, package.manifest['atlas'])
    assert np.array_equal(corner_uv(rotor, rotor.tpl.faces()),
                          atlas.corner_uv(solver.tpl.faces()).astype(np.float32))
    for key in ('radii_m', 'perimeter_m', 'tau_le'):
        bad = copy.deepcopy(meta)
        bad['atlas'][key][2] += 1e-6
        path.write_text(json.dumps(bad), encoding='utf-8')
        with pytest.raises(ValueError, match=key):
            TexturePackage(tmp_path, rotor, mappo=True)
        del bad['atlas'][key]
        with pytest.raises(ValueError, match=key):
            validate_mappo_atlas(rotor, bad['atlas'])
    if use_design:
        with pytest.raises(ValueError, match='radii_m'):
            validate_mappo_atlas(rotor, {})
