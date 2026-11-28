"""Restore or verify the WFCRL source and solver templates for this workspace."""

import argparse
import hashlib
import os
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
BASE_SHA256 = '26490ae4af9abaa65d594eb51a99a6101f9a909b9c984540a23936adbf07b156'
WORKSPACE_SOURCES = ROOT / 'dependencies' / 'wfcrl-workspace-sources.tar.gz'
WORKSPACE_SHA256 = 'd81645b849c31e5b78cd8495a67425934d45cf03b098f9292c70bf4b3163cf4c'


def unpack(archive, expected_sha256, staging):
    with archive.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != expected_sha256:
            raise ValueError(f'SHA-256 mismatch: {archive}')
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode='r:gz') as bundle:
            bundle.extractall(staging, filter='data')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()


def restore(archive, destination):
    # Staging shares the destination's filesystem, so the final rename stays atomic.
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.wfcrl-restore-', dir=destination.parent) as temp:
        staging = Path(temp)
        unpack(archive, BASE_SHA256, staging)
        unpack(WORKSPACE_SOURCES, WORKSPACE_SHA256, staging)
        source = staging / 'wfcrl-env'
        if not os.path.lexists(destination):
            source.rename(destination)
            return f'Restored WFCRL sources to {destination}'
        mismatches = []
        for path in sorted(source.rglob('*')):
            if path.is_file():
                rel = path.relative_to(source)
                existing = destination / rel
                if not existing.is_file() or digest(existing) != digest(path):
                    mismatches.append(str(rel))
        if mismatches:
            raise ValueError(f'Source mismatch in {destination}:\n' + '\n'.join(mismatches)
                             + '\nUse --destination with a new directory to restore a separate copy.')
        return f'Existing WFCRL sources match: {destination}'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='published wfcrl-dependency-0.5.1.tar.gz')
    parser.add_argument('--destination', type=Path, default=ROOT / 'wfcrl-env',
                        help='dependency directory; an existing destination is verified in place')
    args = parser.parse_args()
    try:
        print(restore(args.archive, args.destination))
    except (OSError, ValueError, tarfile.TarError) as exc:
        parser.exit(1, f'{exc}\n')
