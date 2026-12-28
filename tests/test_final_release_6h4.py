"""Release safety regressions: no production services or data are touched."""
from __future__ import annotations

import gzip
import io
import json
import os
import socket
import tarfile
from email.message import Message

import pytest

from deploy import update_release as updater


@pytest.fixture
def cold(tmp_path):
    app = tmp_path / 'app'
    app.mkdir()
    data = app / 'data'
    data.mkdir()
    (data / 'empty').mkdir()
    (data / 'creator.db').write_bytes(b'fixture database bytes')
    (data / 'creator.db-wal').write_bytes(b'fixture WAL bytes')
    (app / '.env').write_text('BOT_TOKEN=fixture-only')
    backup = tmp_path / 'backup'
    backup.mkdir()
    return app, backup


def test_cold_archive_complete_and_private(cold):
    app, backup = cold
    updater.backup_data(app, backup)
    manifest = backup / 'data-and-env.manifest.json'
    archive = backup / 'data-and-env.tar.gz'
    expected = json.loads(manifest.read_text())['files']
    assert expected == updater.cold_inventory(app)
    assert 'data/creator.db-wal' in expected and 'data/empty' in expected
    assert updater.verify_cold_archive(archive, expected) == len(expected)
    for path in (archive, manifest):
        assert path.stat().st_mode & 0o777 == 0o600
    assert not (backup / '.data-and-env.tar.gz.partial').exists()


@pytest.mark.parametrize('fault', ['missing', 'extra', 'duplicate', 'wrong_bytes', 'wrong_mode', 'link', 'truncated'])
def test_cold_archive_refuses_invalid_contents(cold, fault):
    app, backup = cold
    updater.backup_data(app, backup)
    archive = backup / 'data-and-env.tar.gz'
    expected = updater.cold_inventory(app)
    bad = backup / 'invalid.tar.gz'
    if fault == 'truncated':
        bad.write_bytes(archive.read_bytes()[:-8])
        with pytest.raises((EOFError, OSError, tarfile.TarError, updater.UpdateError)):
            updater.verify_cold_archive(bad, expected)
        return
    with tarfile.open(archive, 'r:gz') as src, tarfile.open(bad, 'w:gz') as dst:
        for member in src:
            if member.name == 'data/creator.db':
                if fault == 'missing':
                    continue
                if fault == 'link':
                    member.type, member.linkname, member.size = tarfile.SYMTYPE, '/etc/passwd', 0
                    dst.addfile(member)
                    continue
                data = src.extractfile(member).read()
                if fault == 'wrong_bytes':
                    data = b'x' * len(data)
                if fault == 'wrong_mode':
                    member.mode ^= 0o100
                dst.addfile(member, io.BytesIO(data))
                if fault == 'duplicate':
                    dst.addfile(member, io.BytesIO(data))
            else:
                dst.addfile(member, src.extractfile(member) if member.isfile() else None)
        if fault == 'extra':
            dst.addfile(tarfile.TarInfo('../outside'))
    with gzip.open(bad, 'rb') as stream:
        assert stream.read()
    with pytest.raises(updater.UpdateError):
        updater.verify_cold_archive(bad, expected)


@pytest.mark.parametrize('kind', ['symlink', 'fifo', 'unknown_socket'])
def test_cold_source_rejects_unsafe_types(cold, kind):
    app, backup = cold
    path = app / 'data/unsafe'
    with socket.socket(socket.AF_UNIX) as sock:
        if kind == 'symlink':
            path.symlink_to(app / '.env')
        elif kind == 'fifo':
            os.mkfifo(path)
        else:
            sock.bind(str(path))
        with pytest.raises(updater.UpdateError):
            updater.backup_data(app, backup)
    assert not (backup / 'data-and-env.tar.gz').exists()


def test_known_transient_socket_is_not_archived(cold):
    app, backup = cold
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind(str(app / 'data/worker.sock'))
        updater.backup_data(app, backup)
    assert 'data/worker.sock' not in updater.cold_inventory(app)


def test_source_change_aborts_before_archive_publication(cold, monkeypatch):
    app, backup = cold
    verify = updater.verify_cold_archive

    def mutate(archive, expected):
        count = verify(archive, expected)
        (app / 'data/creator.db').write_bytes(b'changed')
        return count

    monkeypatch.setattr(updater, 'verify_cold_archive', mutate)
    with pytest.raises(updater.UpdateError, match='sources changed'):
        updater.backup_data(app, backup)
    assert not (backup / 'data-and-env.tar.gz').exists()
    assert not (backup / 'data-and-env.manifest.json').exists()


def test_archive_failure_does_not_publish_partial(cold, monkeypatch):
    app, backup = cold

    def fail(*_args):
        raise updater.UpdateError('fixture corrupt archive')

    monkeypatch.setattr(updater, 'verify_cold_archive', fail)
    with pytest.raises(updater.UpdateError, match='fixture corrupt'):
        updater.backup_data(app, backup)
    assert not list(backup.iterdir())


@pytest.mark.parametrize('missing', [None, 'Cache-Control', 'Referrer-Policy', 'X-Content-Type-Options',
                                     'Permissions-Policy', 'Content-Security-Policy'])
def test_protective_http_headers(missing):
    from creator.miniapp import HEADERS

    headers = Message()
    for key, value in HEADERS.items():
        if key != missing:
            headers[key] = value
    assert updater.protective_headers(headers) is (missing is None)


def test_qa_keeps_all_five_template_checks_and_finance(tmp_path):
    gate = dict(updater.qa_validation_steps('python', tmp_path, '6H.3'))['targeted pytest']
    assert set(updater.QA_6H2_TESTS) <= set(gate)
    for node in ('test_clicker', 'test_refbot_gate_and_reward', 'test_starbot_bonus_tasks_admin',
                 'test_non_owner_cannot_approve_or_toggle', 'test_child_catalog_and_admin_are_paged',
                 'test_withdrawal_insert_failure_rolls_back_debit'):
        assert any(str(x).endswith('::' + node) for x in gate)
    assert updater.ROLLBACK_SAFE_RUNTIMES['aabaf514cd2f3ca9ed29eb931e263caa10b7df86a35b53d5d49253b91e0b55af'] == '6H.3'


@pytest.mark.parametrize('failure', ['cold_backup', 'new_health', None])
def test_deploy_rollback_does_not_replace_live_data(cold, monkeypatch, failure):
    from types import SimpleNamespace

    from tests.test_release_updater import make_manifest, make_tree

    app, backup = cold
    root = app.parent
    old, new = root / 'old', root / 'new'
    make_tree(old, 'old')
    make_tree(new, 'new')
    manifest = make_manifest(old, new)
    (new / updater.MANIFEST).write_text(json.dumps(manifest))
    # Move actual fixture data into the synthetic old application.
    (app / 'data').rename(old / 'data')
    env = 'BOT_TOKEN=fixture-only\nMINIAPP_URL=https://bnbb.tech/miniapp/\nMINIAPP_PORT=8098\n'
    (old / '.env').write_text(env)
    old_hash = updater.runtime_hash(old)
    monkeypatch.setattr(updater, 'APP', old)
    monkeypatch.setattr(updater, 'ROLLBACK_SAFE_RUNTIMES', {old_hash: '6H.3'})
    monkeypatch.setattr(updater.os, 'geteuid', lambda: 0)
    account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
    monkeypatch.setattr(updater.pwd, 'getpwnam', lambda _name: account)
    monkeypatch.setattr(updater, 'ensure_backup_root', lambda: backup)
    monkeypatch.setattr(updater, 'service_check', lambda: (8098, env))
    monkeypatch.setattr(updater, 'require_space', lambda *_args, **_kw: None)
    monkeypatch.setattr(updater, 'port_available', lambda _port: True)
    monkeypatch.setattr(updater, 'public_status', lambda _port: True)
    monkeypatch.setattr(updater.subprocess, 'run', lambda *_args, **_kw: SimpleNamespace(returncode=3))
    events = []
    monkeypatch.setattr(updater, 'qa', lambda *_args, **_kw: events.append('qa'))
    monkeypatch.setattr(updater, 'stop_service', lambda: events.append('stop'))
    monkeypatch.setattr(updater, 'run', lambda _args: events.append('start'))
    real_backup = updater.backup_data

    def make_backup(*args):
        events.append('backup')
        if failure == 'cold_backup':
            raise updater.UpdateError('fixture backup failure')
        real_backup(*args)

    def health(_port, release):
        events.append(f'health:{release}')
        if release == updater.RELEASE:
            assert (old / 'creator/main.py').read_text() == 'new'
            (old / 'data/creator.db').write_bytes(b'new live transaction')
            if failure == 'new_health':
                raise updater.UpdateError('fixture health failure')

    monkeypatch.setattr(updater, 'backup_data', make_backup)
    monkeypatch.setattr(updater, 'health', health)
    if failure:
        with pytest.raises(updater.UpdateError, match='fixture'):
            updater.apply(new, manifest)
    else:
        updater.apply(new, manifest)
    assert events[:3] == ['qa', 'stop', 'backup']
    assert (old / '.env').read_text() == (env if failure else updater.render_env(env, 8098))
    assert (old / 'creator/main.py').read_text() == ('old' if failure else 'new')
    assert (old / 'data/creator.db').read_bytes() == (
        b'fixture database bytes' if failure == 'cold_backup' else b'new live transaction')
    if failure:
        assert events[-2:] == ['start', 'health:6H.3']
        assert not (old / updater.MANIFEST).exists()
    else:
        assert events[-2:] == ['start', f'health:{updater.RELEASE}']
        assert (old / updater.MANIFEST).is_file()
