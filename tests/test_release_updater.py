"""Safe offline release planning and rollback, without invoking live systemd."""
from __future__ import annotations

import json
import os
import socket
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from deploy import update_release as updater


def test_domain_and_port_preserve_other_config():
    text = ('# Settings\r\nBOT_TOKEN="fixture-only"\r\nDATA_DIR=data\r\nCREATOR_BOT_OWNER_ID=12345\r\n'
            'MINIAPP_URL=https://old.example/miniapp/\r\nMINIAPP_PORT=9001\r\n'
            'MINIAPP_URL=ignored\nUNRELATED=a=b\n# MINIAPP_PORT=123\n')
    new = updater.render_env(text, updater.configured_port(updater.dotenv_values(text)))
    assert 'BOT_TOKEN="fixture-only"\r\n' in new
    assert 'DATA_DIR=data\r\n' in new and 'UNRELATED=a=b\n' in new
    assert '# MINIAPP_PORT=123\n' in new
    assert updater.dotenv_values(new) == {
        'BOT_TOKEN': 'fixture-only', 'DATA_DIR': 'data', 'MINIAPP_URL': 'https://bnbb.tech/miniapp/',
        'CREATOR_BOT_OWNER_ID': '12345', 'MINIAPP_PORT': '9001', 'UNRELATED': 'a=b',
    }
    assert updater.render_env(new, 9001) == new
    assert new.count('\nMINIAPP_URL=') == 1


@pytest.mark.parametrize('text', ['', 'OTHER=1', 'MINIAPP_URL=\nMINIAPP_PORT=0\n', 'MINIAPP_PORT=\n'])
def test_default_port(text):
    port = updater.configured_port(updater.dotenv_values(text))
    assert port == 8098
    assert updater.dotenv_values(updater.render_env(text, port))['MINIAPP_URL'] == updater.MINIAPP_URL


@pytest.mark.parametrize('env', [{'MINIAPP_PORT': '-1'}, {'MINIAPP_PORT': '65536'}, {'MINIAPP_PORT': 'bad'},
                                 {'WEBHOOK_LISTEN_PORT': '8098'}, {'LAVEPAY_WEBHOOK_PORT': '8098'},
                                 {'MINIAPP_PORT': '9001', 'WEBHOOK_LISTEN_PORT': '9001'}])
def test_bad_or_conflicting_ports(env):
    with pytest.raises(updater.UpdateError):
        updater.configured_port(env)


def test_port_occupied():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        sock.listen()
        assert not updater.port_available(sock.getsockname()[1])


def make_tree(root: Path, version: str):
    root.mkdir()
    for folder in ('creator', 'child', 'deploy'):
        (root / folder).mkdir()
    for name in ('creator/main.py', 'child/main.py', 'requirements.txt', 'pyproject.toml'):
        (root / name).write_text(version if name == 'creator/main.py' else 'unchanged')


def make_manifest(old, new):
    files = {p.relative_to(new).as_posix(): updater.digest(p) for p in new.rglob('*') if p.is_file()}
    known = {p.relative_to(old).as_posix(): [updater.digest(p)] for p in old.rglob('*') if p.is_file()}
    return {'release': updater.RELEASE, 'files': files, 'known': known,
            'bases': {updater.runtime_hash(old): '6A'}, 'runtime': updater.runtime_hash(new)}


def test_plan_and_rollback_preserve_live_data(tmp_path):
    old, new, backup = tmp_path / 'old', tmp_path / 'new', tmp_path / 'backup'
    make_tree(old, 'before')
    make_tree(new, 'after')
    manifest = make_manifest(old, new)
    (new / updater.MANIFEST).write_text(json.dumps(manifest))
    assert updater.load_release(new) == manifest
    (old / '.env').write_text('BOT_TOKEN=fixture-only')
    (old / 'data').mkdir()
    (old / 'data/creator.db').write_bytes(b'database fixture')
    base, names = updater.plan(new, old, manifest)
    assert base == '6A' and set(names) == {'creator/main.py', updater.MANIFEST}
    backup.mkdir()
    records = updater.backup_files(old, backup, names + ['.env'])
    account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
    updater.install_files(new, old, names, account, records)
    (old / '.env').write_text('changed config')
    assert updater.plan(new, old, manifest) == (updater.RELEASE, [])
    assert (old / 'data/creator.db').read_bytes() == b'database fixture'
    updater.restore_code(old, backup, records)
    assert (old / '.env').read_text() == 'BOT_TOKEN=fixture-only'
    assert not (old / updater.MANIFEST).exists()
    assert updater.runtime_hash(old) in manifest['bases']
    assert (old / 'data/creator.db').read_bytes() == b'database fixture'


def test_refuse_unknown_runtime_and_symlinks(tmp_path):
    old, new = tmp_path / 'old', tmp_path / 'new'
    make_tree(old, 'before')
    make_tree(new, 'after')
    manifest = make_manifest(old, new)
    (old / 'creator/main.py').write_text('local edit')
    with pytest.raises(updater.UpdateError, match='not a known release'):
        updater.plan(new, old, manifest)
    (old / 'creator/main.py').unlink()
    (old / 'creator/main.py').symlink_to(new / 'creator/main.py')
    with pytest.raises(updater.UpdateError, match='Symlink'):
        updater.runtime_hash(old)


def test_cold_backup_keeps_configuration_and_data(tmp_path):
    root, backup = tmp_path / 'app', tmp_path / 'backup'
    root.mkdir()
    backup.mkdir()
    (root / '.env').write_text('TOKEN=fixture')
    (root / 'data').mkdir()
    (root / 'data/creator.db').write_bytes(b'data')
    updater.backup_data(root, backup)
    path = backup / 'data-and-env.tar.gz'
    assert path.stat().st_mode & 0o777 == 0o600
    with tarfile.open(path) as tar:
        assert tar.extractfile('.env').read() == b'TOKEN=fixture'
        assert tar.extractfile('data/creator.db').read() == b'data'


def test_known_mixed_install_can_upgrade(tmp_path):
    old, new = tmp_path / 'old', tmp_path / 'new'
    make_tree(old, 'before')
    make_tree(new, 'after')
    manifest = make_manifest(old, new)
    manifest['required_runtime'] = sorted(updater.runtime_entries(old))
    (new / updater.MANIFEST).write_text(json.dumps(manifest))
    # A previous cumulative update installed a known new file and left another old one.
    (old / 'creator/main.py').write_text('after')
    (old / 'child/main.py').write_text('known intermediate')
    manifest['known']['child/main.py'].append(updater.digest(old / 'child/main.py'))
    (new / updater.MANIFEST).write_text(json.dumps(manifest))
    base, names = updater.plan(new, old, manifest)
    assert base.startswith('mixed-known:')
    assert set(names) == {'child/main.py', updater.MANIFEST}


def test_crlf_only_and_desktop_metadata_allowed(tmp_path):
    old, new = tmp_path / 'old', tmp_path / 'new'
    make_tree(old, 'before\n')
    make_tree(new, 'after\n')
    manifest = make_manifest(old, new)
    manifest['required_runtime'] = sorted(updater.runtime_entries(old))
    (new / updater.MANIFEST).write_text(json.dumps(manifest))
    (old / 'creator/main.py').write_bytes(b'before\r\n')
    (old / 'creator/.DS_Store').write_bytes(b'metadata')
    (old / 'child/Thumbs.db').write_bytes(b'metadata')
    base, names = updater.plan(new, old, manifest)
    assert base.startswith('mixed-known:')
    assert set(names) == {'creator/main.py', updater.MANIFEST}


@pytest.mark.parametrize('name', ['creator/local.py', 'child/local.json'])
def test_unexpected_runtime_file_refused(tmp_path, capsys, name):
    old, new = tmp_path / 'old', tmp_path / 'new'
    make_tree(old, 'before')
    make_tree(new, 'after')
    manifest = make_manifest(old, new)
    (new / updater.MANIFEST).write_text(json.dumps(manifest))
    (old / name).write_text('private-fixture-content')
    with pytest.raises(updater.UpdateError):
        updater.plan(new, old, manifest)
    output = capsys.readouterr().out
    assert 'Unexpected runtime files: 1' in output and name in output
    assert 'private-fixture-content' not in output


def test_unknown_document_and_missing_baseline_reported(tmp_path, capsys):
    old, new = tmp_path / 'old', tmp_path / 'new'
    make_tree(old, 'before')
    make_tree(new, 'after')
    (old / 'README.md').write_text('original')
    (new / 'README.md').write_text('new docs')
    manifest = make_manifest(old, new)
    manifest['required_runtime'] = sorted(updater.runtime_entries(old))
    (new / updater.MANIFEST).write_text(json.dumps(manifest))
    (old / 'README.md').write_text('local-private-note')
    (old / 'child/main.py').unlink()
    with pytest.raises(updater.UpdateError):
        updater.plan(new, old, manifest)
    output = capsys.readouterr().out
    assert 'Unknown modified managed files: 1' in output and 'README.md' in output
    assert 'Missing baseline runtime files: 1' in output and 'child/main.py' in output
    assert 'local-private-note' not in output


def test_crlf_does_not_hide_modified_code(tmp_path, capsys):
    old, new = tmp_path / 'old', tmp_path / 'new'
    make_tree(old, 'before\n')
    make_tree(new, 'after\n')
    manifest = make_manifest(old, new)
    (new / updater.MANIFEST).write_text(json.dumps(manifest))
    (old / 'creator/main.py').write_bytes(b'local-change\r\n')
    with pytest.raises(updater.UpdateError):
        updater.plan(new, old, manifest)
    output = capsys.readouterr().out
    assert 'creator/main.py' in output and 'local-change' not in output


def test_diagnostic_command_has_no_service_or_env_access(tmp_path, monkeypatch, capsys):
    old, new = tmp_path / 'old', tmp_path / 'new'
    make_tree(old, 'before')
    make_tree(new, 'after')
    manifest = make_manifest(old, new)
    (new / updater.MANIFEST).write_text(json.dumps(manifest))
    monkeypatch.setattr(updater, 'APP', old)
    monkeypatch.setattr('sys.argv', ['update_release.py', str(new), '--diagnose'])
    assert updater.main() == 0
    assert 'Source compatibility OK. No server changes.' in capsys.readouterr().out
    assert not (old / '.env').exists()
    assert not (old / updater.MANIFEST).exists()


def test_exact_local_examples_preserved_and_unknown_edit_refused(tmp_path):
    old, new = tmp_path / 'old', tmp_path / 'new'
    make_tree(old, 'before')
    make_tree(new, 'after')
    for name in ('.env.example', 'config.example'):
        (old / name).write_text('local sample')
        (new / name).write_text('release sample')
    manifest = make_manifest(old, new)
    manifest['preserve_local'] = {name: [updater.digest(old / name)] for name in ('.env.example', 'config.example')}
    for name in manifest['preserve_local']:
        manifest['known'].pop(name)
    (new / updater.MANIFEST).write_text(json.dumps(manifest))
    assert updater.load_release(new) == manifest
    _, names = updater.plan(new, old, manifest)
    assert set(names) == {'creator/main.py', updater.MANIFEST}
    (old / 'config.example').write_text('unexpected change')
    with pytest.raises(updater.UpdateError, match='not a known release'):
        updater.plan(new, old, manifest)


def test_manifest_may_not_preserve_runtime_path(tmp_path):
    old, new = tmp_path / 'old', tmp_path / 'new'
    make_tree(old, 'before')
    make_tree(new, 'after')
    manifest = make_manifest(old, new)
    manifest['preserve_local'] = {'creator/main.py': [updater.digest(old / 'creator/main.py')]}
    (new / updater.MANIFEST).write_text(json.dumps(manifest))
    with pytest.raises(updater.UpdateError, match='Unsafe preserve-local'):
        updater.load_release(new)


def test_qa_targets_only_explicit_tests_and_keeps_financial_checks(tmp_path):
    python = Path('/fixture/bin/python')
    steps = dict(updater.qa_validation_steps(python, tmp_path))
    assert list(steps) == ['Ruff', 'Python syntax', 'targeted pytest', 'creator --dry-run (temporary data only)']
    assert steps['Ruff'] == [python, '-m', 'ruff', 'check', 'creator', 'child', 'tests', 'deploy', '--no-cache']
    focused = steps['targeted pytest']
    assert focused[focused.index('--basetemp') + 1] == tmp_path / 'pytest'
    assert '-x' in focused and '-k' not in focused
    assert set(updater.QA_REGRESSION_TESTS) <= set(updater.QA_TARGET_TESTS)
    assert len(updater.QA_REGRESSION_TESTS) == len(set(updater.QA_REGRESSION_TESTS)) == 11
    assert len(updater.QA_TARGET_TESTS) == len(set(updater.QA_TARGET_TESTS))
    assert focused[-len(updater.QA_TARGET_TESTS):] == list(updater.QA_TARGET_TESTS)
    assert steps['creator --dry-run (temporary data only)'] == [python, '-m', 'creator', '--dry-run']
    for node in updater.QA_TARGET_TESTS:
        path, _, name = node.partition('::')
        text = (Path(__file__).resolve().parents[1] / path).read_text()
        if name:
            assert f'def {name}(' in text


@pytest.mark.parametrize('blocks,inodes,expected', [(100, 100, True), (99, 100, False), (100, 99, False)])
def test_space_preflight_checks_bytes_and_inodes(monkeypatch, tmp_path, blocks, inodes, expected):
    stats = SimpleNamespace(f_bavail=blocks, f_frsize=1024, f_files=1000, f_favail=inodes)
    monkeypatch.setattr(updater.os, 'statvfs', lambda path: stats)
    if expected:
        updater.require_space(tmp_path, 100 * 1024, inodes=100)
    else:
        with pytest.raises(updater.UpdateError, match='Insufficient free'):
            updater.require_space(tmp_path, 100 * 1024, inodes=100)


def test_qa_uses_app_filesystem_and_cleans_only_own_work(monkeypatch, tmp_path):
    app = tmp_path / 'app'
    (app / '.venv/bin').mkdir(parents=True)
    (app / '.venv/bin/python').touch()
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'fixture.py').write_text('pass')
    backup = tmp_path / 'backup'
    backup.mkdir()
    sibling = tmp_path / 'keep'
    sibling.write_text('preserve')
    monkeypatch.setattr(updater, 'APP', app)
    monkeypatch.setattr(updater, 'require_space', lambda *args, **kwargs: None)
    monkeypatch.setattr(updater.os, 'chown', lambda *args: None)
    monkeypatch.setattr(updater.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=0))
    observed = []

    def run(args, **kwargs):
        work = kwargs['cwd'].parent
        assert work.parent == app.parent
        assert f'TMPDIR={work / "tmp"}' in args
        assert f'DATA_DIR={work / "data"}' in args
        assert (work / 'tmp').is_dir()
        assert 'PIP_NO_CACHE_DIR=1' in args
        assert not (kwargs['cwd'] / '.env').exists()
        if 'pytest' in args:
            assert args[args.index('--basetemp') + 1] == str(work / 'pytest')
        observed.append(work)

    monkeypatch.setattr(updater, 'run', run)
    account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
    updater.qa(source, backup, account)
    assert len(observed) == 5
    assert len(set(observed)) == 1 and not observed[0].exists()
    assert sibling.read_text() == 'preserve'
    assert (backup / 'checks.log').is_file()


@pytest.mark.parametrize(
    "base",
    ["6F", "6F.1", "6F.2", "6G.1", "6G.2", "6G.3", "6G.4", "6G.4.1", "6G.4.2", "6G.5", "6G.5.1", "6G.6"],
)
def test_visual_only_gate_does_not_reduce_older_release_checks(tmp_path, base):
    steps = dict(updater.qa_validation_steps('python', tmp_path, base))
    assert steps['targeted pytest'][-len(updater.QA_UI_TESTS):] == list(updater.QA_UI_TESTS)
    assert len(updater.QA_UI_TESTS) < len(updater.QA_TARGET_TESTS)
    assert 'tests/test_miniapp_finance.py' in updater.QA_UI_TESTS and 'tests/test_miniapp_finance.py' in updater.QA_TARGET_TESTS
    assert {node for node in updater.QA_TARGET_TESTS if 'test_control_center_' in node} <= set(updater.QA_UI_TESTS)
    older = dict(updater.qa_validation_steps('python', tmp_path, '6B'))
    assert older['targeted pytest'][-len(updater.QA_TARGET_TESTS):] == list(updater.QA_TARGET_TESTS)


def test_preserve_customer_listener_or_telegram_only():
    assert updater.existing_listener({}) == ("", 0)
    assert updater.existing_listener({"MINIAPP_PORT": "0"}) == ("", 0)
    assert updater.existing_listener({"MINIAPP_URL": "https://my.domain/miniapp/", "MINIAPP_PORT": "8199"}) == (
        "https://my.domain/miniapp/", 8199)
    with pytest.raises(updater.UpdateError):
        updater.existing_listener({"MINIAPP_URL": "https://my.domain/miniapp/"})
