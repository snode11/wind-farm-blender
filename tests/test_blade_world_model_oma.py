"""Physical frequency, order tracking, three-blade phasing and full-run entry contract."""

from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from scripts.analysis.blade_world_model import oma


@pytest.mark.parametrize("fs", [20, 40])
def test_known_poles_shapes_and_damping_in_crossing(fs):
    t, az, y, labels, f, zeta, shapes, _ = oma.synthetic(461901, crossing=True, fs=fs)
    r = oma.analyse(t, az, y, labels, harmonics=oma.SYNTHETIC_ORDERS)
    modes = oma.match_truth(r, f, shapes, labels)
    assert all(m is not None and m["usable"] and m["mac"] > 0.97 for m in modes)
    np.testing.assert_allclose([m["fn_hz"] for m in modes], f, rtol=0.035)
    np.testing.assert_allclose([m["zeta"] for m in modes], zeta, atol=0.032)
    assert modes[1]["near_orders"] == [7]
    assert any(p["streak"] >= 3 for p in r["stabilization"])
    assert r["fdd"]["segments"] > 10
    edge = min(
        (m for m in r["candidates"] if m["fn_hz"]), key=lambda m: abs(m["fn_hz"] - f[1])
    )
    phase = edge["ssi_shape"]["cross_blade_phase_deg"]["N049_TDyr"]["B2-B1"]
    assert phase == pytest.approx(117, abs=6)


def test_angle_resampling_subtracts_chirped_harmonics_and_preserves_broadband():
    t, az, y, _, _, _, _, free = oma.synthetic(39, crossing=True)
    filtered, report = oma.order_tracking(t, az, y, oma.SYNTHETIC_ORDERS)
    assert report["rpm_p01_p99"][1] - report["rpm_p01_p99"][0] > 1
    for h in report["orders"]:
        assert np.max(np.array(h["after"]) / h["before"]) < 0.03
    assert np.linalg.norm(filtered - free) / np.linalg.norm(free) < 0.1
    with pytest.raises(ValueError, match="forward"):
        oma.order_tracking(t, np.zeros_like(az), y, (1,))


def test_unresolved_synchronous_line_is_flagged_even_if_ssi_is_stable():
    t, _, _, labels, f, _, phi, free = oma.synthetic(121219)
    az = (360 * f[1] / 7 * t) % 360
    x = free + 2 * np.cos(7 * np.deg2rad(az[:, None]) + np.arange(len(labels)))
    r = oma.analyse(t, az, x, labels, harmonics=(7,))
    mode = oma.match_truth(r, f, phi, labels)[1]
    assert not mode["usable"]
    assert "unresolved_rotor_harmonic" in mode["reasons"]


def test_pole_modulus_is_natural_frequency_and_imaginary_part_is_damped():
    fn, zeta = 1.08, 0.15
    lam = 2 * np.pi * fn * (-zeta + 1j * np.sqrt(1 - zeta**2))
    f, fd, z = oma.pole_properties(lam)
    assert f == pytest.approx(fn)
    assert z == pytest.approx(zeta)
    assert fd == pytest.approx(fn * np.sqrt(1 - zeta**2))
    assert (f - fd) / f > 0.01


def test_mbc_inverse_returns_blade_labels_and_phase_at_reference_azimuth():
    az = np.array([0.0, 41.0, 198.0])
    labels = ["B3tip", "B1tip", "B2tip"]
    indices = np.array([2, 0, 1])
    coeff = np.array([0.2 + 0.1j, 1 - 0.2j, -0.5 + 0.9j])
    angle = np.deg2rad(az[:, None] + indices * 120)
    rotating = coeff[0] + coeff[1] * np.cos(angle) + coeff[2] * np.sin(angle)
    fixed = oma.mbc_transform(rotating, az, labels)
    np.testing.assert_allclose(fixed, np.tile(coeff[indices], (3, 1)), atol=1e-12)
    shape = oma.shape_report(fixed[1], labels, True, az[1])
    v = np.array([complex(*shape["components_re_im"][name]) for name in labels])
    assert oma.mac(v, rotating[1]) == pytest.approx(1)
    with pytest.raises(ValueError, match="triplets"):
        oma.mbc_transform(rotating[:, :2], az, labels[:2])


def test_full_run_needs_confirmation_before_reading_inputs_or_writing(tmp_path):
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts/analysis/blade_world_model/operating_pilot.py"
    )
    destination = tmp_path / "native"
    cmd = [
        sys.executable,
        "-B",
        str(script),
        "--run",
        "--output-root",
        str(destination),
        "--openfast",
        str(tmp_path / "missing"),
    ]
    for flags, error in [
        ([], "--run requires --confirm-full-run"),
        (["--confirm"], "unrecognized arguments: --confirm"),
    ]:
        proc = subprocess.run(cmd + flags, text=True, capture_output=True)
        assert proc.returncode == 2
        assert error in proc.stderr
        assert not destination.exists()


@pytest.mark.parametrize(
    ("order", "refine"), [(5, 1), (11, 4), (13, 5), (15, 6), (17, 7)]
)
def test_rotating_damage_uses_one_independent_material_table_per_blade(order, refine):
    from scripts.analysis.blade_world_model import operating_pilot as pilot

    if not (pilot.ARCHIVE.is_file() and (pilot.WM / "material_case.py").is_file()):
        pytest.skip("archived native input data unavailable")
    from zipfile import ZipFile

    with ZipFile(pilot.ARCHIVE) as z:
        base = {
            k.removeprefix("fixed/case/"): z.read(k)
            for k in z.namelist()
            if k.startswith("fixed/case/") and not k.endswith("/")
        }

    def matrices(blob):
        text = blob.decode("latin1")
        header, table = text.split("DISTRIBUTED PROPERTIES", 1)
        values = [
            line.split("!")[0].split()
            for line in table.splitlines()[1:]
            if line.split("!")[0].strip()
        ]
        return header, [
            (
                float(values[i][0]),
                np.array(values[i + 1 : i + 7], float),
                np.array(values[i + 7 : i + 13], float),
            )
            for i in range(0, len(values), 13)
        ]

    header, healthy = matrices(base[pilot.MATERIAL])
    for b in (1, 2, 3):
        deck, selected = pilot.case_files(base, 271828183, f"b{b}_target_1", order, 720)
        assert len(selected) == 6
        for blade in (1, 2, 3):
            geo = deck[f"5MW_Baseline/beam_B{blade}.dat"].decode("latin1")
            fields = [line.split()[:2] for line in geo.splitlines()]
            assert [str(order), "order_elem"] in fields
            assert [str(refine), "refine"] in fields
            assert f'"material_B{blade}.dat"' in geo
            assert f'"../5MW_Baseline/beam_B{blade}.dat"' in deck[pilot.FST].decode(
                "latin1"
            )
            h, rows = matrices(deck[f"5MW_Baseline/material_B{blade}.dat"])
            assert h == header
            for (s0, k0, m0), (s, k, m) in zip(healthy, rows, strict=True):
                assert s == s0
                np.testing.assert_array_equal(m, m0)
                np.testing.assert_allclose(
                    k, k0 * (0.99 if s in selected and blade == b else 1), rtol=1e-15
                )


def test_order_tracking_precedes_antialias_decimation():
    t, az, y, labels, *_ = oma.synthetic(39, crossing=True, fs=40, seconds=120)
    # 50P lies above the 10 Hz analysis Nyquist frequency, but below the native one.
    y += 2 * np.cos(50 * np.deg2rad(az[:, None]))
    cleaned, tracking = oma.order_tracking(t, az, y, (7, 50))
    filtered = oma.signal.decimate(cleaned, 4, axis=0, ftype="fir", zero_phase=True)
    expected = oma.analyse(t[::4], az[::4], filtered, labels, harmonics=())
    result = oma.analyse(t, az, y, labels, harmonics=(7, 50), decimation=4)
    assert result["tracking"] == tracking
    assert result["fs_hz"] == pytest.approx(10)
    assert result["samples"] == len(t[::4])
    assert result["fdd"] == expected["fdd"]
    assert result["stabilization"] == expected["stabilization"]
    with pytest.raises(ValueError, match="Nyquist"):
        oma.analyse(t, az, y, labels, decimation=5)
    with pytest.raises(ValueError, match="positive integer"):
        oma.analyse(t, az, y, labels, decimation=1.5)


def test_decimated_wind_spectrum_keeps_physical_frequency():
    t = np.arange(2400) / 40
    wind = np.sin(2 * np.pi * 1.25 * t)

    class WindOutput:
        index = {"Wind1VelX": 0}

        def read(self, names):
            return wind[:, None]

    result = {
        "fs_hz": 10,
        "parameters": {"decimation": 4},
        "fdd": {"nperseg": 480},
        "candidates": [{"fn_hz": 1.25}],
    }
    oma.add_wind_spectrum(result, WindOutput(), slice(None))
    psd = result["candidates"][0]["hub_wind_psd"]
    assert psd["hz"][1] == pytest.approx(1.25)
    assert np.argmax(psd["m2_s2_per_hz"]) == 1
    assert psd["m2_s2_per_hz"][1] > 10
