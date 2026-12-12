"""Pure design policy and actual creator SQLite/file publication, without Telegram."""
from __future__ import annotations

import concurrent.futures
import copy
import json
from types import SimpleNamespace

import pytest

from child import design
from child.files import write_config
from creator import design as store
from creator.config import Config
from creator.db import DB

OWNER, OTHER = 100, 200
TOKEN = "123456789:AAEexampleexampleexampleexample12345"
ROWS = [["A", "B"], ["C", "D"], ["E", "F"]]


def changed(rows=ROWS, *, title="FAQ", text="Hello <b>&"):
    value = design.default_design(rows)
    value = design.change_design(value, rows, "first", len(value["order"]) - 1)
    value = design.change_design(value, rows, "mode", "focus")
    value = design.change_design(value, rows, "page", (0, {"title": title, "text": text}))
    return design.change_design(value, rows, "enabled")


@pytest.mark.parametrize("rows", [ROWS, [["A", "B"], ["C", "D"], ["E"]], [["A", "B"], ["C", "D"]], [["A", "B"]]])
@pytest.mark.parametrize("mode", list(design.MODES))
def test_modes_preserve_every_native_button_once(rows, mode):
    value = design.default_design(rows)
    assert design.menu_rows(rows, value) == rows
    value = design.change_design(value, rows, "first", len(value["order"]) - 1)
    value = design.change_design(value, rows, "mode", mode)
    rendered = design.menu_rows(rows, value)
    assert design.labels(rendered) == value["order"]
    assert sorted(design.labels(rendered)) == sorted(design.labels(rows))
    assert all(1 <= len(row) <= 2 for row in rendered)
    if mode == "focus":
        assert len(rendered[0]) == 1
    assert design.change_design(value, rows, "reset_order")["order"] == design.labels(rows)


def test_pages_are_optional_and_remove_last_disables():
    value = changed()
    assert design.menu_rows(ROWS, value)[-1] == [design.BTN_PAGES]
    assert design.page_text(value["pages"][0]) == "<b>FAQ</b>\n\nHello &lt;b&gt;&amp;"
    disabled = design.change_design(value, ROWS, "enabled")
    assert design.BTN_PAGES not in design.labels(design.menu_rows(ROWS, disabled))
    assert disabled["pages"] == value["pages"]
    empty = design.change_design(value, ROWS, "remove", 0)
    assert not empty["enabled"] and empty["pages"] == [None] * 3
    assert value["enabled"] and value["pages"][0]
    with pytest.raises(design.DesignError):
        design.change_design(empty, ROWS, "enabled")


@pytest.mark.parametrize("value", ["", "FAQ", "\nbody", "title\n", "a" * 49 + "\nbody", "title\n" + "x" * 1001,
                                   "title\n" + TOKEN, "title\nfoo\x00", "title\n\ud800", None])
def test_invalid_page_input(value):
    with pytest.raises(design.DesignError):
        design.parse_page(value)


def test_valid_page_multiline_plain_text():
    assert design.parse_page("FAQ\nLine one\nLine two") == {"title": "FAQ", "text": "Line one\nLine two"}
    value = design.change_design(design.default_design(ROWS), ROWS, "page", (2, design.parse_page("<FAQ>\n<script>")))
    assert design.page_text(value["pages"][2]) == "<b>&lt;FAQ&gt;</b>\n\n&lt;script&gt;"


@pytest.mark.parametrize("field,value", [("order", ["A"]), ("order", ["A", "A", "B", "C", "D", "E"]),
                                         ("order", [1, 2, 3, 4, 5, 6]), ("mode", "all-hidden"), ("enabled", 1),
                                         ("pages", [None]), ("pages", [{"title": "a", "text": "b", "url": "x"}, None, None]),
                                         ("pages", [{"title": "a\nb", "text": "b"}, None, None]), ("secret", "x")])
def test_invalid_document_values(field, value):
    candidate = design.default_design(ROWS)
    candidate[field] = value
    with pytest.raises(design.DesignError):
        design.validate_design(candidate, ROWS)


@pytest.mark.parametrize("action,arg", [("first", -1), ("first", True), ("first", 6), ("mode", None),
                                       ("page", (3, None)), ("remove", -1), ("remove", "0"), ("hidden", None)])
def test_invalid_mutation(action, arg):
    before = design.default_design(ROWS)
    with pytest.raises(design.DesignError):
        design.change_design(before, ROWS, action, arg)
    assert before == design.default_design(ROWS)


@pytest.fixture
def env(tmp_path):
    cfg = Config(data_dir=tmp_path)
    db = DB(cfg.db_path)
    sup = SimpleNamespace(bot_dir=lambda bid: cfg.bots_dir / str(bid))
    ctx = SimpleNamespace(cfg=cfg, db=db, sup=sup)
    for uid in (OWNER, OTHER):
        db.upsert_user(uid, None, "Fixture")

    def create(template="clicker", uid=OWNER):
        draft = db.create_draft(uid, template, TOKEN, "fixture_bot", "Fixture")
        bid = db.materialize_draft(draft, 200)
        path = sup.bot_dir(bid)
        write_config(path, {**{k: db.bot(bid)[k] for k in ("template", "owner_id", "token", "username")},
                            "bot_id": bid, "unrelated_key": "fixture-private-config"})
        (path / "settings.json").write_text(json.dumps({"ref_reward": 7.5, "required_channel": "@fixture",
                                                       "welcome": "Native greeting", "other": "fixture-private-setting"}))
        return bid, path

    yield ctx, create
    db.close()


def snapshot(ctx, bid, uid=OWNER):
    return store.document(ctx, uid, bid, ROWS)


def apply(ctx, bid, value, uid=OWNER):
    _template, binding, doc = snapshot(ctx, bid, uid)
    return store.publish(ctx, uid, bid, ROWS, expected=doc["revision"], binding=binding, value=value)


def test_read_and_noop_leave_files_and_db_untouched(env):
    ctx, create = env
    bid, path = create()
    before = {p.name: p.read_bytes() for p in path.iterdir()}
    changes = ctx.db.conn.total_changes
    _template, _binding, doc = snapshot(ctx, bid)
    assert doc == design.initial_document("clicker", ROWS)
    assert design.runtime_document(path, "clicker", ROWS) == doc
    assert ctx.db.conn.total_changes == changes
    assert {p.name: p.read_bytes() for p in path.iterdir()} == before
    assert apply(ctx, bid, doc["current"]) == design.INITIAL
    assert not (path / design.FILE).exists()
    assert not (path / "bot.db").exists()


def test_publish_preserves_all_other_data_and_history_is_atomic(env):
    ctx, create = env
    bid, path = create()
    before = {p.name: p.read_bytes() for p in path.iterdir()}
    row = dict(ctx.db.bot(bid))
    changes = ctx.db.conn.total_changes
    value = changed()
    revision = apply(ctx, bid, value)
    doc = snapshot(ctx, bid)[2]
    assert doc["revision"] == revision != design.INITIAL and doc["owner"] == OWNER
    assert doc["current"] == value
    assert doc["history"][0]["design"] == design.default_design(ROWS)
    assert design.runtime_document(path, "clicker", ROWS) == doc
    assert (path / design.FILE).stat().st_mode & 0o777 == 0o600
    assert ctx.db.conn.total_changes == changes and dict(ctx.db.bot(bid)) == row
    assert all((path / name).read_bytes() == raw for name, raw in before.items())
    assert not (path / "bot.db").exists()
    raw = (path / design.FILE).read_text()
    assert TOKEN not in raw and "fixture-private" not in raw and "ref_reward" not in raw
    assert apply(ctx, bid, value) == revision
    assert (path / design.FILE).read_text() == raw


def test_stale_preview_and_idempotent_current_value(env):
    ctx, create = env
    bid, path = create()
    _, binding, initial = snapshot(ctx, bid)
    value = changed()
    revision = apply(ctx, bid, value)
    with pytest.raises(design.DesignError, match="изменилось"):
        store.publish(ctx, OWNER, bid, ROWS, expected=initial["revision"], binding=binding, value=changed(title="Stale"))
    assert design.read_document(path, "clicker", ROWS)["revision"] == revision


def test_history_bound_and_restore_as_new_version(env):
    ctx, create = env
    bid, path = create()
    for i in range(12):
        apply(ctx, bid, changed(title=f"Page {i}"))
    doc = snapshot(ctx, bid)[2]
    assert len(doc["history"]) == design.HISTORY_LIMIT
    old = doc["history"][0]["design"]
    revision = apply(ctx, bid, old)
    latest = design.read_document(path, "clicker", ROWS)
    assert latest["current"] == old
    assert revision != doc["revision"]
    assert latest["history"][0]["design"] == doc["current"]


def test_concurrent_publication_one_wins(env):
    ctx, create = env
    bid, path = create()
    _, binding, initial = snapshot(ctx, bid)
    other = DB(ctx.cfg.db_path)
    second = SimpleNamespace(db=other, cfg=ctx.cfg, sup=ctx.sup)

    def run(current, name):
        try:
            store.publish(current, OWNER, bid, ROWS, expected=initial["revision"], binding=binding, value=changed(title=name))
            return True
        except design.DesignError:
            return False

    try:
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            tasks = [pool.submit(run, ctx, "One"), pool.submit(run, second, "Two")]
            assert sorted(t.result(timeout=10) for t in tasks) == [False, True]
        assert len(design.read_document(path, "clicker", ROWS)["history"]) == 1
    finally:
        other.close()


def test_failed_atomic_write_leaves_old_version_and_no_temp_files(env, monkeypatch):
    ctx, create = env
    bid, path = create()
    apply(ctx, bid, changed())
    before = (path / design.FILE).read_bytes()

    def fail(*_args):
        raise OSError("synthetic failure")

    monkeypatch.setattr("child.files.os.replace", fail)
    with pytest.raises(design.DesignError):
        apply(ctx, bid, changed(title="Other"))
    assert (path / design.FILE).read_bytes() == before
    assert not list(path.glob(".tmp-*.json"))


def test_copy_only_current_same_owner_and_template(env):
    ctx, create = env
    source, src = create()
    dest, dst = create()
    foreign, _ = create(uid=OTHER)
    wrong, _ = create(template="refbot")
    apply(ctx, source, changed(title="Old"))
    apply(ctx, source, changed(title="New"))
    binding = snapshot(ctx, dest)[1]
    value = store.copy_design(ctx, OWNER, dest, source, ROWS, binding=binding)
    assert value == changed(title="New")
    assert not (dst / design.FILE).exists()
    before = (src / design.FILE).read_bytes()
    apply(ctx, dest, value)
    assert (src / design.FILE).read_bytes() == before
    doc = snapshot(ctx, dest)[2]
    assert doc["current"] == value and len(doc["history"]) == 1
    assert "Old" not in (dst / design.FILE).read_text()
    for other in (foreign, wrong, dest, 99999):
        with pytest.raises(design.DesignError):
            store.copy_design(ctx, OWNER, dest, other, ROWS, binding=binding)


def test_transfer_hides_old_history_and_rejects_old_owner(env):
    ctx, create = env
    bid, path = create()
    apply(ctx, bid, changed(title="Old"))
    apply(ctx, bid, changed(title="Public current"))
    _, binding, doc = snapshot(ctx, bid)
    ctx.db.transfer_bot(bid, OTHER)
    config = json.loads((path / "config.json").read_text())
    config["owner_id"] = OTHER
    write_config(path, config)
    with pytest.raises(design.DesignError):
        snapshot(ctx, bid)
    with pytest.raises(design.DesignError):
        store.publish(ctx, OWNER, bid, ROWS, expected=doc["revision"], binding=binding, value=changed())
    new = snapshot(ctx, bid, OTHER)[2]
    assert not new["history"] and new["current"] == changed(title="Public current")
    apply(ctx, bid, changed(title="New owner"), OTHER)
    assert not snapshot(ctx, bid, OTHER)[2]["history"]
    assert "Old" not in (path / design.FILE).read_text()


@pytest.mark.parametrize("damage", ["config_missing", "config_mismatch", "design_corrupt", "symlink", "oversized", "deleted"])
def test_fail_closed_and_never_overwrite_unreadable_files(env, damage):
    ctx, create = env
    bid, path = create()
    if damage == "config_missing":
        (path / "config.json").unlink()
    elif damage == "config_mismatch":
        write_config(path, {"owner_id": OTHER})
    elif damage == "design_corrupt":
        (path / design.FILE).write_text("{broken")
    elif damage == "symlink":
        (path / design.FILE).symlink_to(path / "settings.json")
    elif damage == "oversized":
        (path / design.FILE).write_bytes(b"x" * (design.MAX_BYTES + 1))
    else:
        ctx.db.delete_bot(bid)
    with pytest.raises(design.DesignError):
        snapshot(ctx, bid)
    assert design.runtime_document(path, "clicker", ROWS)["current"] == design.default_design(ROWS)


@pytest.mark.parametrize("mutate", [lambda d: d.update(schema=True), lambda d: d.update(template="refbot"),
                                    lambda d: d.update(at=10**100), lambda d: d.update(history=[{}]),
                                    lambda d: d.update(revision="bad"), lambda d: d.update(owner=False)])
def test_malformed_version_envelope_falls_back(tmp_path, mutate):
    doc = design.initial_document("clicker", ROWS)
    mutate(doc)
    (tmp_path / design.FILE).write_text(json.dumps(doc))
    assert design.runtime_document(tmp_path, "clicker", ROWS) == design.initial_document("clicker", ROWS)


def test_menu_schema_change_falls_back_without_removing_native_actions(tmp_path):
    doc = design.initial_document("clicker", ROWS)
    (tmp_path / design.FILE).write_text(json.dumps(doc))
    new_rows = copy.deepcopy(ROWS) + [["G"]]
    actual = design.runtime_document(tmp_path, "clicker", new_rows)
    assert design.menu_rows(new_rows, actual["current"]) == new_rows
