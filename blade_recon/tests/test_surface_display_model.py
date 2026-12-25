"""Surface packages carry the identity of the forward model that displays them."""
import importlib
import json
from pathlib import Path
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
BUNDLED = ROOT / 'blender_frontend/wfrl_blender/_vendor/blade_recon/model.py'
sys.path.insert(0, str(ROOT / 'blade_recon'))

import model
import surface_io
from surface_texture import UNKNOWN, atlas_binding


def test_packages_bind_to_the_model_bundled_with_the_extension():
    assert Path(surface_io.model.__file__).samefile(BUNDLED)


def test_flat_and_package_imports_share_the_display_model(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    assert importlib.import_module('blade_recon.surface_io').model is surface_io.model


def test_written_package_names_the_bundled_model_and_reads_back(tmp_path):
    cv2 = pytest.importorskip('cv2')
    config = surface_io.model.TurbineConfig()
    recon, image = tmp_path / 'recon.json', tmp_path / 'C1.png'
    recon.write_text(json.dumps({'fps': 10., 'turbine': config.to_dict(),
                                 'frames': [{'frame': 0, 't': 0., 'state': [0.] * 13}]}))
    assert cv2.imwrite(str(image), np.full((4, 6, 3), 90, np.uint8))
    shape = (3, 8, 8)
    arrays = dict(atlas_binding(surface_io.model.Rotor(config), shape[1:]),
                  texture_rgb=np.full((*shape, 3), UNKNOWN, np.uint8), captured_rgb=np.zeros((*shape, 3), np.uint8),
                  support_status=np.zeros(shape, np.uint8), sample_count=np.zeros(shape, np.uint16),
                  source_index=np.full(shape, -1, np.int32), source_xy=np.full((*shape, 2), -1, np.int32),
                  template_area_weights_m2=np.ones(shape[1:]))
    texel = (1, 2, 5)                               # one texel sampled from image pixel (4, 3)
    for name, value in dict(texture_rgb=90, captured_rgb=90, support_status=1, sample_count=1,
                            source_index=0, source_xy=(4, 3)).items():
        arrays[name][texel] = value
    source = {'rgb_path': str(image), 'rgb_sha256': surface_io.sha256(image), 'original_size': [6, 4]}
    path = surface_io.write_surface_package(tmp_path / 'package', recon, arrays, [source], {},
                                            experiment_id='round-trip')
    package = surface_io.load_surface_package(path, explicit_recon_path=recon)
    assert package['metadata']['model_sha256'] == surface_io.sha256(BUNDLED)
    for name, value in arrays.items():
        np.testing.assert_array_equal(package['arrays'][name], value)


def test_solver_and_display_models_generate_identical_analytic_geometry():
    solver = model.Rotor(model.TurbineConfig())
    display = surface_io.model.Rotor(surface_io.model.TurbineConfig())
    assert solver.cfg.to_dict() == display.cfg.to_dict()
    np.testing.assert_array_equal(solver.tpl.faces(), display.tpl.faces())
    rng = np.random.default_rng(7)
    for _ in range(20):
        state = np.r_[rng.uniform(0, 360), rng.uniform(-5, 90, 3), rng.uniform(-3, 12, 3),
                      rng.uniform(-2, 2, 3), rng.uniform(-3, 3, 3)]
        for actual, expected in zip(solver.forward(state), display.forward(state)):
            np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize('field', ['healthy_template', 'healthy_template_sha256'])
def test_healthy_loft_is_rejected_instead_of_silently_dropped(field):
    recon = {'fps': 10., 'turbine': {**model.TurbineConfig().to_dict(), field: {}},
             'frames': [{'frame': 0, 't': 0., 'state': [0.] * 13}]}
    with pytest.raises(ValueError, match='analytic blade template'):
        surface_io._recon_config(recon)
    recon['turbine'].pop(field)
    assert surface_io._recon_config(recon).to_dict() == model.TurbineConfig().to_dict()
