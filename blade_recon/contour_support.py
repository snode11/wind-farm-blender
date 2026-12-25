"""Explicit independent RGB unknown regions; no geometry or truth discovery."""
import hashlib
import json
from pathlib import Path
import cv2
import numpy as np


def _resource_path(root, declared):
    if not isinstance(declared, str) or not declared or Path(declared).is_absolute():
        raise ValueError('unknown contour resource requires a relative bundle path')
    path = (root / declared).resolve()
    if not path.is_relative_to(root):
        raise ValueError('unknown contour resource path escapes the bundle')
    return path


class UnknownContours:
    def __init__(self, root, bundle):
        self.masks = {}
        self.records = []
        declared = bundle.manifest.get('annotations')
        if not declared:
            return
        root = Path(root).resolve()
        path = _resource_path(root, declared)
        audited = next((a for a in bundle.access_log if a['role'] == 'human_2D_annotations'
                        and _resource_path(root, a.get('resolved_path', a['path'])) == path), None)
        if audited is None:
            raise ValueError('unknown contour annotations missing from the audited inputs')
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != audited['sha256']:
            raise ValueError('unknown contour annotations changed after validated loading')
        ann = json.loads(content)
        frames = {f['frame']: f for f in bundle.manifest['frames']}
        rgb_hashes = {
            (a.get('frame'), a.get('camera'), _resource_path(root, a.get('resolved_path', a['path']))): a['sha256']
            for a in bundle.access_log if a['role'] == 'RGB'}
        required = {'kind','frame','t','camera','polygon_xy','source_rgb','source_rgb_sha256','reason'}
        for region in ann.get('regions', []):
            if region.get('kind') != 'unknown_contour':
                continue
            if not required <= region.keys():
                raise ValueError('unknown contour region requires identity, polygon and source RGB hash')
            frame = region['frame']
            if frame not in frames:
                continue  # selected source identities retain original frame references
            row = frames[frame]
            cameras = {c['name']: c for c in row['cameras']}
            if region['camera'] not in cameras or not np.isclose(region['t'], row['t'], atol=1e-9, rtol=0):
                raise ValueError('unknown contour frame/time/camera mismatch')
            cam = cameras[region['camera']]
            rgb_path = _resource_path(root, cam['rgb'])
            digest = rgb_hashes.get((frame, cam['name'], rgb_path), rgb_hashes.get((None, None, rgb_path)))
            if (_resource_path(root, region['source_rgb']) != rgb_path or
                    digest is None or region['source_rgb_sha256'] != digest):
                raise ValueError('unknown contour source RGB identity/hash mismatch')
            points = np.asarray(region['polygon_xy'], dtype=float)
            if (points.ndim != 2 or points.shape[1] != 2 or len(points) < 3
                    or not np.isfinite(points).all() or not (points >= 0).all()
                    or (points[:,0] > cam['W']-1).any() or (points[:,1] > cam['H']-1).any()):
                raise ValueError('unknown contour polygon must stay in original pixels')
            key = (frame, region['camera'])
            mask = self.masks.setdefault(key, np.ones((cam['H'],cam['W']), np.uint8))
            cv2.fillPoly(mask, [np.rint(points).astype(np.int32)], 0)
            self.records.append({k: region[k] for k in required})

    def known(self, frame, camera, shape):
        mask = self.masks.get((frame,camera))
        if mask is None:
            return np.ones(shape, bool)
        if mask.shape != shape:
            raise ValueError('unknown contour calibration size mismatch')
        return mask.astype(bool)
