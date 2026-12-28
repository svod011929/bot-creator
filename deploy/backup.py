"""Verified per-database SQLite hot backups. Never restore over a live data directory."""
from __future__ import annotations

import argparse
import fcntl
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tarfile
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

KEEP = 7
MARGIN = 32 * 1024**2
CHUNK = 1024 * 1024
DATABASE_TIMEOUT = 120
MANIFEST = 'manifest.json'


class BackupError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise BackupError(message)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(CHUNK), b''):
            h.update(chunk)
    return h.hexdigest()


def regular(path):
    return stat.S_ISREG(path.lstat().st_mode)


def members(data):
    """Previous timer's coverage: root *.db, bots/*/bot.db and bots/*/settings.json."""
    require(data.is_dir() and not data.is_symlink(), 'Invalid data directory')
    paths = sorted([*data.glob('*.db'), *data.glob('bots/*/bot.db'), *data.glob('bots/*/settings.json')])
    require(any(p.suffix == '.db' for p in paths), 'No databases found')
    for path in paths:
        require(regular(path) and not any(p.is_symlink() for p in path.parents if p != data.parent),
                'Unsafe backup source')
        if path.suffix == '.db':
            for ext in ('-wal', '-shm', '-journal'):
                side = path.with_name(path.name + ext)
                require(not side.is_symlink(), 'Unsafe SQLite sidecar')
    return paths


def preflight(paths, output):
    # Account for WAL growth already on disk, snapshot copies and the staged archive.
    size = 0
    for path in paths:
        size += path.stat().st_size
        if path.suffix == '.db':
            wal = path.with_name(path.name + '-wal')
            if wal.exists():
                size += wal.stat().st_size
    free = os.statvfs(output)
    require(free.f_bavail * free.f_frsize >= size * 2 + MARGIN, 'Insufficient backup disk space')
    require(free.f_files == 0 or free.f_favail >= len(paths) * 2 + 32, 'Insufficient backup inodes')


def check_db(path):
    deadline = time.monotonic() + DATABASE_TIMEOUT
    with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        require(db.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'SQLite integrity check failed')


def copy_db(source, target):
    deadline = time.monotonic() + DATABASE_TIMEOUT

    def progress(_status, _remaining, _total):
        require(time.monotonic() <= deadline, 'SQLite backup exceeded deadline')

    with closing(sqlite3.connect(source.absolute().as_uri() + '?mode=ro', uri=True, timeout=1)) as src:
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst, pages=128, progress=progress, sleep=0.05)
    check_db(target)


def safe_member(name):
    rel = PurePosixPath(name)
    require(not rel.is_absolute() and '..' not in rel.parts and name == rel.as_posix(), 'Unsafe archive path')
    p = rel.parts
    require((len(p) == 2 and p[0] == 'data' and p[1].endswith('.db')) or
            (len(p) == 4 and p[:2] == ('data', 'bots') and p[3] in ('bot.db', 'settings.json')),
            'Unexpected archive path')
    return rel


def verify_archive(archive, *, restore_dir=None):
    """Read and hash all regular members; optionally reconstruct into a fresh private directory and quick_check."""
    seen = set()
    with gzip.open(archive, 'rb') as compressed:
        with tarfile.open(fileobj=compressed, mode='r|') as tar:
            first = tar.next()
            require(first is not None and first.name == MANIFEST and first.isfile() and first.size <= 16 * CHUNK,
                    'Missing backup manifest (legacy archive or invalid format)')
            with tar.extractfile(first) as src:
                manifest = json.load(src)
            require(isinstance(manifest, dict) and manifest.get('version') == 1, 'Invalid backup manifest')
            expected = manifest.get('files')
            require(isinstance(expected, dict) and bool(expected), 'Empty backup manifest')
            total = 0
            for name, meta in expected.items():
                safe_member(name)
                require(isinstance(meta, dict) and type(meta.get('size')) is int and meta['size'] >= 0,
                        'Invalid manifest entry size')
                total += meta['size']
            if restore_dir is not None:
                free = os.statvfs(restore_dir)
                require(free.f_bavail * free.f_frsize >= total + MARGIN, 'Insufficient restore disk space')
                require(free.f_files == 0 or free.f_favail >= len(expected) * 2 + 32, 'Insufficient restore inodes')
            for item in tar:
                # tarfile iteration includes first entry on some Python versions.
                if item is first:
                    continue
                rel = safe_member(item.name)
                require(item.isfile() and item.name not in seen and item.name in expected, 'Unexpected archive member')
                meta = expected[item.name]
                require(isinstance(meta, dict) and meta.get('size') == item.size, 'Backup size mismatch')
                seen.add(item.name)
                h = hashlib.sha256()
                target = None
                with tar.extractfile(item) as src:
                    if restore_dir is not None:
                        dest = restore_dir.joinpath(*rel.parts)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        target = dest.open('xb')
                    try:
                        for chunk in iter(lambda: src.read(CHUNK), b''):
                            h.update(chunk)
                            if target is not None:
                                target.write(chunk)
                    finally:
                        if target is not None:
                            target.close()
                require(h.hexdigest() == meta.get('sha256'), 'Backup checksum mismatch')
                if restore_dir is not None and item.name.endswith('.db'):
                    check_db(dest)
            require(seen == set(expected), 'Missing backup member')
        # Read through gzip EOF to validate the trailer beyond tar end markers.
        while compressed.read(CHUNK):
            pass
    return len(seen)


@contextmanager
def exclusive(output):
    fd = os.open(output / '.backup.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def create_backup(data, output, *, keep=KEEP):
    require(type(keep) is int and keep >= 1, 'Invalid retention count')
    require(output.resolve() != Path('/') and not output.resolve().is_relative_to(data.resolve()),
            'Backup output must be outside the live data directory')
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(output.is_dir() and not output.is_symlink(), 'Invalid backup directory')
    require(output.stat().st_uid == os.geteuid(), 'Backup directory owner mismatch')
    os.chmod(output, 0o700)
    with exclusive(output):
        paths = members(data)
        preflight(paths, output)
        # Never stage multi-GB databases on /tmp tmpfs; no partial public archive.
        with tempfile.TemporaryDirectory(prefix='.backup-', dir=output) as temp:
            work = Path(temp)
            entries = {}
            for source in paths:
                name = (Path('data') / source.relative_to(data)).as_posix()
                target = work / name
                target.parent.mkdir(parents=True, exist_ok=True)
                if source.suffix == '.db':
                    copy_db(source, target)
                else:
                    with source.open('rb') as src, target.open('xb') as dst:
                        shutil.copyfileobj(src, dst, CHUNK)
                entries[name] = {'size': target.stat().st_size, 'sha256': digest(target)}
            manifest = work / MANIFEST
            manifest.write_text(json.dumps({'version': 1, 'files': entries}, sort_keys=True), encoding='utf-8')
            archive = work / 'archive.tar.gz'
            archive.touch(mode=0o600, exist_ok=False)
            with tarfile.open(archive, 'w:gz', compresslevel=3) as tar:
                tar.add(manifest, arcname=MANIFEST, recursive=False)
                for name in entries:
                    tar.add(work / name, arcname=name, recursive=False)
            verify_archive(archive)
            with archive.open('rb') as f:
                os.fsync(f.fileno())
            stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
            final = output / f'bot-creator-{stamp}.tar.gz'
            require(not final.exists(), 'Backup archive already exists')
            os.replace(archive, final)
            fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        # Rotation only after a new archive is verified and atomically published.
        old = sorted(p for p in output.glob('bot-creator-*.tar.gz') if p.is_file() and not p.is_symlink() and p != final)
        for path in old[:max(0, len(old) + 1 - keep)]:
            path.unlink()
        return final


def verify_restore(archive):
    """Restore drill uses private scratch on backup filesystem and never production paths."""
    with tempfile.TemporaryDirectory(prefix='.verify-', dir=archive.parent) as temp:
        return verify_archive(archive, restore_dir=Path(temp))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('data', nargs='?', type=Path, default=Path('/opt/bot-creator/data'))
    parser.add_argument('output', nargs='?', type=Path, default=Path('/var/backups/bot-creator'))
    parser.add_argument('--verify', type=Path, metavar='ARCHIVE')
    args = parser.parse_args()
    try:
        if args.verify:
            print(f'Backup restore drill OK: {verify_restore(args.verify)} files')
        else:
            print(f'backup ok: {create_backup(args.data, args.output)}')
    except (BackupError, OSError, sqlite3.Error, tarfile.TarError, ValueError, EOFError) as exc:
        # No DB contents or provider keys in journal.
        print(f'Backup failed: {type(exc).__name__}')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
