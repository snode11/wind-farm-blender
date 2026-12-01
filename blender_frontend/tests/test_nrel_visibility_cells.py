import pytest

from wfrl_blender.nrel_defects.defect_visibility import cell_area, clip_polygon, union_cells


def test_polygon_clipping_keeps_half_pixel_boundaries_and_subpixel_width():
    bounds = (-.5, -.5, 1.5, 1.5)
    strip = [(-.75, -1.), (-.25, -1.), (-.25, 2.), (-.75, 2.)]
    expected = {(-.5, -.5), (-.25, -.5), (-.25, 1.5), (-.5, 1.5)}
    assert set(clip_polygon(strip, bounds)) == expected
    assert set(clip_polygon(strip[::-1], bounds)) == expected
    assert clip_polygon([(2., 0.), (3., 0.), (2., 1.)], bounds) == []


def test_intersecting_diagonals_produce_the_union_without_counting_overlap_twice():
    rising = [(0., 0.), (2., 0.), (2., 2.)]
    falling = [(0., 0.), (2., 0.), (0., 2.)]
    separate = [(0., 3.), (1., 3.), (0., 4.)]
    # The first two triangles have area 2 each and overlap in a triangle of area 1.
    cells = union_cells([rising, falling, rising[::-1], separate])
    assert sum(cell_area(cell) for cell in cells) == pytest.approx(2 + 2 - 1 + .5)
    for x, count, expected_height in ((.25, 2, 2.5), (.75, 2, 1.5), (1.5, 1, 1.5), (2.5, 0, 0.)):
        spans = sorted((lm * x + lb, um * x + ub)
                       for x0, x1, lm, lb, um, ub in cells if x0 < x < x1)
        assert len(spans) == count
        assert all(hi <= next_lo for (_, hi), (next_lo, _) in zip(spans, spans[1:]))
        assert sum(hi - lo for lo, hi in spans) == pytest.approx(expected_height)


def test_cell_area_integrates_both_sloped_edges():
    # At x=2 and x=4 the upper and lower lines are 3 and 7 units apart.
    assert cell_area((2., 4., -1., 1., 1., 0.)) == pytest.approx(2 * (3 + 7) / 2)
    assert union_cells([[], [(0., 0.), (1., 1.)]]) == []
