"""Host checks for native MAPPO playback inputs and action keys."""
import json

import numpy as np
import pytest

from scripts.reconstruction import update_split_reconstruction_scene as scene


def test_bundled_states_use_solver_identity_and_six_frame_holds(tmp_path):
    sequence = scene.load_sequence(scene.MANIFEST.with_name("recon.json"))
    manifest = json.loads(scene.MANIFEST.read_bytes())
    assert sequence.source_sha256 == manifest["source_hashes"]["reconstruction/recon.json"]["sha256"]
    assert sequence.states.shape == (601, 13)
    assert [f["frame"] for f in sequence.frames if not f["reconstruction_valid"]] == []
    assert sequence.rotor.cfg.healthy_template
    assert [cam["name"] for cam in sequence.cameras] == ["T1Down", "NacelleT1", "RoofUp"]
    assert [scene.timing_for_frame(f).index for f in scene.CHECK_FRAMES] == [0, 0, 1, 17, 150, 600]
    assert np.array_equal(scene.TIMELINE, np.arange(1, 3602, 6))
    assert sequence.geometry(600)[0].shape == (3, 40, 32, 3)
    wrong = tmp_path / "recon.json"
    wrong.write_bytes(b"{}")
    with pytest.raises(ValueError, match="source"):
        scene.load_sequence(wrong)


def test_adjacent_evidence_tip_and_sparse_colour_keys():
    observed = np.array([[[1, 0, 1]], [[1, 1, 1]], [[0, 1, 0]], [[0, 1, 0]]], bool)
    bands = scene.band_observed(observed)
    assert bands[:, 0].tolist() == [[0, 0, 1], [1, 1, 1], [0, 0, 0], [0, 0, 0]]
    assert observed[0, 0, 0]
    frames, rgb = scene.colour_keys(bands[:, 0, 0])
    assert frames.tolist() == [1, 7, 13]
    assert rgb.tolist() == [[1., .55, .10], [.15, .75, .25], [1., .55, .10]]
    assert scene.colour_keys(bands[:, 0, -1])[0].tolist() == [1, 13]
    for constant in (True, False):
        assert scene.colour_keys(np.full(601, constant)) is None


def test_output_guard_and_compression(tmp_path):
    source = tmp_path / "copy.blend"
    output = tmp_path / "new.blend"
    source.write_bytes(b"BLENDER17-01v0502")
    assert not scene.compressed(source)
    scene.check_output(source, output)
    with pytest.raises(FileExistsError):
        scene.check_output(source, source)
    for header in (b"\x1f\x8b", b"\x28\xb5\x2f\xfd"):
        output.write_bytes(header)
        assert scene.compressed(output)
        with pytest.raises(FileExistsError):
            scene.check_output(source, output)
    dangling = tmp_path / "link.blend"
    dangling.symlink_to(tmp_path / "missing")
    with pytest.raises(FileExistsError):
        scene.check_output(source, dangling)


@pytest.mark.parametrize("failure", ["save", "reopen", "inventory", "geometry", "collision", None])
def test_scene_publication_after_sibling_reopen(tmp_path, monkeypatch, failure):
    from pathlib import Path
    from types import SimpleNamespace as NS
    import sys

    source, output = tmp_path / "input.blend", tmp_path / "final.blend"
    source.write_text("BLENDER input", encoding="utf-8")
    other = tmp_path / ".other.blend"
    other.touch()
    events = []

    def save(filepath, **kwargs):
        staged = Path(filepath)
        assert staged.parent == output.parent and staged.suffix == ".blend"
        assert staged not in (output, source, other)
        staged.write_text("BLENDER staged", encoding="utf-8")
        events.append(staged)
        return {"CANCELLED" if failure == "save" else "FINISHED"}

    def reopen(filepath, **kwargs):
        assert Path(filepath) == events[0] and not output.exists()
        events.append("reopen")
        return {"CANCELLED" if failure == "reopen" else "FINISHED"}

    def validate(bpy, seq):
        assert events[1:] == ["reopen"] and not output.exists()
        events.append("geometry")
        if failure == "geometry":
            raise ValueError("bad geometry")
        if failure == "collision":
            output.write_text("other owner", encoding="utf-8")

    bpy = NS(data=NS(filepath=str(source), materials=[]),
             ops=NS(wm=NS(save_as_mainfile=save, open_mainfile=reopen)))
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    monkeypatch.setattr(sys, "argv", ["blender", "--", "--recon", "stub", "--output", str(output)])
    monkeypatch.setattr(scene, "load_sequence", lambda path: NS(source_sha256="fixture"))
    monkeypatch.setattr(scene, "update", lambda *args: None)
    monkeypatch.setattr(scene, "inventory", lambda data: bool(events) and failure == "inventory")
    monkeypatch.setattr(scene, "validate", validate)
    if failure:
        error = {"save": RuntimeError, "reopen": RuntimeError, "collision": FileExistsError}
        with pytest.raises(error.get(failure, ValueError)):
            scene.main()
    else:
        scene.main()
        assert events[1:] == ["reopen", "geometry"]
    if failure == "collision":
        assert output.read_text(encoding="utf-8") == "other owner"
    expected = {source, other}
    if failure in (None, "collision"):
        expected.add(output)
    assert set(tmp_path.iterdir()) == expected
