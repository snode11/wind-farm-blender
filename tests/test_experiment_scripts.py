import json
from pathlib import Path
import runpy
import sys

import numpy as np
import pytest

from scripts.experiments import calib_blade_flex as calib


@pytest.fixture
def case(tmp_path, monkeypatch):
    farm = tmp_path / "__simul__/fastfarm/FastFarm__fixture_3T/FarmInputs"
    farm.mkdir(parents=True)
    monkeypatch.setattr(calib.paths, "ROOT", str(tmp_path))
    monkeypatch.setattr(calib, "OUT_DIR", str(tmp_path / "results/runs/blade_flex"))
    return farm


def test_reuse_empty_case_reports_missing_outputs(case):
    with pytest.raises(SystemExit, match=r"没有 \.out 文件"):
        calib.reuse()


@pytest.mark.parametrize("existing", [False, True])
def test_reuse_reads_all_turbines_and_publishes_report(case, existing):
    output = Path(calib.OUT_DIR)
    if existing:
        output.mkdir(parents=True)
    header = "Time GenPwr RootMyc1 RootMyc2 RootMyc3 RootMxc1 RootMxc2 RootMxc3\n"
    powers = [3000, 2000, 1000]
    loads = []
    for i, power in enumerate(powers, 1):
        row = [i, 2*i, 3*i, -4*i, -5*i, -6*i]
        loads.append(row)
        text = header + "(s) (kW) (kNm) (kNm) (kNm) (kNm) (kNm) (kNm)\n"
        text += " ".join(map(str, [0, power, *row])) + "\n"
        (case / f"Case.T{i}.out").write_text(text, encoding="ascii")
    calib.reuse()
    result = json.loads((output / "calib.json").read_text(encoding="utf-8"))
    power = np.mean(powers) / calib.WIND_SPEED**3
    load = np.mean(np.abs(loads)) * 1e3 / 1e7
    assert result["reward_terms"] == pytest.approx(
        dict(power=power, load=load, load_coef_equal_weight=power/load))


def test_multicontrol_probe_packs_both_observations(monkeypatch, capsys):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    probe = runpy.run_module("scripts.experiments.probe_multictrl")
    assert probe["main"]() == 0
    assert capsys.readouterr().out.rstrip().endswith("MULTICTRL_OK")
