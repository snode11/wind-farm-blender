import json

import numpy as np
import pytest

from wfrl import inflow


def test_turbulence_directory_precedence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("WFRL_TURBULENCE_DIR", raising=False)
    assert inflow.turbulence_dir() == inflow.DEFAULT_TURBULENCE_DIR
    monkeypatch.setenv("WFRL_TURBULENCE_DIR", "shared")
    assert inflow.turbulence_dir() == tmp_path / "shared"
    assert inflow.turbulence_dir("selected") == tmp_path / "selected"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("ti", "seed", "expected_ti"), [
    ("b", -(2**31), "B"),
    (np.float32(8.25), 2**31 - 1, 8.25),
])
def test_lookup_key_keeps_iec_classes_and_numeric_ti_distinct(ti, seed, expected_ti):
    key = inflow.turbulence_key(np.float64(7.5), ti, np.int64(seed))
    assert key == (7.5, expected_ti, seed)
    assert json.loads(json.dumps(key)) == list(key)


def test_catalog_entries_can_be_listed_without_loading_a_bts(tmp_path):
    catalog = {"schema": inflow.MANIFEST_SCHEMA, "boxes": []}
    assert inflow.load_turbulence_manifest(tmp_path) == catalog
    assert not (tmp_path / "manifest.json").exists()
    name = "ts_u7p5_iecB_s-2"
    catalog["boxes"].append({
        "name": name, "file": name + ".bts", "wind_speed_mps": 7.5, "ti": "B",
        "seed": -2, "sha256": "ab" * 32, "size_bytes": 100,
    })
    (tmp_path / "manifest.json").write_text(json.dumps(catalog), encoding="utf-8")
    assert inflow.load_turbulence_manifest(tmp_path) == catalog


@pytest.mark.parametrize("size", [0, -1, True, 1.5])
def test_catalog_rejects_nonpositive_or_noninteger_byte_counts(tmp_path, size):
    name = "ts_u8_ti5_s0"
    entry = dict(name=name, file=name + ".bts", wind_speed_mps=8, ti=5, seed=0,
                 sha256="0" * 64, size_bytes=size)
    (tmp_path / "manifest.json").write_text(
        json.dumps({"schema": inflow.MANIFEST_SCHEMA, "boxes": [entry]}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="文件大小"):
        inflow.load_turbulence_manifest(tmp_path)
