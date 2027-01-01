import json
from pathlib import Path
import sys

import pytest

from scripts.analysis import compare_static_dynamic as compare
from wfrl import paths


def test_comparison_default_runs_directory():
    assert compare.RUNS_DIR == paths.RUNS


@pytest.mark.parametrize("requested,expected", [
    ("nested/compare.png", "nested/compare.png"), ("compare", "compare.png"),
    ("compare_v0.3", "compare_v0.3.png"), ("nested/compare.svg", "nested/compare.svg"),
])
def test_comparison_output(tmp_path, monkeypatch, capsys, requested, expected):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib.figure import Figure

    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(matplotlib.rcParams, "savefig.format", "png")
    monkeypatch.setattr(Figure, "tight_layout", lambda self: None)
    monkeypatch.setattr(Figure, "savefig", lambda self, path, **kw: Path(path).touch())
    for backend in ("Floris", "Fastfarm"):
        config = dict(seed=1, iters=1, env_id=f"Dec_Turb3_Row1_{backend}", recurrent=False)
        data = dict(hist=dict(cfg=config, reward=[1], power_mw=[2], explained_var=[0]))
        Path(backend).write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["compare", "--static", "Floris", "--dynamic", "Fastfarm",
                                      "--out", requested])
    compare.main()
    assert Path(expected).is_file()
    assert f"对比图 -> {expected}\n" in capsys.readouterr().out
    assert not Path("runs").exists()
