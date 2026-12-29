"""Build a reproducible extension; verify staged ZIP, inventory and checksum before publication."""

from __future__ import annotations

import hashlib
import argparse
import importlib.util
import json
import math
import os
import re
from pathlib import Path
import shutil
import tempfile
import tomllib
from typing import NamedTuple
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

try:
    from scripts.blender.validate_frontend_package import verify_archive
except ModuleNotFoundError:
    from validate_frontend_package import verify_archive


ROOT = Path(__file__).resolve().parents[2]
PACKAGE_SOURCE = ROOT / "blender_frontend" / "wfrl_blender"
PROTOCOL_SOURCE = ROOT / "wfrl" / "blender_bridge" / "messages.py"
LIDAR_REPLAY_SOURCE = ROOT / "wfrl" / "lidar" / "replay.py"
LIDAR_EVIDENCE_SOURCE = ROOT / "wfrl" / "lidar" / "evidence.py"
RADAR_SOURCE = ROOT / 'wfrl' / 'radar_x100'
RADAR_MODULES = ('__init__.py', 'schema.py', 'ply.py', 'recording.py', 'simulation.py', 'sampling.py', 'installation.py', 'tracking.py', 'analysis.py', 'channel.py', 'acquisition.py', 'detection.py', 'clearance.py', 'calibration.py')
DIST = ROOT / "dist"
ZIP_TIMESTAMP = (2020, 1, 1, 0, 0, 0)
EXCLUDED_NAMES = {".DS_Store"}
EXCLUDED_PARTS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".git", "tests"}
EXCLUDED_SUFFIXES = (".pyc", ".pyo", ".log", ".tmp", ".swp", ".swo", "~")
RESEARCH_ONLY_PAYLOADS = ('split_surface_texture.py', 'assets/blade_recon_synth20/',
                          'assets/blade_recon_synth_tex/')
SAME_SOURCE_MAPPO_MANIFEST_SHA256 = 'd3002397dadf1e5351b9c9647add83f44b921a126dc800a97e1fc92897f71bde'


class BuildResult(NamedTuple):
    archive: Path
    checksum: Path
    inventory: Path
    sha256: str


class _PublicationRollbackError(RuntimeError):
    pass


def _check_outputs(paths, *, overwrite):
    for path in paths:
        if path.exists() or path.is_symlink():
            if not overwrite:
                raise FileExistsError(f'Output already exists: {path}; use --overwrite to replace it')
            if path.is_dir() and not path.is_symlink():
                raise IsADirectoryError(f'Output is a directory: {path}')


def _publish_outputs(staging, paths, *, overwrite):
    """Publish complete files; recover prior files if publication raises."""
    _check_outputs(paths, overwrite=overwrite)
    backups = {}
    if overwrite:
        backup_dir = staging / 'previous'
        backup_dir.mkdir()
        for path in paths:
            if path.exists() or path.is_symlink():
                backup = backup_dir / path.name
                os.link(path, backup, follow_symlinks=False)
                backups[path] = backup
    published = []
    try:
        # Each file is atomic; the archive is published after its sidecars.
        for path in (*paths[1:], paths[0]):
            source = staging / path.name
            source_stat = source.lstat()
            identity = (source_stat.st_dev, source_stat.st_ino)
            if overwrite:
                os.replace(source, path)
            else:
                os.link(source, path)
            published.append((path, identity))
    except BaseException:
        rollback_errors = []
        for path, identity in reversed(published):
            try:
                try:
                    current = path.lstat()
                except FileNotFoundError:
                    current = None
                if current is None or (current.st_dev, current.st_ino) != identity:
                    rollback_errors.append(f'Recovery conflict at {path}: published file was replaced or removed')
                    continue
                if path in backups:
                    os.replace(backups[path], path)
                else:
                    path.unlink()
            except OSError as error:
                rollback_errors.append(str(error))
        if rollback_errors:
            raise _PublicationRollbackError(
                f'Output recovery failed; retained staged files and backups at {staging}: '
                + '; '.join(rollback_errors))
        raise


def _payloads() -> list[tuple[str, bytes]]:
    payloads: list[tuple[str, bytes]] = []
    for path in PACKAGE_SOURCE.rglob("*"):
        relative = path.relative_to(PACKAGE_SOURCE)
        if (not path.is_file() or path.name in EXCLUDED_NAMES
                or any(part in EXCLUDED_PARTS for part in relative.parts)
                or path.name.endswith(EXCLUDED_SUFFIXES)
                or re.search(r"\.blend[0-9]+$", path.name, re.IGNORECASE)
                or relative.as_posix().startswith(RESEARCH_ONLY_PAYLOADS)):
            continue
        if relative.as_posix() in {"protocol.py", "build-info.json"} or relative.parts[:2] == ('_vendor', 'radar_x100'):
            continue
        payloads.append((relative.as_posix(), path.read_bytes()))
    payloads.append(("protocol.py", PROTOCOL_SOURCE.read_bytes()))
    payloads.extend(('_vendor/radar_x100/' + name, (RADAR_SOURCE / name).read_bytes()) for name in RADAR_MODULES)
    # The offline player must also work outside a source checkout. Bundle only
    # the dependency-free reader, never the simulator or training dependencies.
    payloads.extend([
        ("_vendor/__init__.py", b""),
        ("_vendor/lidar/__init__.py", b""),
        ("_vendor/lidar/replay.py", LIDAR_REPLAY_SOURCE.read_bytes()),
        ("_vendor/lidar/evidence.py", LIDAR_EVIDENCE_SOURCE.read_bytes()),
        ("_vendor/lidar/dual_beam_replay.py", (LIDAR_REPLAY_SOURCE.parent / 'dual_beam_replay.py').read_bytes()),
        ("_vendor/lidar/molas_cl.py", (LIDAR_REPLAY_SOURCE.parent / 'molas_cl.py').read_bytes()),
    ])
    return sorted(payloads)


def _dual_reader():
    # Load the stdlib-only canonical reader without simulator dependencies.
    spec = importlib.util.spec_from_file_location('dual_bundle_reader', LIDAR_REPLAY_SOURCE.parent / 'dual_beam_replay.py')
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    return reader


def _validate_farm_payloads(payloads):
    bundled = dict(payloads)
    manifest = json.loads(bundled['assets/mappo/manifest.json'])
    for name, expected in manifest['files'].items():
        if (Path(name).name != name
                or 'assets/mappo/' + name not in bundled
                or hashlib.sha256(bundled.get('assets/mappo/' + name, b'')).hexdigest() != expected):
            raise ValueError('Farm package integrity mismatch: ' + name)


def _validate_blade_response_payloads(payloads):
    bundled = dict(payloads)
    prefix = 'assets/blade_response/'
    if prefix + 'manifest.json' not in bundled:
        return
    manifest = json.loads(bundled[prefix + 'manifest.json'])
    spec = importlib.util.spec_from_file_location('blade_response_reader', PACKAGE_SOURCE / 'imbalance.py')
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    if (manifest.get('schema') != 'wfrl.blade-response-package.v1'
            or set(manifest.get('source_hashes', {})) != reader.SOURCE_FILES
            or set(manifest.get('files', {})) != {'results.json'}):
        raise ValueError('Invalid blade response manifest')
    for name, expected in manifest['source_hashes'].items():
        if hashlib.sha256(bundled.get('assets/mappo/' + name, b'')).hexdigest() != expected:
            raise ValueError('Blade response source mismatch: ' + name)
    for name, expected in manifest['files'].items():
        if hashlib.sha256(bundled.get(prefix + name, b'')).hexdigest() != expected:
            raise ValueError('Blade response integrity mismatch: ' + name)
    reader.validate(json.loads(bundled[prefix + 'results.json']),
                    json.loads(bundled['assets/mappo/manifest.json']),
                    json.loads(bundled['assets/mappo/telemetry.json']))


def _validate_blade_texture_payloads(payloads):
    """The sidebar surface entry must deliver one matching saved output."""
    bundled = dict(payloads)
    prefix = 'assets/blade_recon_synth_tex/'
    manifest = json.loads(bundled[prefix + 'manifest.json'])
    if (manifest.get('schema') != 'wfrl.blade-recon-provenance.v1'
            or manifest.get('source_classification') != 'SYNTHETIC'):
        raise ValueError('Blade surface package must declare synthetic provenance')
    required = {'recon.json', 'texture/texture.json', 'reference/model.py', 'reference/atlas.py',
                *{f'texture/blade{b}_tex.png' for b in range(1, 4)}}
    if not required.issubset(manifest.get('files', {})):
        raise ValueError('Blade surface package is incomplete')
    for name, record in manifest['files'].items():
        if (Path(name).is_absolute() or '..' in Path(name).parts
                or hashlib.sha256(bundled.get(prefix + name, b'')).hexdigest() != record.get('sha256')
                or len(bundled.get(prefix + name, b'')) != record.get('size_bytes')):
            raise ValueError('Blade surface package integrity mismatch: ' + name)
    display_model = hashlib.sha256(bundled['_vendor/blade_recon/model.py']).hexdigest()
    reference_model = hashlib.sha256(bundled[prefix + 'reference/model.py']).hexdigest()
    if (manifest.get('model', {}).get('sha256') != display_model
            or manifest.get('reference_model', {}).get('sha256') != reference_model):
        raise ValueError('Blade surface model identity mismatch')
    recon = json.loads(bundled[prefix + 'recon.json'])
    clock = manifest['clock']
    frames = recon['frames']
    if (clock['fps'] != recon['fps'] or clock['samples'] != len(frames)
            or clock['source_frame_start'] != frames[0]['frame']
            or clock['source_frame_end'] != frames[-1]['frame']
            or clock['time_start_s'] != frames[0]['t']
            or clock['time_end_s'] != frames[-1]['t']):
        raise ValueError('Blade surface clock does not match saved samples')
    texture = json.loads(bundled[prefix + 'texture/texture.json'])
    turbine = recon['turbine']
    if (texture['n_ring'] != turbine['n_ring'] or texture['n_sections'] != turbine['n_sections']
            or texture['atlas']['r0'] != turbine['hub_radius_m']
            or texture['atlas']['r1'] != turbine['tip_radius_m']):
        raise ValueError('Blade surface atlas does not match reconstruction')


def _bundle_dual(payloads, package, asset_dir, expected_method):
    package = Path(package)
    _, overlay = _dual_reader().resolve_package(package)
    if overlay is None:
        raise ValueError('Expected dual-beam package: ' + asset_dir)
    method = overlay['config'].get('reconstruction_method', 'hub-axis.v1')
    if method != expected_method:
        raise ValueError('Bundled dual-beam method differs from entry point: ' + asset_dir)
    bundled = dict(payloads)
    for name, expected in overlay['manifest']['source_hashes'].items():
        if hashlib.sha256(bundled.get('assets/mappo/' + name, b'')).hexdigest() != expected:
            raise ValueError('Dual-beam data differs from bundled geometry: ' + asset_dir + '/' + name)
    prefix = 'assets/' + asset_dir + '/'
    payloads = [(name, data) for name, data in payloads if not name.startswith(prefix)]
    manifest = dict(overlay['manifest'], source_package='../mappo', portable=True)
    for name in sorted(manifest['files']):
        data = (package / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != manifest['files'][name]:
            raise ValueError('Dual-beam result integrity mismatch: ' + name)
        payloads.append((prefix + name, data))
    payloads.append((prefix + 'manifest.json', (json.dumps(manifest, ensure_ascii=False, sort_keys=True) + '\n').encode()))
    return payloads


def _valid_mappo_models(equivalence, design):
    if not isinstance(equivalence, dict) or equivalence.get('uv_float32_bit_identical') is not True:
        return False
    checks = equivalence.get('models')
    if (not isinstance(checks, list) or len(checks) != 2
            or not all(isinstance(row, dict) for row in checks)
            or not all(isinstance(row.get('model'), str) for row in checks)
            or {row['model'] for row in checks} != {'texture', 'vendor'}):
        return False
    for row in checks:
        if (row.get('samples_checked') != 601 or any(row.get(key + '_bit_identical') is not True
                for key in ('r', 'foils', 'chord', 'twist', 'faces'))):
            return False
        for key, label in (('vertices', 'vertex'), ('axes', 'axis')):
            exact = row.get(key + '_bit_identical')
            delta = row.get('maximum_' + label + '_difference_m')
            if (type(exact) is not bool or type(delta) not in (int, float)
                    or not 0 <= delta <= (1e-9 if design else 0)
                    or (exact and delta != 0) or (not design and not exact)):
                return False
    return True


def _validate_mappo_texture_payloads(payloads, *, required=True):
    """Keep the same-source entry bound to its saved geometry and atlas."""
    bundled = dict(payloads)
    example = 'assets/examples/mappo_reconstruction_split.blend'
    if required and example not in bundled:
        raise ValueError('Missing MAPPO reconstruction example: ' + example)
    prefix = 'assets/blade_recon_mappo_tex/'
    if prefix + 'manifest.json' not in bundled:
        if not required and not any(name.startswith(prefix) for name in bundled):
            return
        raise ValueError('MAPPO texture package is incomplete')
    manifest = json.loads(bundled[prefix + 'manifest.json'])
    if (manifest.get('schema') != 'wfrl.blade-recon-provenance.v1'
            or manifest.get('source_classification') != 'SAME_SOURCE_SIMULATION'):
        raise ValueError('MAPPO texture package must declare same-source simulation provenance')
    if required and 'turbine_id' in manifest and manifest['turbine_id'] != 'T1':
        raise ValueError('Bundled MAPPO texture requires T1')
    declared = set(manifest.get('files', {}))
    extra = {name[len(prefix):] for name in bundled if name.startswith(prefix)} - declared - {'manifest.json'}
    if extra:
        raise ValueError('Undeclared MAPPO texture files: ' + ', '.join(sorted(extra)))
    required_files = {'recon.json', 'texture/texture.json', 'model_compatibility.json', 'texture_quality.json',
                      *{f'texture/blade{b}_tex.png' for b in range(1, 4)}}
    if not required_files.issubset(declared):
        raise ValueError('MAPPO texture package is incomplete')
    for name, record in manifest['files'].items():
        content = bundled.get(prefix + name)
        if (content is None or Path(name).is_absolute() or '..' in Path(name).parts
                or hashlib.sha256(content).hexdigest() != record.get('sha256')
                or len(content) != record.get('size_bytes')):
            raise ValueError('MAPPO texture package integrity mismatch: ' + name)
    display_model = hashlib.sha256(bundled['_vendor/blade_recon/model.py']).hexdigest()
    if manifest.get('model', {}).get('sha256') != display_model:
        raise ValueError('MAPPO texture display model identity mismatch')
    recon = json.loads(bundled[prefix + 'recon.json'])
    source = recon.get('source', {})
    if required and 'turbine_id' in source and source['turbine_id'] != 'T1':
        raise ValueError('Bundled MAPPO reconstruction requires T1')
    turbine = recon.get('turbine')
    if not isinstance(turbine, dict):
        raise ValueError('MAPPO texture turbine is missing')
    design = 'healthy_template' in turbine
    if design != ('healthy_template_sha256' in turbine) or (design and (
            not isinstance(turbine['healthy_template'], dict) or not turbine['healthy_template']
            or not isinstance(turbine['healthy_template_sha256'], str)
            or len(turbine['healthy_template_sha256']) != 64)):
        raise ValueError('MAPPO texture healthy template is incomplete')
    equivalence = manifest.get('model_compatibility')
    if (equivalence != json.loads(bundled[prefix + 'model_compatibility.json'])
            or not _valid_mappo_models(equivalence, design)):
        raise ValueError('MAPPO texture model equivalence is incomplete')
    if design:
        adapter = bundled.get('blade_recon_template.py')
        identity = equivalence.get('design_adapter')
        if (not adapter or not isinstance(identity, dict)
                or identity.get('sha256') != hashlib.sha256(adapter).hexdigest()):
            raise ValueError('MAPPO texture DesignRotor identity mismatch')
    if manifest.get('geometry_precision_status') != 'NOT_ACCEPTED':
        raise ValueError('MAPPO texture must preserve the original geometry acceptance status')
    source_assets = {name: digest for name, digest in manifest['source_package_hashes'].items()
                     if name.startswith('assets/mappo/')}
    if not {'assets/mappo/manifest.json', 'assets/mappo/geometry.npz',
            'assets/mappo/blade-reference.json'}.issubset(source_assets):
        raise ValueError('MAPPO texture lacks captured source identities')
    declared_manifest = manifest.get('mappo_manifest_sha256', source_assets.get('assets/mappo/manifest.json'))
    if (declared_manifest != SAME_SOURCE_MAPPO_MANIFEST_SHA256
            or declared_manifest != source_assets['assets/mappo/manifest.json']):
        raise ValueError('MAPPO texture belongs to another source package: manifest identity')
    for name, digest in source_assets.items():
        if hashlib.sha256(bundled.get(name, b'')).hexdigest() != digest:
            raise ValueError('MAPPO texture belongs to another source package: ' + name)
    def real(value):
        return type(value) in (int, float) and math.isfinite(value)

    def timestamp(value, expected):
        return real(value) and abs(value - expected) <= 1e-9

    def integer(value, expected):
        return type(value) is int and value == expected

    frames = recon.get('frames')
    if (not real(recon.get('fps')) or recon['fps'] != 10
            or not isinstance(frames, list) or len(frames) != 601
            or any(not isinstance(row, dict) or not isinstance(row.get('state'), list)
                   or len(row['state']) != 13 or not all(real(value) for value in row['state'])
                   or not integer(row.get('frame'), index)
                   or not timestamp(row.get('t'), index / 10)
                   or not timestamp(row.get('sim_t'), 117 + index / 10)
                   or not integer(row.get('blender_frame'), 1 + index * 6)
                   for index, row in enumerate(frames))):
        raise ValueError('MAPPO texture must retain all 601 original 10 Hz states')
    farm_manifest = json.loads(bundled['assets/mappo/manifest.json'])
    if (farm_manifest['segment']['start_s'] != 117
            or farm_manifest['segment']['end_s'] != 177):
        raise ValueError('MAPPO texture experiment requires the matching 117-177 s farm segment')
    clock = manifest.get('clock')
    expected_clock = dict(samples=601, fps=10., source_frame_start=0, source_frame_end=600,
        time_start_s=0., time_end_s=60., simulation_start_s=117., simulation_end_s=177., source_hz=40.,
        timeline_fps=60., stride=6, frame_start=1, frame_end=3601)
    integer_clock = {'samples', 'source_frame_start', 'source_frame_end', 'stride', 'frame_start', 'frame_end'}
    if (not isinstance(clock, dict) or any(
            not (integer(clock.get(name), expected) if name in integer_clock
                 else real(clock.get(name)) and clock[name] == expected)
            for name, expected in expected_clock.items())):
        raise ValueError('MAPPO texture clock does not match saved samples')
    texture = json.loads(bundled[prefix + 'texture/texture.json'])
    atlas = texture.get('atlas')
    if design and (not isinstance(atlas, dict) or atlas != equivalence.get('atlas')
                   or atlas.get('radii_m') != turbine['healthy_template'].get('radii_m')
                   or any(not isinstance(atlas.get(key), list) or len(atlas[key]) != turbine.get('n_sections')
                          for key in ('radii_m', 'perimeter_m', 'tau_le'))):
        raise ValueError('MAPPO texture atlas does not match design')
    if (turbine['n_ring'] != 32 or turbine['n_sections'] != 40
            or texture['n_ring'] != turbine['n_ring']
            or texture['n_sections'] != turbine['n_sections']
            or texture['atlas']['r0'] != turbine['hub_radius_m']
            or texture['atlas']['r1'] != turbine['tip_radius_m']):
        raise ValueError('MAPPO texture atlas does not match saved model')


def build(output_dir: Path = DIST, *, farm_package: Path | None = None,
          dual_package: Path | None = None, dual_tls_package: Path | None = None,
          overwrite: bool = False) -> BuildResult:
    manifest = tomllib.loads((PACKAGE_SOURCE / "blender_manifest.toml").read_text(encoding="utf-8"))
    package_id, version = manifest["id"], manifest["version"]
    output_dir = Path(output_dir)
    archive = output_dir / f"{package_id}-{version}.zip"
    checksum = archive.with_suffix('.zip.sha256')
    inventory = archive.with_suffix('.inventory.json')
    paths = (archive, checksum, inventory)
    _check_outputs(paths, overwrite=overwrite)
    output_dir.mkdir(parents=True, exist_ok=True)
    payloads = _payloads()
    custom_source = False
    if farm_package is not None:
        farm_package = Path(farm_package)
        manifest_raw = (farm_package/'manifest.json').read_bytes()
        data_manifest = json.loads(manifest_raw)
        for name,digest in data_manifest['files'].items():
            if Path(name).name != name or hashlib.sha256((farm_package/name).read_bytes()).hexdigest()!=digest:
                raise ValueError('Farm package integrity mismatch: '+name)
        custom_source = hashlib.sha256(manifest_raw).hexdigest() != SAME_SOURCE_MAPPO_MANIFEST_SHA256
        excluded = ('assets/mappo/',) + (('assets/blade_response/', 'assets/blade_recon_mappo_tex/')
                                         if custom_source else ())
        payloads = [(name,data) for name,data in payloads
                    if not name.startswith(excluded)]
        payloads += [('assets/mappo/'+name,(farm_package/name).read_bytes())
                     for name in sorted(set(data_manifest['files']) | {'manifest.json'})]
        payloads.sort()
    _validate_farm_payloads(payloads)
    _validate_blade_response_payloads(payloads)
    _validate_mappo_texture_payloads(payloads, required=not custom_source)
    for package, asset_dir, method in ((dual_package, 'dual_beam', 'hub-axis.v1'),
                                      (dual_tls_package, 'dual_beam_tls', 'hub-tls.v1')):
        # A custom geometry-only delivery cannot inherit sidecars for another
        # source. The normal release always bundles both verified methods.
        if package is None and custom_source:
            payloads = [(name, data) for name, data in payloads if not name.startswith('assets/' + asset_dir + '/')]
            continue
        package = package or PACKAGE_SOURCE / 'assets' / asset_dir
        payloads = _bundle_dual(payloads, package, asset_dir, method)
    payloads.sort()
    identity = [{"path": name, "sha256": hashlib.sha256(data).hexdigest()}
                for name, data in payloads]
    captured = dict(payloads)
    build_info = dict(schema='wfrl.extension-build.v1', version=version,
        radar_core_sha256={name: hashlib.sha256(captured['_vendor/radar_x100/' + name]).hexdigest()
                           for name in RADAR_MODULES},
        payload_sha256=hashlib.sha256(json.dumps(identity, sort_keys=True,
            separators=(',', ':')).encode()).hexdigest(), payload_files=len(payloads))
    payloads.append(('build-info.json', (json.dumps(build_info, sort_keys=True, indent=2)+'\n').encode()))
    payloads.sort()
    staging = Path(tempfile.mkdtemp(prefix=f'.{package_id}-{version}-', dir=output_dir))
    cleanup = True
    try:
        staged_archive = staging / archive.name
        with ZipFile(staged_archive, "w", ZIP_DEFLATED, compresslevel=9) as zipped:
            for name, data in payloads:
                info = ZipInfo(name, ZIP_TIMESTAMP)
                info.compress_type = ZIP_DEFLATED
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                zipped.writestr(info, data, compresslevel=9)

        archive_sha256 = hashlib.sha256(staged_archive.read_bytes()).hexdigest()
        (staging / checksum.name).write_bytes(f"{archive_sha256}  {archive.name}\n".encode("ascii"))
        (staging / inventory.name).write_text(json.dumps({
            "schema_version": "wfrl.extension-package.v1",
            "package_id": package_id,
            "version": version,
            "archive": archive.name,
            "archive_sha256": archive_sha256,
            "files": [{"path": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
                      for name, data in payloads],
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        verify_archive(staged_archive, staging / inventory.name)
        if (staging / checksum.name).read_bytes() != f"{archive_sha256}  {archive.name}\n".encode('ascii'):
            raise ValueError('Archive checksum sidecar mismatch')
        _publish_outputs(staging, paths, overwrite=overwrite)
    except _PublicationRollbackError:
        cleanup = False
        raise
    finally:
        if cleanup:
            shutil.rmtree(staging)
    return BuildResult(archive, checksum, inventory, archive_sha256)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=DIST)
    parser.add_argument('--dual-package', type=Path)
    parser.add_argument('--dual-tls-package', type=Path)
    parser.add_argument('--overwrite', action='store_true',
                        help='replace existing ZIP, checksum, and inventory after a successful build')
    args = parser.parse_args()
    result = build(args.output, dual_package=args.dual_package,
                   dual_tls_package=args.dual_tls_package, overwrite=args.overwrite)
    print(result.archive)
    print(result.checksum)
    print(result.inventory)
    print(f"sha256={result.sha256}")


if __name__ == "__main__":
    main()
