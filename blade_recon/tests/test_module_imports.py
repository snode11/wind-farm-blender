"""Every module loads both from inside this folder and as blade_recon.<name>."""
from pathlib import Path
import subprocess
import sys

import pytest

FOLDER = Path(__file__).resolve().parents[1]
NEEDS_BLENDER = {'blender_export_cameras', 'blender_view'}
MODULES = sorted(path.stem for path in FOLDER.glob('*.py')
                 if path.stem not in NEEDS_BLENDER and not path.stem.startswith('test_'))
# Each module is imported into an emptied module table, so none can rely on an
# earlier one. The other form's names must stay unloaded: a mixed import would
# give two unrelated copies of the same class.
PROBE = '''
import importlib, sys
prefix, modules = sys.argv[1], sys.argv[2:]
for name in modules:
    for loaded in [m for m in sys.modules if m.split('.')[0] in ('blade_recon', *modules)]:
        del sys.modules[loaded]
    importlib.import_module(prefix + name)
    mixed = [m for m in modules if ('' if prefix else 'blade_recon.') + m in sys.modules]
    assert not mixed, (name, mixed)
print(len(modules))
'''


@pytest.mark.parametrize('root, prefix', [(FOLDER, ''), (FOLDER.parent, 'blade_recon.')])
def test_every_module_imports_on_its_own(root, prefix, tmp_path):
    paths = [str(root), *(p for p in sys.path if p and Path(p).resolve() not in (FOLDER, FOLDER.parent))]
    code = f'import sys; sys.path[:0] = {paths!r}\n' + PROBE
    result = subprocess.run([sys.executable, '-c', code, prefix, *MODULES], cwd=tmp_path,
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [str(len(MODULES))]
