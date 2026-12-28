"""Offline blade-healthy-loft.v1 validation and geometry for saved reconstructions."""
from dataclasses import dataclass
import hashlib
import json
import math

import numpy as np

from ._vendor.blade_recon import model


def healthy_template_sha256(payload):
    """Stable identity survives JSON serialization and Blender save/reopen."""
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':'),
                                    allow_nan=False).encode('utf-8')).hexdigest()


def validate_healthy_template(payload, cfg):
    """Fixed r/ring design coordinates only; no dynamic or material answer fields."""
    required = {'schema', 'coordinate_contract', 'ring_contract', 'dimension_contract',
                'radii_m', 'offsets_m', 'section_chord_m', 'provenance', 'tip_policy'}
    if not isinstance(payload, dict) or set(payload) != required:
        raise ValueError('healthy template requires only the fixed-design schema fields')
    if (payload['schema'] != 'blade-healthy-loft.v1'
            or payload['coordinate_contract'] != 'leading_upwind_radial_metres'
            or payload['ring_contract'] != 'TE_pressure_LE_suction_cosine_chord'):
        raise ValueError('unsupported healthy template coordinate contract')
    dims = payload['dimension_contract']
    if not isinstance(dims, dict) or set(dims) != {'hub_radius_m', 'tip_radius_m', 'n_sections', 'n_ring'}:
        raise ValueError('healthy template dimension contract is incomplete')
    for key in dims:
        if isinstance(dims[key], bool) or dims[key] != getattr(cfg, key):
            raise ValueError('healthy template/config mismatch: ' + key)
    source = payload['provenance']
    if (not isinstance(source, dict) or set(source) != {'kind', 'geometry_asset_sha256', 'builder_sha256'}
            or source['kind'] != 'fixed_design_asset'
            or any(not isinstance(source[k], str) or len(source[k]) != 64
                   or any(c not in '0123456789abcdef' for c in source[k])
                   for k in ('geometry_asset_sha256', 'builder_sha256'))):
        raise ValueError('healthy template requires fixed-design source hashes')
    if payload['tip_policy'] != 'source_illustrative_taper_with_1um_terminal_ring':
        raise ValueError('unsupported healthy template tip policy')
    r = np.asarray(payload['radii_m'], float)
    offsets = np.asarray(payload['offsets_m'], float)
    chord = np.asarray(payload['section_chord_m'], float)
    if (r.shape != (cfg.n_sections,) or offsets.shape != (cfg.n_sections, cfg.n_ring, 2)
            or chord.shape != r.shape or not np.isfinite(r).all()
            or not np.isfinite(offsets).all() or not np.isfinite(chord).all()
            or not (np.diff(r) > 0).all() or (chord <= 0).any()
            or not np.isclose(r[0], cfg.hub_radius_m, atol=1e-9, rtol=0)
            or not np.isclose(r[-1], cfg.tip_radius_m, atol=1e-9, rtol=0)
            or cfg.n_ring < 12 or cfg.n_ring % 2):
        raise ValueError('invalid healthy template fixed coordinates')
    perimeter = np.linalg.norm(np.roll(offsets, -1, axis=1) - offsets, axis=2).sum(axis=1)
    if (perimeter <= 0).any():
        raise ValueError('healthy template has a degenerate closed ring')
    if not cfg.healthy_template_sha256 or healthy_template_sha256(payload) != cfg.healthy_template_sha256:
        raise ValueError('healthy template payload integrity mismatch')
    return r, offsets, chord


@dataclass
class DesignConfig(model.TurbineConfig):
    """Include the full design in the inherited dataclass serialization."""
    healthy_template: dict | None = None
    healthy_template_sha256: str = ''

    def __post_init__(self):
        self.coordinates = validate_healthy_template(self.healthy_template, self)


class DesignRotor(model.Rotor):
    """Use the bundled pose and deformation model with fixed design sections."""

    def __init__(self, cfg):
        super().__init__(cfg)
        tpl = self.tpl
        tpl.r, offsets, tpl.chord = cfg.coordinates
        tpl.twist = np.zeros_like(tpl.r)
        tpl.tc = np.zeros_like(tpl.r)
        tpl.x_pa = np.zeros_like(tpl.r)
        tpl.xi = (tpl.r - cfg.hub_radius_m) / (cfg.tip_radius_m - cfg.hub_radius_m)
        tpl.phi_f1 = model.poly_mode(model.MODE_FLAP1, tpl.xi)
        tpl.phi_f2 = model.poly_mode(model.MODE_FLAP2, tpl.xi)
        tpl.phi_e1 = model.poly_mode(model.MODE_EDGE1, tpl.xi)
        tpl.prebend = cfg.prebend_tip_m * tpl.xi ** 2
        tpl.foils = offsets / tpl.chord[:, None, None]
        tpl.foils[..., 0] *= -1
        tpl.template_identity = cfg.healthy_template_sha256

    def blade(self, psi_deg, pitch_deg, flap, edge, flap2=0.0):
        vertices, axis = super().blade(psi_deg, pitch_deg, flap, edge, flap2)
        # The bundled model adds prebend along n_b. The fixed design rotates
        # that displacement with pitch, without changing elastic shortening.
        psi, cone, pitch = map(math.radians, (psi_deg, self.cfg.cone_deg, pitch_deg))
        radial = math.cos(psi) * self.e_up + math.sin(psi) * self.e_lat
        e_rot = self.cfg.spin * (-math.sin(psi) * self.e_up + math.cos(psi) * self.e_lat)
        n_b = -math.sin(cone) * radial + math.cos(cone) * self.n
        tk_p = -math.sin(pitch) * e_rot + math.cos(pitch) * n_b
        shift = self.tpl.prebend[:, None] * (tk_p - n_b)
        return vertices + shift[:, None, :], axis + shift


def require_analytic_atlas(rotor):
    if getattr(rotor.cfg, 'healthy_template', None) is not None:
        raise ValueError('Texture and RGB evidence atlases require analytic sections and cannot be used with healthy_template')


def _section_arcs(rotor):
    tpl, N, S = rotor.tpl, rotor.cfg.n_ring, rotor.cfg.n_sections
    pts = tpl.foils * tpl.chord[:, None, None]
    closed = np.concatenate([pts, pts[:, :1]], axis=1)
    cumulative = np.concatenate([np.zeros((S, 1)),
        np.cumsum(np.linalg.norm(np.diff(closed, axis=1), axis=-1), axis=1)], axis=1)
    return cumulative[:, -1], cumulative[:, :N] / cumulative[:, -1, None]


def validate_mappo_atlas(rotor, atlas):
    """Bind the MAPPO atlas to the section coordinates used for display."""
    fields = ('radii_m', 'perimeter_m', 'tau_le')
    if not isinstance(rotor, DesignRotor) and not any(key in atlas for key in fields):
        return  # Analytic scenes may carry only the span and resolution.
    perimeter, tau = _section_arcs(rotor)
    for key, values in zip(fields, (rotor.tpl.r, perimeter, tau[:, rotor.cfg.n_ring // 2])):
        actual = atlas.get(key)
        if (not isinstance(actual, list) or any(type(x) not in (int, float) for x in actual)
                or not np.array_equal(actual, values)):
            raise ValueError('MAPPO atlas does not match reconstruction sections: ' + key)


def corner_uv(rotor, faces):
    """Blender loop coordinates with a closed trailing edge and a constant tip cap."""
    tpl, N, S = rotor.tpl, rotor.cfg.n_ring, rotor.cfg.n_sections
    _, tau = _section_arcs(rotor)
    v = 1 - (tpl.r-tpl.r[0]) / (tpl.r[-1]-tpl.r[0])
    u = tau.reshape(-1)[faces]
    rows = np.repeat(v[:, None], N, axis=1).reshape(-1)[faces]
    j = faces % N
    side = (np.arange(len(faces)) < (S-1)*N*2)[:, None]
    seam = (j == N-1).any(axis=1, keepdims=True) & (j == 0)
    u = np.where(seam & side, 1., u)
    u = np.where(side, u, u[:, :1])
    return np.stack([u, rows], axis=-1).astype(np.float32)
