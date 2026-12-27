import numpy as np
import pytest

from paint_bands import UNKNOWN, extract_paint_bands


def blade():
    """Pixel-integrated red coverage on a slanted white blade."""
    y, x = np.indices((100, 80))
    edges = np.array([10.2, 19.8, 29.5, 41.1, 52.9, 64.4])
    coverage = np.zeros_like(y, float)
    for lo, hi in edges.reshape(3, 2):
        coverage += np.clip(np.minimum(y+.5, hi+.12*x) - np.maximum(y-.5, lo+.12*x), 0, 1)
    mask = (x >= 10) & (x < 70) & (y >= 4)
    rgb = np.rint([210, 210, 210] + coverage[..., None]*[0, -200, -200]).astype(np.uint8)
    rgb[~mask] = 0
    return rgb, mask, edges


@pytest.mark.parametrize('inward', ['+y', '-y', '+x', '-x'])
def test_pixel_centres_and_normals(inward):
    rgb, mask, edges = blade()
    if inward[0] == '-':
        rgb, mask = rgb[::-1], mask[::-1]
    if inward[1] == 'x':
        rgb, mask = rgb.swapaxes(0, 1), mask.T
    e = extract_paint_bands(rgb, mask, inward=inward)
    assert set(e.boundary) == set(range(1, 7))
    x, y = e.point.T if inward[1] == 'y' else e.point.T[::-1]
    nx, ny = e.normal.T if inward[1] == 'y' else e.normal.T[::-1]
    if inward[0] == '-':
        y, ny = 99-y, -ny
    assert np.all(np.bincount(e.boundary)[1:] >= 55)
    assert np.max(abs(y-.12*x-edges[e.boundary-1])) <= .5
    np.testing.assert_allclose(np.hypot(nx, ny), 1)
    assert np.all((ny-.12*nx)*(-1)**(e.boundary-1) > .98)


def test_clipped_tip_does_not_shift_ids():
    rgb, mask, _ = blade()
    e = extract_paint_bands(rgb[19:], mask[19:])
    assert set(e.boundary) == {2, 3, 4, 5, 6}
    e = extract_paint_bands(rgb[28:], mask[28:])
    assert len(e.point) and np.all(e.boundary == UNKNOWN)


def test_unknown_and_mask_holes_do_not_supply_edges():
    rgb, mask, _ = blade()
    unknown = np.zeros_like(mask)
    unknown[:, 20:32] = True
    mask[:, 40:48] = False
    e = extract_paint_bands(rgb, mask, unknown)
    x, y = e.point.round().astype(int).T
    assert len(x) and np.all(mask[y, x] & ~unknown[y, x])
    unknown[26:51] = True
    e = extract_paint_bands(rgb, mask, unknown)
    assert len(e.point) and np.all(e.boundary == UNKNOWN)
    assert not len(extract_paint_bands(rgb, mask, np.ones_like(mask)).point)


def test_orange_cable_sensor_and_absent_paint():
    rgb, mask, _ = blade()
    rgb[mask] = 110
    assert extract_paint_bands(rgb, mask).point.shape == (0, 2)
    rgb[20:25] = [255, 95, 0]
    rgb[37:41] = [130, 65, 20]
    y, x = np.indices(mask.shape)
    rgb[(y-10)**2 + (x-40)**2 <= 64] = [115, 55, 18]
    assert not len(extract_paint_bands(rgb, mask).point)
    rgb, mask, _ = blade()
    rgb[:19] = [118, 55, 18]
    e = extract_paint_bands(rgb, mask)
    assert 1 not in e.boundary and 2 in e.boundary
    assert np.all(e.point[:, 1] > 19)


def test_ambiguous_extra_stripe_and_missing_mask():
    rgb, mask, _ = blade()
    rgb[80:87] = [180, 6, 8]
    e = extract_paint_bands(rgb, mask)
    assert len(e.point) and np.all(e.boundary == UNKNOWN)
    assert not len(extract_paint_bands(rgb, np.zeros_like(mask)).point)
