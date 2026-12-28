"""从封装的 NREL 叶片设计生成固定截面，不读取回放姿态。"""
import hashlib
from pathlib import Path

import numpy as np
from wfrl_blender import turbine_geometry as tg

if __package__:
    from . import model
else:
    import model


def _diameter(points):
    return np.linalg.norm(points[:, None] - points[None, :], axis=-1).max()


def build_template(turbine):
    """Return a blade-healthy-loft.v1 payload for a calibration's turbine."""
    cfg = model.TurbineConfig.from_dict(turbine)
    scalars = tg.geometry_data()["scalars"]
    if (cfg.hub_radius_m, cfg.tip_radius_m) != (scalars["HubRad"], scalars["TipRad"]):
        raise ValueError("Turbine hub and tip radii must match the packaged blade geometry")
    if cfg.n_sections < 2 or cfg.healthy_template is not None:
        raise ValueError("Design sections require at least two sections and no embedded template")
    n = cfg.n_ring
    vertices = np.asarray(tg.blade_mesh(8, n)[0], float)
    rings = vertices[:-1].reshape(-1, n, 3)
    # The rounded pole supplies its centre; the radial endpoint is nominal TipRad.
    z = np.r_[rings[:, 0, 2], scalars["TipRad"]]
    if (z[0] != cfg.hub_radius_m or not (rings[:, :, 2] == z[:-1, None]).all()
            or not (np.diff(z) > 0).all()):
        raise ValueError("Invalid packaged blade span")
    r = model.BladeTemplate(cfg).r
    # (downstream, chordwise) -> (leading, upwind). Keep TE at index zero
    # and follow the pressure side to LE, then the suction side back to TE.
    source = -rings[:, (-np.arange(n)) % n, 1::-1]
    center = -vertices[-1, 1::-1]
    xy = np.concatenate([source, np.broadcast_to(center, (1, n, 2))])
    offsets = np.stack([np.interp(r, z, col) for col in xy.reshape(len(z), -1).T],
                       axis=1).reshape(len(r), n, 2)
    tip = source[-1] - source[-1].mean(axis=0)
    offsets[-1] = center + tip * (1e-6 / _diameter(tip))
    asset = Path(tg.__file__).parent / tg.MODELS[tg.DEFAULT_MODEL][0]
    payload = {
        "schema": "blade-healthy-loft.v1",
        "coordinate_contract": "leading_upwind_radial_metres",
        "ring_contract": "TE_pressure_LE_suction_cosine_chord",
        "dimension_contract": {key: getattr(cfg, key) for key in
                               ("hub_radius_m", "tip_radius_m", "n_sections", "n_ring")},
        "radii_m": r.tolist(), "offsets_m": offsets.tolist(),
        "section_chord_m": [float(_diameter(ring)) for ring in offsets],
        "provenance": {"kind": "fixed_design_asset",
                       "geometry_asset_sha256": hashlib.sha256(asset.read_bytes()).hexdigest(),
                       "builder_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()},
        "tip_policy": "source_illustrative_taper_with_1um_terminal_ring",
    }
    cfg.healthy_template_sha256 = model.healthy_template_sha256(payload)
    model.validate_healthy_template(payload, cfg)
    return payload
