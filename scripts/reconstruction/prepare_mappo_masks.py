#!/usr/bin/env python3
"""Build masks from calibrated two- or three-camera MAPPO RGB frames.

Blades enter these views from outside the image. Isolated regions are replay
annotations or noise. Only original foreground pixels can anchor a group.
"""
import argparse
import json
from pathlib import Path
import sys
import tempfile

import cv2
import numpy as np

if __package__:
    from .solve_mappo_two_camera import camera_names
else:
    from solve_mappo_two_camera import camera_names
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from wfrl.camera_video.publication import commit_exclusive


def keep_edge_connected(mask):
    """Group nearby fragments with 5 px dilation, retaining original pixels only."""
    dilated = cv2.dilate(mask, np.ones((11, 11), np.uint8))
    count, labels = cv2.connectedComponents(dilated, connectivity=8)
    keep = np.zeros(count, bool)
    for edge in (0, -1):
        keep[labels[edge, mask[edge] != 0]] = True
        keep[labels[mask[:, edge] != 0, edge]] = True
    return np.where(keep[labels], mask, 0)


def segment(image, background=None):
    """Use the RoofUp sky rule when there is no temporal background."""
    b, g, r = cv2.split(image)
    if background is None:
        foreground = b.astype(np.int16) - r < 13
    else:
        brightest = image.max(axis=2)
        neutral = (brightest - image.min(axis=2) < 10) & (brightest > 25)
        red = (r > 45) & (r > 1.4 * g) & (r > 1.4 * b)
        difference = cv2.absdiff(image, background).max(axis=2)
        foreground = (neutral | red) & (difference > 18)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(foreground.astype(np.uint8), connectivity=8)
    keep = stats[:, cv2.CC_STAT_AREA] > 100
    keep[0] = False
    return keep_edge_connected(keep[labels].astype(np.uint8) * 255)


def read_rgb(path):
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None or image.shape != (540, 960, 3):
        raise ValueError(f"Expected a 960x540 RGB image at {path}")
    return image


def prepare_masks(capture):
    source = Path(capture) / "input"
    output = source / "masks"
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Mask output already exists: {output}")
    cal = json.loads((source / "calibration.json").read_text(encoding="utf-8"))
    names = camera_names(cal)
    frames = [row["frame"] for row in cal["frames"]]
    if frames != sorted(set(frames)) or frames[0] < 0:
        raise ValueError("Expected increasing, nonnegative frame numbers")
    if any((c["W"], c["H"]) != (960, 540) for row in cal["frames"] for c in row["cameras"]):
        raise ValueError("MAPPO mask rules require 960x540 calibration")
    samples = [frame for frame in frames if frame % 10 == 0]
    if not samples:
        raise ValueError("Missing temporal background frames (frame number divisible by 10)")
    with tempfile.TemporaryDirectory(prefix=".masks-", dir=source) as directory:
        staged = Path(directory)
        for name in names:
            target = staged / name
            target.mkdir()
            background = None
            if name != "RoofUp":
                stack = np.stack([read_rgb(source / name / f"{k:06d}.png") for k in samples])
                background = np.median(stack, axis=0, overwrite_input=True).astype(np.uint8)
                del stack
            for k in frames:
                filename = f"{k:06d}.png"
                mask = segment(read_rgb(source / name / filename), background)
                if not cv2.imwrite(str(target / filename), mask):
                    raise OSError(f"Cannot write mask: {target / filename}")
            print(f"{name}: {len(frames)} masks", flush=True)
        commit_exclusive(staged, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Capture directory containing input/")
    cv2.setNumThreads(2)
    prepare_masks(parser.parse_args().source)
