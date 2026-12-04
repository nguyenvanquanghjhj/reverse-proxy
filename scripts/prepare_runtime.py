#!/usr/bin/env python3
"""Prepare pinned JDBC and optional PostgreSQL binaries; never initializes a database."""
import argparse
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CENTRAL = 'https://repo.maven.apache.org/maven2/'
JDBC_VERSION = '42.7.14'
JDBC_SHA256 = '73914527305a40cce504b0d3d90b23caf565136912d607ae8ae7c5895512332c'
PG_CLIENT_URL = 'https://get.enterprisedb.com/postgresql/postgresql-16.14-1-windows-x64-binaries.zip'
PG_CLIENT_SHA256 = '98af1417ba6a8dc30543e560e5407833a3b9e7cc7ed20e73b2006f3aa2f04663'


def prepare_postgres_clients():
    if os.name != 'nt':
        raise RuntimeError('This client package is for Windows; use native PostgreSQL tools on other systems')
    directory = ROOT / '.runtime/postgres/bin'
    if not (directory / 'postgres.exe').is_file():
        raise RuntimeError('Prepare --postgres-windows before the matching client tools')
    names = ('pg_dump.exe', 'pg_restore.exe', 'psql.exe')
    missing = [name for name in names if not (directory / name).is_file()]
    if missing:
        with tempfile.TemporaryDirectory(prefix='pg-clients-', dir=ROOT / '.runtime') as temporary:
            archive = Path(temporary) / 'clients.zip'
            digest = hashlib.sha256()
            with urllib.request.urlopen(PG_CLIENT_URL, timeout=90) as source, archive.open('wb') as target:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk); target.write(chunk)
            if digest.hexdigest() != PG_CLIENT_SHA256:
                raise RuntimeError('PostgreSQL client package SHA-256 mismatch')
            with zipfile.ZipFile(archive) as package:
                for name in missing:
                    members = [p for p in package.namelist() if p.endswith('/bin/' + name)]
                    if len(members) != 1:
                        raise RuntimeError('Ambiguous PostgreSQL client member: ' + name)
                    data = package.read(members[0])
                    with (directory / name).open('xb') as target: target.write(data)
    for name in names:
        result = subprocess.run([str(directory / name), '--version'], capture_output=True, text=True,
                                timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode or not result.stdout.strip().endswith(' 16.14'):
            raise RuntimeError('Expected working PostgreSQL 16.14 client: ' + name)
    print('PostgreSQL 16.14 backup/restore clients ready')

def download(relative, target, expected):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == expected:
        return target
    data = urllib.request.urlopen(CENTRAL + relative, timeout=90).read()
    if hashlib.sha256(data).hexdigest() != expected:
        raise RuntimeError('Download SHA-256 mismatch: ' + target.name)
    target.write_bytes(data)
    print('Prepared', target.relative_to(ROOT))
    return target

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--postgres-windows', action='store_true', help='Optional local-only PostgreSQL 16.14 binaries')
    parser.add_argument('--postgres-clients-windows', action='store_true', help='Matching pg_dump, pg_restore and psql for backup/restore')
    args = parser.parse_args()
    download(f'org/postgresql/postgresql/{JDBC_VERSION}/postgresql-{JDBC_VERSION}.jar',
             ROOT / 'lib' / f'postgresql-{JDBC_VERSION}.jar', JDBC_SHA256)
    if args.postgres_windows:
        artifact = download('io/zonky/test/postgres/embedded-postgres-binaries-windows-amd64/16.14.0/embedded-postgres-binaries-windows-amd64-16.14.0.jar',
                            ROOT / '.runtime/postgres-binaries.jar', 'ce225f9a5216efabaf63cb9e0f4e68eac25f2d071113263a48a193ae5f1f5925')
        with zipfile.ZipFile(artifact) as archive:
            with tarfile.open(fileobj=io.BytesIO(archive.read('postgres-windows-x86_64.txz'))) as tar:
                tar.extractall(ROOT / '.runtime/postgres', filter='data')
        print('Prepared .runtime/postgres (third-party PostgreSQL binaries; ignored)')
    if args.postgres_clients_windows:
        prepare_postgres_clients()

if __name__ == '__main__':
    main()
