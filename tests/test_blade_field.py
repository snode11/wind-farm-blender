import numpy as np
import pytest

from scripts.analysis.export_blade_field import centerline_curvature
from scripts.experiments.benchmark_beamdyn import CANDIDATES, material_stations, prepare, project_sections
from scripts.experiments.yaw_fatigue_case import yaw_commands


def test_curvature_uses_physical_span_and_is_invariant_to_rigid_translation():
    u = np.linspace(0., 1., 61)**1.3
    radius = 18.
    angle = .4 * u
    line = np.stack((radius*np.cos(angle), radius*np.sin(angle), np.zeros_like(angle)), axis=-1)
    transformed = np.stack((line, line + [9., 2., -5.]))
    curvature = centerline_curvature(transformed, u * radius * .4)
    assert np.allclose(curvature[0], curvature[1], atol=1.e-10, rtol=0.)
    inward = -line/radius**2
    assert np.allclose(curvature[0, 2:-2], inward[2:-2], atol=1.e-6, rtol=0.)
    assert np.allclose(centerline_curvature(np.outer(u, [1., 2., 4.]), u), 0., atol=1.e-10)


def test_curvature_rejects_duplicate_stations_and_zero_tangents():
    with pytest.raises(ValueError, match="ordered"):
        centerline_curvature(np.zeros((3, 3)), [0., 1., 1.])
    with pytest.raises(ValueError, match="degenerate"):
        centerline_curvature(np.zeros((3, 3)), [0., 1., 2.])


def test_yaw_schedule_matches_exchange_boundaries_and_mechanical_rate():
    requested = [dict(start_s=0, yaw_deg=[0, 0]), dict(start_s=6, yaw_deg=[0, 2]),
                 dict(start_s=15, yaw_deg=[0, 0])]
    history = np.array(list(yaw_commands([0, 0], 7, requested, .3)))
    assert np.allclose(history[:, 1], [0., 0., .9, 1.8, 2., 1.1, .2])
    assert np.all(history[:, 0] == 0.)
    with pytest.raises(ValueError, match="boundary"):
        list(yaw_commands([0, 0], 7, [dict(start_s=1, yaw_deg=[0, 1])]))


def test_projected_sectional_properties_preserve_both_ends_and_span_integral():
    span = np.linspace(0, 1, 19)**1.2
    matrix = np.array([np.diag((1. + x*x) * np.arange(1., 7.)) for x in span])
    data = dict(span=span, K=matrix, M=matrix * .5)
    chosen = material_stations(data, {0, 1, 9, len(span)-1}, 8)
    assert len(set(chosen)) == 8 and {0, 1, 9, 18}.issubset(chosen)
    fit = project_sections(data, chosen)
    for key in ("K", "M"):
        assert np.array_equal(fit[key][[0, -1]], data[key][[0, -1]])
        def integral(stations, values):
            return np.sum(np.diff(stations)[:,None,None] * (values[1:] + values[:-1]) / 2., axis=0)
        assert np.allclose(integral(fit["span"], fit[key]), integral(span, data[key]))
        assert np.linalg.eigvalsh(fit[key]).min() > 0.


@pytest.mark.parametrize("preset, step", [("span24", 1/460), ("span24_520", 1/520)])
def test_reduced_deck_preserves_each_gauge_radius_and_the_native_section_file(tmp_path, preset, step):
    from wfcrl.simul_utils import FASTInputFile
    from wfcrl.fastfarm_physics import BEAMDYN_FILES, BEAMDYN_NODES, BEAMDYN_BLADE_SHA256
    from wfrl.inflow import file_sha256

    farm, _ = prepare(tmp_path / "case", CANDIDATES[preset], 60, 3, 8.)
    assets = farm.parent.parent / "5MW_Baseline"
    original = assets / BEAMDYN_FILES[1]
    assert file_sha256(original) == BEAMDYN_BLADE_SHA256
    span = FASTInputFile(str(original))["BeamProperties"]["span"]
    for i in (1, 2, 3):
        fst = FASTInputFile(str(farm.with_name(f"FFTest_WT{i}.fst")))
        assert fst["DT"] == step
        for b in (1, 2, 3):
            geometry = (farm.parent / fst[f"BDBldFile({b})"].strip('"')).resolve()
            beam = FASTInputFile(str(geometry))
            reduced = FASTInputFile(str(geometry.parent / beam["BldFile"].strip('"')))
            assert reduced["station_total"] == 24
            measured = reduced["BeamProperties"]["span"][np.asarray(beam["OutNd"]) - 1]
            np.testing.assert_array_equal(measured, span[np.asarray(BEAMDYN_NODES) - 1])
