"""Navigation topology, role-specific link visibility and compact dashboard contract."""
from __future__ import annotations

from itertools import product
from types import SimpleNamespace

import pytest

from creator import admin_navigation as nav


def paths(rows):
    return {link.data for row in rows for link in row}


def reachable(groups):
    """Follow only new navigation links, not the legacy compatibility entrances."""
    found = set()
    queue = list(paths(nav.ROOT))
    while queue:
        path = queue.pop()
        if path in found:
            continue
        found.add(path)
        if path.startswith("a:g:"):
            queue.extend(paths(groups[path[4:]].rows))
    return found


LEGACY_ACTIONS = {
    "a:stats", "a:attention", "a:diag", "a:users", "a:bots", "a:botfind", "a:problems",
    "crm:open:clients", "crm:open:bots", "a:bc", "a:bcb", "a:news", "a:prices", "a:economy:7",
    "a:cash", "a:netfin", "a:obligations", "a:evidence", "a:blreview:0", "a:lave:0", "a:alog:0",
    "src:home", "a:ideas", "contest:view", "a:restartall", "a:cleanup", "cf:home",
    "a:staff:0", "a:set:gate", "a:set:reward", "a:set:cleanup", "a:set:contacts", "ik:home",
    "a:diag:providers", "a:monetization:7", "cf:scope:all",
}


@pytest.mark.parametrize("approver,tgrass,piarflow,webhooks", list(product((False, True), repeat=4)))
def test_every_existing_action_reachable_in_new_navigation(approver, tgrass, piarflow, webhooks):
    groups = nav.sections(approver=approver, tgrass=tgrass, piarflow=piarflow, webhooks=webhooks)
    found = reachable(groups)
    assert LEGACY_ACTIONS <= found
    assert "a:g:people" not in found and "a:g:tools" not in found
    assert ("a:wd:0" in found) == approver
    assert ("a:tg" in found) == tgrass
    assert ("a:pf" in found) == piarflow
    assert ("a:whhub" in found) == webhooks
    assert "a:g:maintenance" in found and "a:g:providers" in found
    assert {"a:g:clients", "a:g:bots", "a:g:fin", "a:g:integ", "a:g:bc", "a:g:system",
            "a:g:settings", "a:staff:0"} <= found


@pytest.mark.parametrize("key", ["clients", "bots", "fin", "bc", "system", "maintenance", "settings",
                                "integ", "providers", "reports", "more"])
def test_compact_sections_and_footer(key):
    groups = nav.sections(approver=True, tgrass=True, piarflow=True, webhooks=True)
    section = groups[key]
    rows = section.rows + (nav.footer(key),)
    assert len(rows) <= 6
    assert all(1 <= len(row) <= 2 for row in rows)
    links = [link for row in rows for link in row]
    assert len({link.data for link in links}) == len(links)
    assert all(1 <= len(link.data.encode()) <= 64 for link in links)
    assert sum(link.primary for link in links) <= 1
    assert "a:main" in paths(rows)
    assert all(link.data in ("a:restartall", "a:cleanup") or not link.data.endswith(":yes") for link in links)
    if key != "maintenance":
        assert not {"a:restartall", "a:cleanup"} & paths(section.rows)


def test_root_has_compact_task_navigation():
    assert nav.NAV_VERSION == "7Б.2"
    assert len(nav.ROOT) == 5
    assert [len(row) for row in nav.ROOT] == [2, 2, 2, 2, 2]
    assert len(paths(nav.ROOT)) == 10
    assert nav.ROOT[-1][-1].data == "home:main"
    assert {"a:desk:find", "a:desk:queue","a:g:more", "a:main"} <= paths(nav.ROOT)
    assert "a:wd:0" not in paths(nav.ROOT)


def test_legacy_entrances_remain_usable():
    groups = nav.sections()
    assert {"crm:home", "a:users", "a:bots", "a:attention", "a:problems", "a:botfind"} <= paths(groups["people"].rows)
    assert {"a:diag", "a:alog:0", "src:home", "a:ideas", "contest:view", "a:restartall", "a:cleanup"} <= (
        paths(groups["tools"].rows))
    assert "a:g:system" in paths((nav.footer("maintenance"),))
    assert "a:g:integ" in paths((nav.footer("providers"),))


def test_dashboard_is_compact_and_does_not_conflate_local_and_live_observations():
    fleet = SimpleNamespace(users=388, total=40, live=37, recorded_running=39, errors=1, missing=(1, 2),
                            secret="do-not-render")
    lines = nav.dashboard_lines(fleet, SimpleNamespace(pending=3), 4)
    text = "\n".join(lines)
    assert len(lines) == 4
    assert "Клиентов: <b>388</b>" in text and "Ботов: <b>40</b>" in text
    assert "По супервизору: 37" in text and "в БД running: 39" in text
    assert "ждут запуска: 2" in text and "Очередь: 3" in text and "предупреждения: 4" in text
    assert "do-not-render" not in text and "/reply" not in text and "₽" not in text
