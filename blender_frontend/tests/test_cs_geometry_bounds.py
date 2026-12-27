"""Tower rings require a surface; packaged blade sampling retains exact geometry."""
import hashlib
import struct
from types import SimpleNamespace as NS

import pytest

from wfrl_blender import turbine_geometry as geometry


def mesh_digest(mesh):
    """Hash Blender's float32 vertices and polygon indices in little endian."""
    vertices, faces = mesh
    digest = hashlib.sha256()
    for vertex in vertices:
        digest.update(struct.pack('<3f', *vertex))
    for face in faces:
        digest.update(struct.pack('<' + 'I' * (len(face) + 1), len(face), *face))
    return digest.hexdigest()


@pytest.mark.parametrize('count', [-1, 0, 1, 2])
def test_tower_rejects_degenerate_ring_count(count):
    with pytest.raises(ValueError):
        geometry.tower_mesh(count)
    mesh = NS(polygons=[NS(vertices=face) for face in geometry._ring_faces(
        len(geometry.geometry_data()['tower_stations']), count)])
    with pytest.raises(ValueError):
        geometry.tower_side_polygon_ids(mesh, count)


@pytest.mark.parametrize('model,subdiv,count,expected', [
    ('nrel5mw', 4, 48, 'e1314defd06f22984f651410b0c669109fe65356fcb29c5528b70321147556a3'),
    ('nrel5mw', 6, 64, 'ac7b3fa517a9031092063f3b8041a5594ecc64716621e6d89388962e99bbec81'),
    ('nrel5mw', 8, 96, '49366ea7731c1a90e015d6951d1db9eb2d0dc52908a7de6bcfb848bf5f795137'),
    ('rootkink', 4, 48, '63e2a5784452ebdd528a111d47a51eea011cec8ee56c4e7a864ca565bdceb1da'),
    ('rootkink', 6, 64, '916d8a90ded5c615d1facd51ed615063ff61b626565a5e1559b166e0c5817bed'),
    ('rootkink', 8, 96, '520f24f6421326be217f192065b8d54d6e3f1ec5ba8642f2345fcf1ad3026eda'),
])
def test_packaged_blade_loft_hash(model, subdiv, count, expected):
    assert mesh_digest(geometry.blade_mesh(subdiv, count, model)) == expected


def test_packaged_tower_hash():
    assert mesh_digest(geometry.tower_mesh()) == 'd3da198e1c3be8d82b7abc9013de8cd1e4b495dac9202c81adcbd29d7ab7da83'
