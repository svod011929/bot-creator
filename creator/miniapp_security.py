"""Admin-only operational snapshots, safe audit summaries and confirmed staff access changes."""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone

from creator import diagnostics as diag
from creator import staff_access as staff
from creator.db import now
from creator.ops_monitor import JOBS

PAGE = 12
SECTIONS = ('monitor', 'team', 'audit')
AUDIT_GROUPS = {
    'access': ('staff_access',),
    'config': ('price', 'settings', 'platform_config', 'integration_key_save', 'integration_key_remove'),
    'clients': ('crm_stage', 'crm_orders', 'crm_note', 'ban', 'unban'),
    'bots': ('bot_start', 'bot_stop', 'bot_delete', 'restart_all', 'broadcast_bots', 'broadcast_bots_done',
             'selected_restart_error', 'selected_stop_error', 'selected_delete_error',
             'mass_restart_error', 'mass_stop_error', 'mass_delete_error', 'cleanup_run'),
    'finance': ('balance', 'finance_cash', 'finance_import'),
    'operations': ('ops_alerts',),
}
AUDIT_LABELS = {
    'staff_access': 'Права сотрудника', 'price': 'Тариф', 'settings': 'Настройка',
    'platform_config': 'Правило допуска', 'integration_key_save': 'Настройка интеграции',
    'integration_key_remove': 'Удаление настройки интеграции', 'crm_stage': 'CRM: статус',
    'crm_orders': 'CRM: допуск заказов', 'crm_note': 'CRM: отметка', 'ban': 'Блокировка', 'unban': 'Разблокировка',
    'bot_start': 'Запуск бота', 'bot_stop': 'Остановка бота', 'bot_delete': 'Удаление бота',
    'restart_all': 'Перезапуск ботов', 'broadcast_bots': 'Рассылка по ботам', 'balance': 'Корректировка баланса',
    'finance_cash': 'Денежный поток', 'finance_import': 'Импорт выписки',
    'broadcast_bots_done': 'Итог рассылки', 'cleanup_run': 'Очистка',
    'selected_restart_error': 'Перезапуск выбранных ботов', 'selected_stop_error': 'Остановка выбранных ботов',
    'selected_delete_error': 'Удаление выбранных ботов', 'mass_restart_error': 'Массовый перезапуск',
    'mass_stop_error': 'Массовая остановка', 'mass_delete_error': 'Массовое удаление',
    'ops_alerts': 'Системные уведомления',
}
RUNTIME_ACTIONS = {'start': 'Запуск бота', 'stop': 'Остановка бота', 'restart': 'Перезапуск бота'}
RUNTIME_RESULTS = {'accepted': 'Принято; итог не записан', 'processed': 'Обработано супервизором',
                   'unknown': 'Итог не подтверждён'}


class SecurityError(ValueError):
    """Safe user-facing conflict; never includes input or secret material."""


def require_admin(cfg, actor):
    if type(actor) is not int or actor not in cfg.admin_ids:
        raise SecurityError('Нет права управлять доступом')


def _username(value):
    return '@' + value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_]{1,32}', value) else '—'


def _mask_labels(mask):
    return [label for bit, label in staff.PERMISSIONS.items() if mask & bit]


def _expiry(value):
    if value is None:
        return 'Бессрочно'
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc).strftime('%d.%m.%Y %H:%M UTC')
    except (ValueError, OverflowError, OSError):
        return 'Неизвестный срок'


def _description(mask, expires):
    return '; '.join(_mask_labels(mask)) + ' · ' + _expiry(expires) if mask else 'Без делегированных прав'


def _state(grant, user, cfg, stamp):
    if staff.reserved(cfg, grant.user_id):
        return 'protected'
    if not grant.mask:
        return 'revoked'
    if user is None or user['banned'] is None or user['banned'] != 0:
        return 'blocked'
    if not grant.active(stamp):
        return 'expired'
    return 'active'


def team(db, cfg, page):
    stamp = now()
    result = staff.grant_page(db, page)
    items = []
    for row in result.rows:
        fields = ('user_id', 'mask', 'revision', 'expires_at', 'updated_by', 'updated_at')
        grant = staff.Grant(**{key: row[key] for key in fields})
        items.append({'id': str(grant.user_id), 'username': _username(row['username']), 'state': _state(grant, row, cfg, stamp),
                      'roles': _mask_labels(grant.mask), 'until': grant.expires_at, 'updated': grant.updated_at})
    return {'page': result.page, 'pages': result.pages, 'total': result.total, 'items': items,
            'admins': len(cfg.admin_ids), 'approver_configured': bool(cfg.approver),
            'permissions': [{'bit': bit, 'label': label} for bit, label in staff.PERMISSIONS.items()]}


def inspect_staff(db, cfg, target):
    uid = staff.parse_uid(target)
    if uid is None:
        raise SecurityError('Введите корректный Telegram ID')
    user = db.one('SELECT id,username,banned FROM users WHERE id=?', uid)
    if user is None:
        raise SecurityError('Аккаунт не найден. Сотрудник должен запустить креатор')
    grant = staff.get_grant(db, uid)
    stamp = now()
    state = _state(grant, user, cfg, stamp)
    return {'title': f'Права · #{uid}', 'username': _username(user['username']), 'revision': grant.revision,
            'mask': grant.mask, 'effective_mask': staff.effective_mask(db, cfg, uid, ts=stamp),
            'state': state, 'editable': not staff.reserved(cfg, uid), 'can_grant': not user['banned'],
            'can_keep': state == 'active', 'until': grant.expires_at,
            'permissions': [{'bit': bit, 'label': label} for bit, label in staff.PERMISSIONS.items()]}


@dataclass(frozen=True)
class StaffDraft:
    target: int
    revision: int
    mask: int
    expires_at: int | None
    nonce: str
    old: str
    new: str


def preview_staff(db, cfg, actor, target, action, value, revision):
    require_admin(cfg, actor)
    data = inspect_staff(db, cfg, target)
    if data['revision'] != revision or not data['editable']:
        raise SecurityError('Аккаунт защищён или права изменились. Обновите карточку')
    uid = int(target)
    stamp = now()
    if action == 'revoke' and value == '':
        mask, expires = 0, None
    elif action == 'grant' and data['can_grant'] and (match := re.fullmatch(r'([1-9]|1[0-5]):(1d|7d|30d|forever|keep)', value)):
        mask, duration = int(match[1]), match[2]
        if duration == 'keep':
            if not data['can_keep']:
                raise SecurityError('Выберите новый срок доступа')
            expires = data['until']
        else:
            expires = staff.expiry_for(duration, stamp)
    else:
        raise SecurityError('Некорректные права или срок доступа')
    return StaffDraft(uid, revision, mask, expires, secrets.token_hex(16),
                      _description(data['mask'], data['until']), _description(mask, expires))


def confirm_staff(db, cfg, actor, draft):
    require_admin(cfg, actor)
    staff.save_grant(db, cfg, actor, draft.target, draft.mask, draft.revision, draft.expires_at)


def inspect_alerts(db):
    enabled = diag.alert_enabled(db)
    revision = db.scalar("SELECT COALESCE(MAX(id),0) FROM admin_actions WHERE action='ops_alerts'")
    return {'title': 'Системные уведомления', 'revision': revision, 'current': 'Включены' if enabled else 'Выключены',
            'effective': 'Личные сообщения главным администраторам',
            'options': [{'action': 'off' if enabled else 'on', 'value': '', 'label': 'Выключить' if enabled else 'Включить'}],
            'history': []}


@dataclass(frozen=True)
class AlertDraft:
    revision: int
    old: bool
    enabled: bool
    nonce: str


def preview_alerts(db, cfg, actor, action, value, revision):
    require_admin(cfg, actor)
    if revision != inspect_alerts(db)['revision'] or action not in ('on', 'off') or value != '':
        raise SecurityError('Настройка изменилась или запрос некорректен')
    return AlertDraft(revision, diag.alert_enabled(db), action == 'on', secrets.token_hex(16))


def confirm_alerts(db, cfg, actor, draft):
    require_admin(cfg, actor)
    with db.tx():
        if inspect_alerts(db)['revision'] != draft.revision or diag.alert_enabled(db) != draft.old:
            raise SecurityError('Настройка уже изменена. Обновите карточку')
        diag.set_alerts(db, cfg, actor, draft.enabled)


def audit(db, page, category):
    """Never select arbitrary target/detail. Unknown legacy actions receive a fixed label."""
    groups = tuple(action for actions in AUDIT_GROUPS.values() for action in actions)
    if category in AUDIT_GROUPS:
        args = AUDIT_GROUPS[category]
        where = 'WHERE action IN (' + ','.join('?' for _ in args) + ')'
    elif category == 'other':
        args = groups
        where = 'WHERE action NOT IN (' + ','.join('?' for _ in args) + ')'
    else:
        args, where = (), ''
    include_runtime = category in ('all', 'bots')
    sql = f"SELECT id,admin_id AS actor,action,created_at AS at,'admin' AS source,NULL AS result FROM admin_actions {where}"
    if include_runtime:
        sql += " UNION ALL SELECT id,actor,action,created_at AS at,'runtime' AS source,result FROM miniapp_admin_runtime_audit"
    total = db.scalar(f'SELECT COUNT(*) FROM ({sql})', *args)
    pages = max(1, (total + PAGE - 1) // PAGE)
    page = min(page, pages - 1)
    rows = db.all(f'SELECT * FROM ({sql}) ORDER BY at DESC,source DESC,id DESC LIMIT ? OFFSET ?', *args, PAGE, page * PAGE)
    items = []
    for row in rows:
        runtime = row['source'] == 'runtime'
        labels = RUNTIME_ACTIONS if runtime else AUDIT_LABELS
        result = RUNTIME_RESULTS.get(row['result'], 'Нет подтверждения результата') if runtime else 'Запись журнала'
        items.append({'actor': str(row['actor']), 'at': row['at'], 'source': 'runtime' if runtime else 'admin',
                      'action': labels.get(row['action'], 'Другая операция'), 'result': result})
    return {'page': page, 'pages': pages, 'total': total, 'items': items, 'category': category}


def monitor(db, cfg, ops=None, supervisor=None):
    queue = diag.runtime_queue(db)
    # The shared worker inventory is cached; a stale snapshot is not a stopped bot.
    shared = supervisor.shared if supervisor is not None else None
    shared_age = supervisor.shared_status_age() if shared else None
    fresh = supervisor is not None and (not shared or shared_age is not None and shared_age <= 30)
    fleet = diag.fleet(db, supervisor) if fresh else None
    jobs = ops.snapshot() if ops is not None else ()
    sockets = diag.sockets(cfg, ops) if ops is not None else {}
    providers = diag.providers(db, cfg, ops) if ops is not None else ()
    issues = diag.issues(jobs, sockets, queue) if ops is not None else {}
    pending, _, _, _ = diag.pending_page(db, 0, size=8)
    return {'observed_at': now(), 'telemetry': ops is not None, 'shared': shared, 'shared_age': shared_age,
            'fleet': None if fleet is None else {'total': fleet.total, 'desired': fleet.desired, 'live': fleet.live,
                                                 'recorded_running': fleet.recorded_running, 'missing': len(fleet.missing),
                                                 'unexpected': len(fleet.unexpected),
                                                 'recorded_missing': len(fleet.recorded_missing)},
            'jobs': [{'title': JOBS[job.key][0], 'state': job.state, 'age': job.last_age,
                      'success_age': job.success_age, 'failures': job.failures} for job in jobs],
            'sockets': [{'name': key, 'state': state} for key, state in sockets.items()],
            'listeners': None if ops is None else
            {key: key in ops.listeners for key in ('lavepay_webhook', 'unsubscribe_webhook')},
            'providers': [{'name': diag.PROVIDER_LABELS[item.key],
                           'keys': [{'label': key, 'state': state} for key, state in item.keys],
                           'approved': item.approved, 'observation': None if item.observation is None else
                           {'state': item.observation.outcome, 'age': item.observation.age}} for item in providers],
            'queue': {'total': queue.pending, 'start': queue.start, 'sync': queue.sync, 'oldest_age': queue.oldest_age,
                      'items': [{'bot_id': str(row['bot_id']), 'action': {'start': 'Запуск', 'sync': 'Синхронизация'}.get(
                          row['action'], 'Другая операция'), 'at': row['created_at']} for row in pending]},
            'issues': list(issues.values()), 'alerts': diag.alert_enabled(db)}
