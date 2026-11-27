"""Read-only P0 evidence audit: validation stays active and rings follow the mesh."""
import importlib.util
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

SOURCE = Path(__file__).resolve().parents[1] / "scripts/nrel_existing_video_audit.py"
SPEC = importlib.util.spec_from_file_location("existing_video_audit", SOURCE)
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def stacked_rings(levels, size):
    angle = np.linspace(0, 2 * np.pi, size, endpoint=False)
    return np.concatenate([np.column_stack([np.cos(angle), np.sin(angle), np.full(size, z)])
                           for z in levels])


def test_rings_follow_the_mesh_layout():
    vertices = stacked_rings([0., 1., 2., 3.], 8)
    assert audit.mesh_rings(vertices).shape == (4, 8, 3)
    np.testing.assert_allclose(audit.section_points(vertices, 1.5)[:, 2], 1.5)


@pytest.mark.parametrize("vertices", [stacked_rings([0., 1.], 8)[:-1],
                                      stacked_rings([1., 0.], 8),
                                      stacked_rings([0.], 8)])
def test_irregular_ring_layout_is_rejected(vertices):
    with pytest.raises(ValueError):
        audit.mesh_rings(vertices)


def test_validation_stays_active_under_optimized_python():
    code = ("import importlib.util,sys;s=importlib.util.spec_from_file_location('a',sys.argv[1]);"
            "m=importlib.util.module_from_spec(s);s.loader.exec_module(m)\n"
            "try:\n m.require(False,'x')\nexcept ValueError:\n sys.exit(0)\nsys.exit(1)")
    assert subprocess.run([sys.executable, "-O", "-c", code, str(SOURCE)]).returncode == 0
