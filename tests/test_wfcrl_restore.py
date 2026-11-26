import hashlib
import io
import tarfile

import pytest

from scripts import restore_wfcrl


def test_dependency_restore_validates_both_packages_and_preserves_local_files(tmp_path, monkeypatch):
    base = tmp_path / 'base.tar.gz'
    with tarfile.open(base, 'w:gz') as archive:
        member = tarfile.TarInfo('wfcrl-env/wfcrl/interface.py')
        member.size = 4
        archive.addfile(member, io.BytesIO(b'base'))
    dest = tmp_path / 'dependency'
    with pytest.raises(ValueError, match='SHA-256'):
        restore_wfcrl.restore(base, dest)
    assert not dest.exists()
    monkeypatch.setattr(restore_wfcrl, 'BASE_SHA256', hashlib.sha256(base.read_bytes()).hexdigest())
    with monkeypatch.context() as patch:
        patch.setattr(restore_wfcrl, 'WORKSPACE_SHA256', 'incorrect')
        with pytest.raises(ValueError, match='SHA-256'):
            restore_wfcrl.restore(base, dest)
    assert not dest.exists()
    restore_wfcrl.restore(base, dest)
    interface = dest / 'wfcrl/interface.py'
    assert b'def enable_live_wind(' in interface.read_bytes()
    assert (dest / 'wfcrl/simulators/fastfarm/inputs/template/BeamDyn_compact24.json').is_file()
    extra = dest / 'local-build'
    extra.write_bytes(b'user file')
    restore_wfcrl.restore(base, dest)
    interface.write_bytes(b'local edits')
    with pytest.raises(ValueError, match='wfcrl/interface.py'):
        restore_wfcrl.restore(base, dest)
    assert interface.read_bytes() == b'local edits' and extra.read_bytes() == b'user file'
    nested = tmp_path / 'new' / 'parent' / 'dependency'
    restore_wfcrl.restore(base, nested)
    assert (nested / 'wfcrl/interface.py').is_file()
