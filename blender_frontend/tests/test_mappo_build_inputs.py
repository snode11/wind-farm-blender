"""Small, in-memory extension payloads, without building a ZIP."""
import json

import pytest

from scripts.blender import build_extension as builder


PREFIX = 'assets/blade_recon_mappo_tex/'
EXAMPLE = 'assets/examples/mappo_reconstruction_split.blend'


def test_canonical_payload_requires_split_example():
    builder._validate_mappo_texture_payloads([], required=False)
    with pytest.raises(ValueError, match='mappo_reconstruction_split.blend'):
        builder._validate_mappo_texture_payloads([])


def test_reject_undeclared_texture_file():
    manifest = dict(schema='wfrl.blade-recon-provenance.v1',
                    source_classification='SAME_SOURCE_SIMULATION', files={})
    with pytest.raises(ValueError, match='stray.png'):
        builder._validate_mappo_texture_payloads([
            (EXAMPLE, b'example'), (PREFIX + 'manifest.json', json.dumps(manifest).encode()),
            (PREFIX + 'texture/stray.png', b'unlisted')])


def test_blend_backups_are_excluded(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, 'PACKAGE_SOURCE', tmp_path)
    path = tmp_path / EXAMPLE
    path.parent.mkdir(parents=True)
    for suffix in ('', '1', '2', '12'):
        path.with_name(path.name + suffix).touch()
    names = [name for name, _ in builder._payloads() if name.startswith('assets/')]
    assert names == [EXAMPLE]


def test_canonical_texture_rejects_other_turbine():
    manifest = dict(schema='wfrl.blade-recon-provenance.v1',
                    source_classification='SAME_SOURCE_SIMULATION', turbine_id='T2', files={})
    with pytest.raises(ValueError, match='requires T1'):
        builder._validate_mappo_texture_payloads([
            (EXAMPLE, b'example'), (PREFIX + 'manifest.json', json.dumps(manifest).encode())])
