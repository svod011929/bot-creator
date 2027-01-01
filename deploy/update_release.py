#!/usr/bin/env python3
"""Offline-payload updater for the project's stock systemd installation.

No network fetching of source code; no shell evaluation of .env. Live dependencies
stay in place. Tests use the production interpreter and isolated QA-only packages.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import json
import os
import pwd
import shutil
import signal
import socket
import stat
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

APP = Path('/opt/bot-creator')
SERVICE = 'bot-creator.service'
BACKUPS = Path('/var/backups/bot-creator-updates')
USER = 'botcreator'
RELEASE = '7B.8'
# Only explicitly reviewed runtimes are safe for code-only downgrade after startup.
ROLLBACK_SAFE_RUNTIMES = {
    '4e67d0b961c57951c397f9cefd55e74918fe48588bdc8460039f295bea30f846': '7B.7',
    '106b9fd736069eafe41ff7277633ca0cee29820b48f60d5e3ec1787b618621e0': '7B.6',
    '0f88ee7963e5c46792a9ee86d059789d68a8a3c639b513e3b9c52a09cdc9e203': '7B.5',
    'ce17eecb9e23ad24d36d3f0cadc64290e67aa34247ebfe453eaae01ee6e4653c': '7B.4',
    '6ba4ee9c2c7a0ee77af82ac70ec58e6e7bb2481804a49b4a0f79933a4a0cc3a9': '7B.3.1',
    '30cdf2fead54a1e8e64b28191f004efdf2db6652156c83e236c1220128436891': '7B.3',
    '546c8f5a530207f888ff8854046851d1425bd4470e4ddded4bfbb1abd49cb4f7': '7B.2',
    '572a88ad3e3afaf77bd4306a54019d349bc4a789c6fc5478004ad95ae16e5871': '7B.1',
    '6ea1dbf3c9dfbda8135c9bd905714a836be0be4f7ed92d5b24c5bb3349ee4b70': '7A.29.1',
    'cb60f180210c5c4355dea77e186978204118450cae28e83ee650577816b98b8b': '7A.29',
    'bc521e829eea9af882ac5b554612b0dbd5dd7ca597cb415faa5a23ddca60a4de': '7A.28',
    '38aa466689a4034d454db973dab367f9e6b3e34384f7fddbf2a77403922600eb': '7A.27',
    'e1e6857bde915a7b19cb54acb236ec3668909156ae1ccc8f566cd26a8077dd11': '7A.26',
    '51b80c063b7142166a57a3afc75add6b02a72aca423583de1245da64b711c97e': '7A.24',
    '7d0f90624f4a2c77b024ad09e391e603b9880c75568b6672c5676af14d2b33ef': '7A.23',
    'd0281c4e7f5183b76d6c08539765543e458dbab982d6c83011bad4cc8470eb6e': '7A.22',
    '0c072dd974959c797f622779ad7363b6b083828a7e737dbb1b512b71f1181006': '7A.21',
    '0ff70f3c7c5967495bbb2c945c10d901c76e4a8b651e8947e6c95995af529334': '7A.20',
    '2d412d6511504a18e876e5b6346a024f3fee7a9d32b700f8f7b9ae2a5fd5f2ec': '7A.19',
    '9a6f7b9426c9d8fb6eb72e176c7143e3d5f9bb0ef7ca19d4914052cdb75931b5': '7A.18',
    'd26dede5278c68a3adb5a945f24c65cb67cb500a599d4fd2df2346b6e0ae994a': '7A.17',
    'd2d96f5a3e415fd7e91127a432ea81d3c01654801ed1798d2ab5a5e0b5d609b4': '7A.16',
    'f8e3f097d75224666184cf1b9eecb78a85fd5b860bc0af25793d8a3230e72dfd': '7A.16',
    'f5495b517ce8483517a4bbc912031dd4cd01be4e4c17a090445953effb150b1c': '7A.15',
    '8adb4e3fa1f42654949ab6678c4cf6767deff257ccc6f518c2a0d207d6417dc2': '7A.14',
    '33eba83d78d3d27b33f92aa3a2b667bc57c61ab58d888f37bf023d5794369d04': '7A.13',
    'b30936b1320913e772aee88b091274ce3b0800130fac2d5b8ccc01badbc72ff8': '7A.12',
    '6d9547efb4fb96ee513981a49e90343216accc781384cfd067fb8f07e0d9a28b': '7A.11',
    'cfac2aa24847cb04c0e2ae6602e1234a828e4d10eb1f8ba5e4d8d8306b09d2ed': '7A.10',
    '32bcb44bf38f80e0851b0ed896315fb56c18e7d1837e63332665d178eccac656': '7A.9',
    '9509cc654860bcf452b132844ccbf3408156b8ce4cbe84bd4b57a5730515e429': '7A.8',
    'cbd5bdfbb1d97e708f043834dcd11a5ec8e35e8ee0e8c041cb0433322ee19e37': '7A.7',
    'd455fb5e5701220dfe8f10ded6376c474139c17e2e75c03ed144fc3c2e53fb28': '7A.6',
    '3cc02e029067984211b2ad297916e481bbdc63872b17dedac57b800ae40535cc': '7A.5',
    '0648e30ce968e7be62ef800c8c261619cc55321d0b3098f305e1a77c25784ff5': '7A.4',
    '7ba092912eba5480823b68773280b2e37eb570607402a9d04d2005e4e92c12da': '7A.3',
    '8a3f7a12269867065b84046a4351ec41b2a2fd72f7135a7601608e59d0edef90': '7A.2.1',
    'ad9e288fd9e37e3eec6c6efc3210110fa33aa2c8bb6dc571b4ce62e010d34006': '7A.1',
    '20c9f758ad1cdcd9d9469ea775ffeb88f5c121b420094f5c61551bb86d0fbdfb': '6H.4.1',
    '95374b001bc98c23c64c8eae6ff2763ca0a623644d992e44a4f47f25fbbb2aa9': '6H.4',
    'aabaf514cd2f3ca9ed29eb931e263caa10b7df86a35b53d5d49253b91e0b55af': '6H.3',
    '91cf19783ec5713654999dda63e25e2cbbc3c88da0c64ee3d2ed5dc5d9d77ab4': '6H.2',
    '92c7b07ba861aa97c4809f58eeab4fefc233f08a7c5812cc283fea4eef6704a2': '6H.1',
    'cd31146efc64b48afea4c6d381a312dec6611a6014e819ce4336a8f390c0dd26': '6G.6',
    '6e1325f8b0d4efea66150c0de2f395037a94866785b410b408b610eb6ec1a2ef': '6G.5.1',
    'c76cd0a5ba5c0dba4b8d55c320022dc74701febd54b4dcc199c21b3e04e428de': '6G.5',
    'c2319b7411289cb5531e6e2751433a6c30a97f2e04daec2dd37d8cbb77d305a1': '6G.4.2',
    'a86c43a6124f9ae3a5a257afad07b8918491e248454b9357ca9028948227f1d9': '6G.4.1',
    '2ad0d985cd3a694c6e0c032bb071b3383128d12a38121f75506547b8930389d1': '6G.4',
    '51ff9b0a3016484d678f3ae070a49a80ada53b17348936eaef2583933b9c898a': '6G.3',
    '5000e09ee0de9868a0ad14c2f8d6bf8c1a673772141d8187270e830969e03795': '6G.2',
    'c73c6deb42de682f2f9ab3ce560aad3122c0878b61af9dd99e892d2add8ac36e': '6G.1',
    '937e3e09fdda0b8c8428c46636491a4f99e4093235bd0c0984b2374359da15a8': '6F.2',
    'ab10b0688baaa95cb07ff7a068e0f69acb5098ab0dff29e6faef3e070fed2504': '6F.1',
    'f95b5c64e6d3683730d787e822170eb2367a743c414a8bdc098880c383ce4f44': '6F',
    '5c776374463f40f00cf4bc5732942fd64dd2dd031828dcb88039959aed08499e': '6E',
    'd8df9f19c03cce88e745980320aa55bc32a84640086f18849291c938cb77823b': '6D',
    '7f77e674f04d3d5ed208901425c23d36c547bc52dba7220ea0227c547c553316': '6B',
    'bc015ba998ae4b556b048c60416bd2ecd0ac0df5c2b68cec9d4cba6523a938f3': '6C',
}
MINIAPP_URL = 'https://bnbb.tech/miniapp/'
DEFAULT_PORT = 8098
CACHE = {'__pycache__', '.pytest_cache', '.ruff_cache', '.git', '.venv'}
DESKTOP_METADATA = {'.DS_Store', 'Thumbs.db'}
TEXT_SUFFIXES = {'.py', '.md', '.txt', '.toml', '.json', '.sh', '.js', '.css', '.html', '.yml', '.yaml', '.service', '.timer'}
MANIFEST = 'deploy/release_manifest.json'


class UpdateError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise UpdateError(message)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def safe_path(root, name):
    rel = Path(name)
    require(not rel.is_absolute() and rel.parts and '..' not in rel.parts, 'Unsafe release path')
    path = root
    require(not root.is_symlink(), 'Symlink root is not supported')
    for component in rel.parts:
        path = path / component
        require(not path.is_symlink(), f'Symlink at managed path: {name}')
    return path


def runtime_entries(root):
    entries = {}
    for folder in ('creator', 'child'):
        base = safe_path(root, folder)
        require(base.is_dir(), f'Missing source folder: {folder}')
        for path in sorted(base.rglob('*')):
            rel = path.relative_to(root)
            if any(part in CACHE for part in rel.parts) or path.suffix in {'.pyc', '.pyo'}:
                continue
            require(not path.is_symlink(), f'Symlink at runtime path: {rel}')
            if path.is_file():
                if path.name not in DESKTOP_METADATA:
                    entries[rel.as_posix()] = digest(path)
            else:
                require(path.is_dir(), f'Unexpected runtime file: {rel}')
    for name in ('requirements.txt', 'pyproject.toml'):
        path = safe_path(root, name)
        require(path.is_file(), f'Missing {name}')
        entries[name] = digest(path)
    return entries


def entries_hash(entries):
    return hashlib.sha256(json.dumps(sorted(entries.items()), separators=(',', ':')).encode()).hexdigest()


def runtime_hash(root):
    return entries_hash(runtime_entries(root))


def load_release(source):
    manifest = json.loads((source / MANIFEST).read_text())
    require(manifest['release'] == RELEASE, 'Wrong release manifest')
    files = manifest['files']
    preserved = manifest.get('preserve_local', {})
    require(set(preserved) <= {'.env.example', 'config.example'}, 'Unsafe preserve-local entries')
    for name, expected in files.items():
        path = safe_path(source, name)
        require(path.is_file() and digest(path) == expected, f'Payload mismatch: {name}')
    actual = {p.relative_to(source).as_posix() for p in source.rglob('*') if p.is_file()}
    require(actual == set(files) | {MANIFEST}, 'Unexpected payload files')
    require(runtime_hash(source) == manifest['runtime'], 'Runtime fingerprint mismatch')
    return manifest


def known_file(path, name, sha, manifest):
    """Allow only exact known contents or a pure CRLF -> LF conversion of text."""
    accepted = set(manifest['known'].get(name, []))
    target = manifest['files'].get(name)
    if target is not None:
        accepted.add(target)
    if sha in accepted:
        return True
    if path.suffix in TEXT_SUFFIXES or path.name in {'.cursorrules', '.env.example', 'config.example', '.gitignore'}:
        raw = path.read_bytes()
        if b'\r\n' in raw and hashlib.sha256(raw.replace(b'\r\n', b'\n')).hexdigest() in accepted:
            return True
    return False


def inspect_plan(source, app, manifest):
    entries = runtime_entries(app)
    current = entries_hash(entries)
    base = manifest['bases'].get(current)
    if current == manifest['runtime']:
        base = RELEASE
    extra = sorted(set(entries) - set(manifest['files']))
    missing = sorted(set(manifest.get('required_runtime', ())) - set(entries))
    unknown = []
    changed = []
    for name in sorted(set(manifest['files']) | {MANIFEST}):
        old = safe_path(app, name)
        new = safe_path(source, name)
        if old.exists():
            require(old.is_file(), f'Not a regular managed file: {name}')
            sha = entries.get(name) or digest(old)
            if sha == digest(new):
                continue
            # Exact, separately reviewed hash-only local sample files must not be overwritten.
            if sha in manifest.get('preserve_local', {}).get(name, []):
                continue
            if not known_file(old, name, sha, manifest):
                unknown.append(name)
        changed.append(name)
    if base is None and not (extra or missing or unknown):
        # All existing managed bytes are known, but their combination is not a
        # published snapshot. Keep the full fingerprint for pre-stop rechecks.
        base = f'mixed-known:{current}'
    return base, changed, extra, missing, unknown, entries


def show_diagnostics(result, manifest):
    base, changed, extra, missing, unknown, entries = result
    print(f'Runtime files: {len(entries)}; planned replacements/additions: {len(changed)}')
    print(f'Recognized release: {base if base is not None else "none"}')
    snapshots = manifest.get('runtime_by_release', {})
    if snapshots:
        def distance(snapshot):
            return sum(entries.get(name) != snapshot.get(name) for name in set(entries) | set(snapshot))
        nearest = sorted((distance(snapshot), release) for release, snapshot in snapshots.items())[:3]
        print('Closest snapshots (raw file differences): ' + ', '.join(f'{r}: {d}' for d, r in nearest))
    for label, paths in [('Unknown modified managed files', unknown), ('Unexpected runtime files', extra),
                         ('Missing baseline runtime files', missing)]:
        print(f'{label}: {len(paths)}')
        for name in paths[:80]:
            print('  ' + json.dumps(name, ensure_ascii=True))
        if len(paths) > 80:
            print(f'  ... {len(paths) - 80} more')
    print('No file contents, configuration values or database contents are included.')


def plan(source, app, manifest, *, verbose=False):
    result = inspect_plan(source, app, manifest)
    base, changed, extra, missing, unknown, _ = result
    if verbose or base is None or extra or missing or unknown:
        show_diagnostics(result, manifest)
    require(
        not (extra or missing or unknown),
        'Installed source is not a known release or contains unrecognized files '
        'or modifications; no source files changed by this check',
    )
    if base is None:
        # Permit an unregistered combination only when every managed file independently
        # matches an exact, reviewed per-file hash in the release manifest. This does not
        # permit unknown edits, unexpected runtime files, or missing required runtime files.
        print(
            'Compatibility: managed file differences match exact per-file allowlists; '
            'snapshot combination is not registered.',
            flush=True,
        )
        base = 'verified-known-file-set'
    return base, changed


def run(args, **kw):
    return subprocess.run(args, check=True, **kw)


def prop(name):
    return run(['systemctl', 'show', SERVICE, '-p', name, '--value'], capture_output=True, text=True).stdout.strip()


def dotenv_values(text):
    """Use exactly the existing creator.config dotenv parsing rules."""
    result = {}
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            result.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return result


def configured_port(env):
    raw = env.get('MINIAPP_PORT', '').strip()
    try:
        port = int(raw or 0)
        reserved = {int(env.get(key, '').strip() or 0)
                    for key in ('WEBHOOK_LISTEN_PORT', 'LAVEPAY_WEBHOOK_PORT')}
    except ValueError:
        raise UpdateError('Invalid listener port configuration') from None
    require(0 <= port <= 65535, 'Invalid Mini App port')
    desired = port or DEFAULT_PORT
    require(desired not in reserved, 'Mini App port overlaps a webhook listener')
    return desired


def render_env(text, port):
    """Replace only Mini App assignments, retaining other lines and secret values."""
    desired = {'MINIAPP_URL': MINIAPP_URL, 'MINIAPP_PORT': str(port)}
    seen = set()
    lines = []
    for raw in text.splitlines(keepends=True):
        line = raw.strip()
        key = line.split('=', 1)[0].strip() if '=' in line and not line.startswith('#') else ''
        if key not in desired:
            lines.append(raw)
        elif key not in seen:
            ending = '\r\n' if raw.endswith('\r\n') else '\n'
            lines.append(f'{key}={desired[key]}{ending}')
            seen.add(key)
    result = ''.join(lines)
    if result and not result.endswith('\n'):
        result += '\n'
    for key in desired:
        if key not in seen:
            result += f'{key}={desired[key]}\n'
    return result


def port_available(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('127.0.0.1', port))
        except OSError:
            return False
        return True


def existing_listener(env):
    url = env.get('MINIAPP_URL', '').strip()
    if not url and not int(env.get('MINIAPP_PORT', '').strip() or 0):
        return '', 0
    import re
    require(re.fullmatch(r'https://[A-Za-z0-9.-]+/miniapp/', url) and
            int(env.get('MINIAPP_PORT', '').strip() or 0) > 0,
            'Incomplete Mini App configuration. Check MINIAPP_URL and MINIAPP_PORT.')
    return url, configured_port(env)


def service_check():
    global MINIAPP_URL
    require(prop('WorkingDirectory') == str(APP), 'Unsupported systemd WorkingDirectory')
    require(prop('User') == USER and prop('Group') == USER, 'Unsupported systemd User/Group')
    require(f'argv[]={APP}/.venv/bin/python -m creator ;' in prop('ExecStart'), 'Unsupported systemd ExecStart')
    require(prop('ActiveState') == 'active' and int(prop('MainPID')) > 0, 'Expected a running creator service')
    require(prop('KillMode') in {'mixed', 'control-group'}, 'Unsupported systemd KillMode')
    require(prop('EnvironmentFiles') == '', 'External EnvironmentFile is not supported by this updater')
    pid = int(prop('MainPID'))
    raw = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
    env = dict(item.decode(errors='surrogateescape').split('=', 1) for item in raw if b'=' in item)
    config = safe_path(APP, '.env')
    require(config.is_file(), 'Missing .env')
    text = config.read_bytes().decode('utf-8')
    for key, value in dotenv_values(text).items():
        env.setdefault(key, value)
    data = Path(env.get('DATA_DIR') or APP / 'data')
    if not data.is_absolute():
        data = APP / data
    require(data.resolve() == APP / 'data' and not data.is_symlink(), 'Nonstandard DATA_DIR; use a custom migration')
    require(safe_path(APP, 'data/creator.db').is_file(), 'Missing live creator.db')
    # Refuse symlinks inside live data: a cold backup must include the actual bytes.
    require(not any(p.is_symlink() for p in data.rglob('*')), 'Symlinks in data require a custom backup')
    require(bool(env.get('BOT_TOKEN', '').strip()), 'BOT_TOKEN is not configured')
    MINIAPP_URL, port = existing_listener(env)
    return port, text



def ensure_backup_root():
    BACKUPS.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not BACKUPS.is_symlink() and BACKUPS.stat().st_uid == 0, 'Unsafe backup directory')
    os.chmod(BACKUPS, 0o700)
    return Path(tempfile.mkdtemp(prefix=f'{RELEASE}-{time.strftime("%Y%m%d-%H%M%S")}-', dir=BACKUPS))


QA_REGRESSION_TESTS = (
    'tests/test_admin_panel.py::test_new_admin_reports_are_read_only_and_linked',
    'tests/test_admin_panel.py::test_new_admin_reports_deny_non_admin_and_invalid_requests',
    'tests/test_admin_panel.py::test_boostly_price_controls_reuse_existing_price_editor',
    'tests/test_atomic_rewards.py::test_process_exit_during_withdrawal_rolls_back',
    'tests/test_billing_and_dryrun.py::test_dry_run_cli',
    'tests/test_bot_list.py::test_my_bots_list_shows_user_counts',
    'tests/test_creator_flow.py::test_my_bots_card_and_actions',
    'tests/test_creator_withdrawals.py::test_reject_with_reason_and_admin_list',
    'tests/test_help_contacts.py::test_help_screen_with_links',
    'tests/test_payment_recovery.py::test_real_process_exit_after_receipt_is_recovered',
    'tests/test_retention_ui.py::test_group_and_other_chat_cannot_change_consent',
)


QA_6H2_TESTS = (
    'tests/test_716.py',
    'tests/test_715.py',
    'tests/test_714.py',
    'tests/test_713.py',
    'tests/test_712.py',
    'tests/test_hotfix_711.py',
    'tests/test_refstars_710.py',
    'tests/test_refstars_79.py',
    'tests/test_gram_78.py',
    'tests/test_menus_77.py',
    'tests/test_microtasks_76.py',
    'tests/test_final_release_6h4.py',
    'tests/test_templates.py',
    'tests/test_child_workspace.py',
    'tests/test_child_bots.py::test_clicker',
    'tests/test_child_bots.py::test_refbot_gate_and_reward',
    'tests/test_child_bots.py::test_starbot_bonus_tasks_admin',
    'tests/test_microtasks.py::test_non_owner_cannot_approve_or_toggle',
    'tests/test_digishop.py::test_child_catalog_and_admin_are_paged',
    'tests/test_scalability_6h3.py',
    'tests/test_reliability_6h2.py',
    'tests/test_shared_worker.py',
    'tests/test_mgram_microtasks.py::test_setting_is_off_by_default',
    'tests/test_mgram_microtasks.py::test_hub_key_from_env_and_file_never_uses_partner_key',
    'tests/test_mgram_microtasks.py::test_write_files_keeps_hub_and_partner_keys_out_of_child',
    'tests/test_mgram_microtasks.py::test_credit_mgram_task_is_atomic_and_idempotent',
    'tests/test_mgram_microtasks.py::test_credit_rejects_missing_user_and_zero_is_logged_once',
    'tests/test_7a1.py',
    'tests/test_sponsor_rotation_7a2.py',
    'tests/test_sponsor_rotation_dispatcher.py',
    'tests/test_task_center_7a3.py',
    'tests/test_task_center_dispatcher.py',
    'tests/test_premium_emoji_7a4.py',
    'tests/test_inline_navigation_7a4.py',
    'tests/test_emoji_render_7a4.py',
    'tests/test_monetization_analytics_7a4.py',
    'tests/test_piarflow.py::test_child_gate_and_completion',
    'tests/test_piarflow.py::test_child_not_counted_owner_outage',
    'tests/test_piarflow.py::test_child_done_via_sponsors_is_confirmed',
    'tests/test_subscription_core.py',
    'tests/test_tgrass.py',
    'tests/test_sponsor_request_logs.py',
    'tests/test_unsubscribe_webhooks.py',
    'tests/test_admin_overview.py',
    'tests/test_admin_navigation.py',
    'tests/test_monetization_ui.py',
    'tests/test_child_money.py',
    'tests/test_supervisor.py',
)

QA_TARGET_TESTS = (
    'tests/test_gift_checks.py',
    'tests/test_ads18.py',
    'tests/test_exchange19.py',
    'tests/test_network20.py',
    'tests/test_income21.py',
    'tests/test_op22.py',
    'tests/test_menu23.py',
    'tests/test_revision24.py',
    'tests/test_refstars26.py',
    'tests/test_refstars27.py',
    'tests/test_refstars28.py',
    'tests/test_refstars29.py',
    'tests/test_refstars291.py',
    'tests/test_creator_b1.py',
    'tests/test_workspace_ui.py::test_creator_github_roundtrip',
    'tests/test_admin_b2.py',
    'tests/test_child_b3.py',
    *QA_6H2_TESTS,
    'tests/test_production_stability.py',
    'tests/test_release_updater.py',
    'tests/test_miniapp_security.py',
    'tests/test_staff_access.py',
    'tests/test_diagnostics.py',
    'tests/test_miniapp_settings.py',
    'tests/test_miniapp.py::test_session_signer_is_stable_across_clock_tick',
    'tests/test_miniapp_finance.py',
    'tests/test_finance_center.py',
    'tests/test_finance_evidence.py',
    'tests/test_finance_obligations.py',
    'tests/test_miniapp_crm.py',
    'tests/test_miniapp_admin_runtime.py',
    'tests/test_miniapp_analytics.py',
    'tests/test_miniapp_design.py',
    'tests/test_miniapp_brand.py',
    'tests/test_miniapp_runtime.py',
    'tests/test_miniapp_ui.py',
    'tests/test_miniapp.py::test_real_http_all_routes',
    'tests/test_miniapp.py::test_http_scope_and_bad_auth',
    'tests/test_miniapp.py::test_control_center_counts_and_filters',
    'tests/test_miniapp.py::test_control_center_financial_signals',
    'tests/test_miniapp.py::test_control_center_empty_and_access',
    'tests/test_miniapp.py::test_admin_finance_missing_and_no_mutation',
    'tests/test_miniapp.py::test_earnings_recipient_and_transfer',
    'tests/test_miniapp_manage.py::test_access_and_revocation',
    'tests/test_miniapp_manage.py::test_stale_preview_and_confirm',
    'tests/test_creator_flow.py::test_transfer_and_delete',
    'tests/test_creator_flow.py::test_resale',
    'tests/test_bot_card.py::test_stale_transfer_ok_and_delok_after_ownership_change',
    'tests/test_db.py::test_hosting_charge',
    'tests/test_db.py::test_resale',
    'tests/test_boostly_rewards.py::test_confirm_payment_hold_release_idempotence',
    'tests/test_boostly_rewards.py::test_crash_during_credit_rolls_back_ledger_and_balance',
    'tests/test_boostly_rewards.py::test_malformed_financial_barrier_survives_clean_polls_and_reopen',
    'tests/test_withdrawal_db.py::test_migration_preserves_existing_user_records_and_balances',
    'tests/test_payment_recovery.py::test_duplicate_callbacks_cannot_credit_twice',
    'tests/test_payment_recovery.py::test_recovery_after_database_reopen',
    'tests/test_atomic_rewards.py::test_withdrawal_insert_failure_rolls_back_debit',
    *QA_REGRESSION_TESTS,
)

# Recent upgrades use the control-center/runtime and critical finance gate.
# Earlier sources still use the cumulative gate (including analytics and design).
QA_UI_TESTS = (
    'tests/test_gift_checks.py',
    'tests/test_ads18.py',
    'tests/test_exchange19.py',
    'tests/test_network20.py',
    'tests/test_income21.py',
    'tests/test_op22.py',
    'tests/test_menu23.py',
    'tests/test_revision24.py',
    'tests/test_refstars26.py',
    'tests/test_refstars27.py',
    'tests/test_refstars28.py',
    'tests/test_refstars29.py',
    'tests/test_refstars291.py',
    'tests/test_creator_b1.py',
    'tests/test_workspace_ui.py::test_creator_github_roundtrip',
    'tests/test_admin_b2.py',
    'tests/test_child_b3.py',
    'tests/test_child_workspace_ui.py',
    *QA_6H2_TESTS,
    'tests/test_production_stability.py',
    'tests/test_bot_list.py::test_my_bots_list_shows_user_counts',
    'tests/test_release_updater.py',
    'tests/test_miniapp_security.py',
    'tests/test_staff_access.py',
    'tests/test_diagnostics.py',
    'tests/test_miniapp_settings.py',
    'tests/test_miniapp.py::test_session_signer_is_stable_across_clock_tick',
    'tests/test_miniapp_finance.py',
    'tests/test_finance_center.py',
    'tests/test_finance_evidence.py',
    'tests/test_finance_obligations.py',
    'tests/test_miniapp_crm.py',
    'tests/test_miniapp_analytics.py',
    'tests/test_miniapp_design.py',
    'tests/test_miniapp_admin_runtime.py',
    'tests/test_miniapp_runtime.py',
    'tests/test_miniapp_brand.py',
    'tests/test_miniapp_ui.py',
    'tests/test_miniapp.py::test_real_http_all_routes',
    'tests/test_miniapp.py::test_http_scope_and_bad_auth',
    'tests/test_miniapp.py::test_control_center_counts_and_filters',
    'tests/test_miniapp.py::test_control_center_financial_signals',
    'tests/test_miniapp.py::test_control_center_empty_and_access',
    'tests/test_miniapp.py::test_admin_finance_missing_and_no_mutation',
    'tests/test_miniapp_manage.py::test_access_and_revocation',
    'tests/test_miniapp_manage.py::test_stale_preview_and_confirm',
    'tests/test_db.py::test_hosting_charge',
    'tests/test_boostly_rewards.py::test_confirm_payment_hold_release_idempotence',
    'tests/test_boostly_rewards.py::test_crash_during_credit_rolls_back_ledger_and_balance',
    'tests/test_payment_recovery.py::test_duplicate_callbacks_cannot_credit_twice',
    'tests/test_payment_recovery.py::test_recovery_after_database_reopen',
    'tests/test_atomic_rewards.py::test_withdrawal_insert_failure_rolls_back_debit',
    'tests/test_withdrawal_db.py::test_migration_preserves_existing_user_records_and_balances',
)

QA_MIN_FREE = 2 * 1024**3
QA_MIN_INODES = 10_000
BACKUP_MARGIN = 256 * 1024**2


def require_space(path, minimum, *, inodes=QA_MIN_INODES):
    stats = os.statvfs(path)
    require(stats.f_bavail * stats.f_frsize >= minimum,
            f'Insufficient free disk space at {path}; need at least {minimum // (1024**2)} MiB. Service not stopped.')
    require(stats.f_files == 0 or stats.f_favail >= inodes,
            f'Insufficient free inodes at {path}; need at least {inodes}. Service not stopped.')


def qa_validation_steps(python, work, base_release=None):
    # Full CI is separate from the deployment gate. Explicit paths keep pytest
    # and subprocess temp files off a small /tmp tmpfs, and cleanup is scoped.
    recent = {'6F', '6F.1', '6F.2', '6G.1', '6G.2', '6G.3', '6G.4', '6G.4.1', '6G.4.2',
              '6G.5', '6G.5.1', '6G.6', '6H.1', '6H.2', '6H.3', '6H.4', '6H.4.1',
              '7A.1', '7A.2', '7A.2.1', '7A.3', '7A.4', '7A.5', '7A.6', '7A.7', '7A.8', '7A.9', '7A.10', '7A.11',
              '7A.12', '7A.13', '7A.14', '7A.15', '7A.16', '7A.17', '7A.18', '7A.19', '7A.20', '7A.21', '7A.22', '7A.23',
              '7A.24', '7A.26', '7A.27', '7A.28', '7A.29', '7A.29.1', '7B.1', '7B.2', '7B.3', '7B.3.1', '7B.4', '7B.5', '7B.6', '7B.7'}
    targets = QA_UI_TESTS if base_release in recent else QA_TARGET_TESTS
    return (
        ('Ruff', [python, '-m', 'ruff', 'check', 'creator', 'child', 'tests', 'deploy', '--no-cache']),
        ('Python syntax', [python, '-m', 'compileall', '-q', 'creator', 'child', 'deploy', 'scripts']),
        ('targeted pytest', [python, '-m', 'pytest', '-q', '-x', '--tb=short', '-p', 'no:cacheprovider',
                             '--basetemp', work / 'pytest', *targets]),
        ('creator --dry-run (temporary data only)', [python, '-m', 'creator', '--dry-run']),
    )


def qa(source, backup, account, base_release=None, *, full=True):
    python = APP / '.venv/bin/python'
    require(python.is_file(), 'Missing production virtual environment')
    # /opt is on the application filesystem, not the 2 GiB /tmp tmpfs.
    require_space(APP.parent, QA_MIN_FREE)
    work = Path(tempfile.mkdtemp(prefix='.botcreator-qa-', dir=APP.parent))
    try:
        os.chown(work, account.pw_uid, account.pw_gid)
        tmp = work / 'tmp'
        tmp.mkdir(mode=0o700)
        os.chown(tmp, account.pw_uid, account.pw_gid)
        project = work / 'project'
        shutil.copytree(source, project)
        for p in [project, *project.rglob('*')]:
            os.chown(p, account.pw_uid, account.pw_gid)
        target = work / 'tools'
        home = work / 'home'
        home.mkdir()
        os.chown(home, account.pw_uid, account.pw_gid)
        base = ['runuser', '-u', USER, '--', 'env', '-i', f'HOME={home}',
                f'PATH={target / "bin"}:{APP / ".venv/bin"}:/usr/bin:/bin',
                'PYTHONNOUSERSITE=1', 'PYTHONUNBUFFERED=1', f'PYTHONPYCACHEPREFIX={work / "pycache"}',
                'PIP_DISABLE_PIP_VERSION_CHECK=1', 'PIP_NO_INPUT=1', 'PIP_NO_CACHE_DIR=1',
                f'TMPDIR={tmp}', f'TMP={tmp}', f'TEMP={tmp}', f'DATA_DIR={work / "data"}']
        log = backup / 'checks.log'
        with log.open('wb') as out:
            def check(cmd, label='dependency check'):
                print(f'QA: {label}', flush=True)
                out.write(f'\n=== QA: {label} ===\n'.encode())
                out.flush()
                try:
                    require_space(APP.parent, BACKUP_MARGIN, inodes=1000)
                    run(base + [str(x) for x in cmd], cwd=project, stdout=out, stderr=subprocess.STDOUT)
                except subprocess.CalledProcessError as exc:
                    raise UpdateError(f'QA {label} failed (exit {exc.returncode}); see {log}; service not stopped') from None
                print(f'QA: {label} passed', flush=True)
            print('QA: verifying production dependencies (no changes to live venv)', flush=True)
            check([python, '-m', 'pip', 'check'])
            if not full:
                check([python, '-m', 'compileall', '-q', 'creator', 'child', 'deploy', 'scripts'], 'Python syntax')
                check([python, '-m', 'creator', '--dry-run'], 'Creator and six templates')
                return
            # The production dependency set is unchanged in the supplied releases.
            # Install testing tools into a temporary directory, never the live venv.
            probe = subprocess.run(base + [str(python), '-c', 'import pytest, pytest_asyncio, ruff'], cwd=project,
                                   stdout=out, stderr=subprocess.STDOUT)
            if probe.returncode:
                check([python, '-m', 'pip', 'install', '--target', target, 'pytest>=8', 'pytest-asyncio>=0.23', 'ruff>=0.5'])
            base.append(f'PYTHONPATH={target}')
            print(f'QA: targeted deployment checks; full CI is separate. Progress: tail -f {log}', flush=True)
            for label, command in qa_validation_steps(python, work, base_release):
                check(command, label)
    finally:
        shutil.rmtree(work)


def copy_file(src, dst, uid, gid, mode):
    missing = []
    parent = dst.parent
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o755)
        os.chmod(directory, 0o755)
        os.chown(directory, uid, gid)
    fd, temp = tempfile.mkstemp(prefix='.update-', dir=dst.parent)
    try:
        with os.fdopen(fd, 'wb') as out, src.open('rb') as inp:
            shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
        os.chown(temp, uid, gid)
        os.chmod(temp, mode)
        os.replace(temp, dst)
    finally:
        Path(temp).unlink(missing_ok=True)


def backup_files(app, backup, names):
    records = {}
    for name in names:
        old = safe_path(app, name)
        if old.exists():
            info = old.stat()
            dst = backup / 'code' / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old, dst)
            require(digest(dst) == digest(old), f'Rollback copy checksum mismatch: {name}')
            with dst.open('rb') as copied:
                os.fsync(copied.fileno())
            records[name] = [info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)]
        else:
            records[name] = None
    (backup / 'rollback.json').write_text(json.dumps(records))
    return records


# Only these known transient IPC endpoints may be omitted from a cold backup.
COLD_SOCKETS = {'data/worker.sock', 'data/sponsor_tasks.sock', 'data/mgram_tasks.sock', 'data/boostly_tasks.sock'}
COLD_CHUNK = 1024 * 1024


def cold_inventory(app):
    """Snapshot names, types, ownership, modes and SHA-256 after service stop."""
    result = {}

    def visit(name):
        path = safe_path(app, name)
        info = path.lstat()
        if stat.S_ISSOCK(info.st_mode) and name in COLD_SOCKETS:
            return
        directory = stat.S_ISDIR(info.st_mode)
        require(directory or stat.S_ISREG(info.st_mode), f'Unsafe cold backup member: {name}')
        record = {'kind': 'dir' if directory else 'file', 'mode': stat.S_IMODE(info.st_mode),
                  'uid': info.st_uid, 'gid': info.st_gid}
        if not directory:
            record.update(size=info.st_size, sha256=digest(path))
        result[name] = record
        if directory:
            for child in sorted(path.iterdir()):
                visit(f'{name}/{child.name}')

    require(safe_path(app, '.env').is_file(), 'Missing .env for cold backup')
    require(safe_path(app, 'data').is_dir(), 'Missing data for cold backup')
    visit('.env')
    visit('data')
    return result


def verify_cold_archive(archive, expected):
    """Verify the archive against a source inventory; never extract into live data."""
    seen = set()
    with gzip.open(archive, 'rb') as compressed:
        with tarfile.open(fileobj=compressed, mode='r|') as tar:
            for item in tar:
                name = item.name
                require(name in expected and name not in seen, 'Unexpected or duplicate cold backup member')
                record = expected[name]
                require((item.isdir() if record['kind'] == 'dir' else item.isfile()),
                        'Unexpected cold backup member type')
                require((item.mode, item.uid, item.gid) == (record['mode'], record['uid'], record['gid']),
                        'Cold backup metadata mismatch')
                if item.isfile():
                    require(item.size == record['size'], 'Cold backup size mismatch')
                    h = hashlib.sha256()
                    with tar.extractfile(item) as src:
                        for chunk in iter(lambda: src.read(COLD_CHUNK), b''):
                            h.update(chunk)
                    require(h.hexdigest() == record['sha256'], 'Cold backup checksum mismatch')
                seen.add(name)
            require(seen == set(expected), 'Incomplete cold backup')
        while compressed.read(COLD_CHUNK):
            pass
    return len(seen)


def backup_data(app, backup):
    archive = backup / 'data-and-env.tar.gz'
    pending = backup / '.data-and-env.tar.gz.partial'
    manifest = backup / 'data-and-env.manifest.json'
    expected = cold_inventory(app)
    require(not archive.exists() and not manifest.exists(), 'Cold backup already exists')
    try:
        fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as out:
            with tarfile.open(fileobj=out, mode='w:gz', dereference=True) as tar:
                for name in expected:
                    tar.add(safe_path(app, name), arcname=name, recursive=False)
            out.flush()
            os.fsync(out.fileno())
        verify_cold_archive(pending, expected)
        require(cold_inventory(app) == expected, 'Cold backup sources changed during copy')
        fd = os.open(manifest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as out:
            json.dump({'version': 1, 'files': expected}, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        os.replace(pending, archive)
        fd = os.open(backup, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        pending.unlink(missing_ok=True)


def restore_code(app, backup, records):
    for name, info in records.items():
        dst = safe_path(app, name)
        if info is None:
            dst.unlink(missing_ok=True)
        else:
            copy_file(backup / 'code' / name, dst, *info)


def install_files(source, app, names, account, records):
    for name in names:
        old = records[name]
        mode = old[2] if old else (0o755 if name.endswith('.sh') else 0o644)
        copy_file(source / name, safe_path(app, name), account.pw_uid, account.pw_gid, mode)


def stop_service():
    run(['systemctl', 'stop', SERVICE])
    require(prop('ActiveState') in {'inactive', 'failed'} and prop('MainPID') == '0', 'Service did not stop')


def health(port, release, timeout=120):
    deadline = time.monotonic() + timeout
    stable = None
    since = 0.0
    while time.monotonic() < deadline:
        pid = prop('MainPID')
        if prop('ActiveState') != 'active' or pid == '0' or pid != stable:
            stable, since = pid, time.monotonic()
        elif time.monotonic() - since >= 15:
            if not port:
                return
            if miniapp_probe(f'http://127.0.0.1:{port}/miniapp/', release, full=release == RELEASE):
                return
        time.sleep(2)
    raise UpdateError('Service stability or Mini App listener health check failed')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


PROBE_CSP = ("default-src 'none'; script-src 'self' https://telegram.org; style-src 'self'; "
             "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
             "frame-ancestors 'self' https://web.telegram.org; object-src 'none'")


def protective_headers(headers):
    cache = {value.strip().lower() for header in headers.get_all('Cache-Control', []) for value in header.split(',')}
    return ('no-store' in cache and 'private' in cache
            and headers.get('X-Content-Type-Options', '').strip().lower() == 'nosniff'
            and headers.get('Referrer-Policy', '').strip().lower() == 'no-referrer'
            and headers.get('Permissions-Policy', '').replace(' ', '') == 'camera=(),microphone=(),geolocation=()'
            and any(' '.join(value.split()) == PROBE_CSP for value in headers.get_all('Content-Security-Policy', [])))


def matches_asset(path, body):
    """Allow only escaped title text in known HTML slots. Compare every other byte."""
    if path.name != "index.html":
        return hashlib.sha256(body).hexdigest() == digest(path)
    template = path.read_bytes()
    marker = "Креатор".encode()
    if marker not in template:
        return body == template
    before, _, suffix = template.partition(marker)
    if not body.startswith(before):
        return False
    tail = suffix.split(b"<", 1)[0] + b"<"
    raw, sep, _ = body[len(before):].partition(tail)
    if not sep or not raw or len(raw) > 1024:
        return False
    try:
        title = html.unescape(raw.decode("utf-8"))
    except UnicodeError:
        return False
    return len(title) <= 128 and template.replace(marker, html.escape(title).encode()) == body


def miniapp_probe(url, release, *, full=True, timeout=3):
    """Verify served bytes and fail-closed auth without any real initData or user data.

    Older releases use the legacy page-marker probe when validating a rollback.
    No redirects, retries of operations, proxy settings or TLS changes.
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        assets = APP / 'creator' / 'miniapp_static'
        checks = [('index.html', url, 'text/html')]
        if full:
            checks.extend((name, url + name, content_type) for name, content_type in
                          (('app.js', 'application/javascript'), ('style.css', 'text/css')))
        for name, endpoint, content_type in checks:
            with opener.open(endpoint, timeout=timeout) as res:
                body = res.read(2_000_001)
                if res.status != 200 or res.geturl() != endpoint:
                    return False
                if name == 'index.html' and f'Веб-кабинет {release}'.encode() not in body:
                    return False
                if full and (not protective_headers(res.headers) or res.headers.get_content_type() != content_type
                             or len(body) > 2_000_000 or not matches_asset(assets / name, body)):
                    return False
        if full:
            origin = MINIAPP_URL.removesuffix('/miniapp/')
            for path in ('api', 'manage', 'runtime', 'admin-runtime', 'design', 'analytics'):
                req = urllib.request.Request(url + path, data=b'{}', method='POST',
                                             headers={'Origin': origin, 'Content-Type': 'application/json'})
                try:
                    with opener.open(req, timeout=timeout):
                        return False  # No unauthenticated endpoint should return a success response.
                except urllib.error.HTTPError as exc:
                    try:
                        if exc.code != 401 or exc.geturl() != url + path:
                            return False
                        if not protective_headers(exc.headers) or exc.headers.get_content_type() != 'application/json':
                            return False
                        body = json.loads(exc.read(4096))
                        if not isinstance(body, dict) or set(body) != {'error'} or not isinstance(body['error'], str):
                            return False
                    finally:
                        exc.close()
        return True
    except (OSError, ValueError, UnicodeError, RecursionError):
        return False


def public_status(port=DEFAULT_PORT):
    # Public proxy failure is reported separately; never change proxy/TLS/DNS automatically.
    if not port:
        return True
    ready = miniapp_probe(MINIAPP_URL, RELEASE, timeout=5)
    if ready:
        print('Public HTTPS verified (release assets and API authorization): open /web or /admin in Telegram.')
    else:
        print(f'WARNING: public HTTPS route not verified. Check your domain /miniapp/ -> 127.0.0.1:{port}.')
        print('No proxy/TLS/DNS configuration was modified. See DESIGN.md.')
    return ready


def apply(source, manifest, *, full=False):
    require(os.geteuid() == 0, 'Run as root: sudo bash update_creator_7b8.sh')
    require(APP.is_dir() and not APP.is_symlink() and APP.resolve() == APP, 'Unsupported installation path')
    account = pwd.getpwnam(USER)
    base, names = plan(source, APP, manifest, verbose=True)
    original_runtime = runtime_hash(APP)
    port, env_text = service_check()
    if not names:
        print('Release already installed. No files changed.')
        public_status(port)
        return
    print(f'Known installed release: {base}. Files to update: {len(names)}', flush=True)
    backup = ensure_backup_root()
    print(f'Private backup and QA log: {backup}', flush=True)
    # Budget room before creating test files, then recheck before downtime.
    data_bytes = sum(p.stat().st_size for p in (APP / 'data').rglob('*') if p.is_file())
    require_space(backup, data_bytes + BACKUP_MARGIN)
    require_space(APP.parent, QA_MIN_FREE)
    qa(source, backup, account, base, full=full)
    # Re-check after long-running QA. Log differences explicitly before aborting.
    post_port, post_env = service_check()
    post_base, post_names = plan(source, APP, manifest)
    if post_port != port or post_env != env_text or (post_base, post_names) != (base, names):
        print('Post-QA consistency check failed:', flush=True)
        if post_port != port or post_env != env_text:
            print(f'  service_check changed: port {port}->{post_port}, env_len {len(env_text)}->{len(post_env)}', flush=True)
        if post_base != base:
            print(f'  plan base changed: {base!r} -> {post_base!r}', flush=True)
        if set(post_names) != set(names):
            added = set(post_names) - set(names)
            removed = set(names) - set(post_names)
            print(f'  plan names changed: +{len(added)} -{len(removed)}', flush=True)
            if added:
                print('    added:', ', '.join(sorted(added)[:10]), flush=True)
            if removed:
                print('    removed:', ', '.join(sorted(removed)[:10]), flush=True)
        raise UpdateError('Installation changed during QA (see details above); service not stopped')
    data_bytes = sum(p.stat().st_size for p in (APP / 'data').rglob('*') if p.is_file())
    require_space(backup, data_bytes + BACKUP_MARGIN)
    require_space(APP.parent, BACKUP_MARGIN)
    stopped = False
    records = None
    started_new = False
    try:
        print('Stopping creator and its children for a cold backup', flush=True)
        stopped = True
        stop_service()
        # Do not copy files while a separate backup is reading the SQLite databases.
        for _ in range(60):
            if subprocess.run(['systemctl', 'is-active', '--quiet', 'bot-creator-backup.service']).returncode != 0:
                break
            time.sleep(1)
        else:
            raise UpdateError('Existing backup is still running')
        require(plan(source, APP, manifest) == (base, names), 'Source changed before backup')
        require((APP / '.env').read_bytes().decode('utf-8') == env_text, 'Environment changed before backup')
        # Once the old process has stopped, a competing listener must not hold the target port.
        require(not port or port_available(port), 'Mini App port is not free after stopping creator')
        records = backup_files(APP, backup, names)
        backup_data(APP, backup)
        print('Backup verified; installing source, preserving .env', flush=True)
        install_files(source, APP, names, account, records)
        require(runtime_hash(APP) == manifest['runtime'], 'Installed runtime checksum mismatch')
        require(not plan(source, APP, manifest)[1], 'Installed release checksum mismatch')
        try:
            audit = subprocess.run(['runuser', '-u', USER, '--', str(APP / '.venv/bin/python'),
                                    '-B', '-m', 'creator.emoji_audit'], cwd=APP, timeout=32, stderr=subprocess.DEVNULL)
            if audit.returncode:
                print('Telegram emoji verification pending. Automatic retry enabled.', flush=True)
        except (OSError, subprocess.TimeoutExpired):
            print('Telegram unavailable. Automatic retry enabled.', flush=True)
        started_new = True  # even a failed systemctl start may have run migrations or financial jobs
        run(['systemctl', 'start', SERVICE])
        health(port, RELEASE)
        print(f'Update {RELEASE} installed. Backup: {backup}', flush=True)
        if port:
            print(f'Mini App: {MINIAPP_URL} (loopback port {port})', flush=True)
    except BaseException:
        if stopped:
            try:
                stop_service()
                if (started_new and original_runtime != manifest['runtime']
                        and original_runtime not in ROLLBACK_SAFE_RUNTIMES):
                    # Earlier releases may have applied cumulative schema / financial changes.
                    # Never restore old DBs or downgrade older code after possible live writes.
                    print('Service stopped for manual recovery: new code may have changed live financial data.', flush=True)
                else:
                    if records is not None:
                        restore_code(APP, backup, records)
                    run(['systemctl', 'start', SERVICE])
                    if original_runtime in ROLLBACK_SAFE_RUNTIMES:
                        health(port, ROLLBACK_SAFE_RUNTIMES[original_runtime])
                    print('Previous source restored; live database NOT rolled back.', flush=True)
            except BaseException:
                print(f'Automatic recovery failed. Inspect service and private backup: {backup}', flush=True)
        raise
    public_status(port)


def interrupted(signum, frame):
    raise UpdateError('Update interrupted')


def console_link(bid, manifest):
    require(os.geteuid()==0,'Нужен sudo для запуска от имени службы.')
    require(0<bid<2**63,"Неверный номер бота.")
    require(all(os.isatty(fd) for fd in (0,1,2)), "Подключение доступно только из личного терминала.")
    require(APP.is_dir() and not APP.is_symlink() and APP.resolve()==APP,'Unsupported installation path')
    require(runtime_hash(APP)==manifest["runtime"],'Сначала установите обновление 7Б.8.')
    require(safe_path(APP,"data/creator.db").is_file() and safe_path(APP,".env").is_file(),"Нет базы Креатора или .env")
    safe_path(APP,"data/.owner_payout_key")
    py=APP/".venv/bin/python"
    require(py.is_file(),"Нет окружения Креатора.")
    launch=("import sys; sys.path.insert(0,'.'); from creator.rs29_console import main; "
            "raise SystemExit(main(int(sys.argv[1])))")
    command=["runuser","-u",USER,"--","env","-i","PATH=/usr/bin:/bin","LANG=C.UTF-8",f"HOME={APP}",
             str(py),"-B","-I","-X","utf8","-c",launch,str(bid)]
    return subprocess.run(command,cwd=APP,check=False).returncode


def offer_support():
    # Keep optional setup outside the update/rollback critical section.
    if not os.isatty(0) or not os.isatty(1):
        return
    try:
        subprocess.run(["runuser", "-u", USER, "--", "env", "-i", "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
                        str(APP / ".venv/bin/python"), "-B", "-m", "creator.support_link"],
                       cwd=APP, check=True, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, KeyboardInterrupt):
        print("Обновление завершено. Проверьте подключение в разделе «Помощь разработчика».")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--connect', type=int, metavar='BOT_ID')
    mode.add_argument('--diagnose', action='store_true')
    mode.add_argument('--full', action='store_true', help='Install with original deployment tests')
    args = parser.parse_args()
    try:
        manifest = load_release(args.source)
        if args.connect is not None:
            return console_link(args.connect, manifest)
        if args.check:
            print(f'Payload OK: release {RELEASE}, {len(manifest["files"]) + 1} files. No server changes.')
        elif args.diagnose:
            require(APP.is_dir() and not APP.is_symlink() and APP.resolve() == APP, 'Unsupported installation path')
            plan(args.source, APP, manifest, verbose=True)
            print('Source compatibility OK. No server changes. Service configuration has not been checked.')
        else:
            signal.signal(signal.SIGTERM, interrupted)
            signal.signal(signal.SIGHUP, interrupted)
            apply(args.source, manifest, full=args.full)
            offer_support()
    except (UpdateError, OSError, subprocess.SubprocessError, tarfile.TarError, EOFError,
            ValueError, KeyError, KeyboardInterrupt) as exc:
        if isinstance(exc, UpdateError):
            print(f'UPDATE ABORTED: {exc}')
        else:
            # Avoid echoing environment, provider errors or tokens.
            print(f'UPDATE ABORTED: {type(exc).__name__}. Check private QA log / backup path above.')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
