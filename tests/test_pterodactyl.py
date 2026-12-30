from unittest.mock import AsyncMock, patch

import pytest

import main
from creator import miniapp
from creator.config import Config, load_config


@pytest.fixture(autouse=True)
def panel(monkeypatch):
    for name in ("ADMIN_IDS", "BOT_TOKEN", "CHILD_RUNTIME", "PTERO_CHECK_ONLY", "SERVER_PORT",
                 "MINIAPP_PORT", "MINIAPP_URL", "PTERO_PRIVATE_PROXY"):
        monkeypatch.delenv(name, raising=False)


def test_settings(tmp_path, monkeypatch):
    env = tmp_path / "creator.env"
    env.write_text("BOT_TOKEN=11:fake\nADMIN_IDS=42, 43\nMINIAPP_URL=https://example.org/miniapp/\n")
    monkeypatch.setenv("SERVER_PORT", "8080")
    monkeypatch.setenv("BOT_TOKEN", "12:panel")
    assert not main.settings(tmp_path)
    cfg = load_config(env)
    assert cfg.bot_token == "12:panel" and cfg.admin_ids == {42, 43}
    assert cfg.child_runtime == "shared" and cfg.miniapp_port == 8080


def test_existing_install(tmp_path):
    env = tmp_path / ".env"
    env.write_text("BOT_TOKEN=11:fake\nADMIN_IDS=42\nCHILD_RUNTIME=process\n")
    assert not main.settings(tmp_path)
    assert load_config(env).child_runtime == "process"
    (tmp_path / "creator.env").touch()
    with pytest.raises(SystemExit, match="один файл"):
        main.settings(tmp_path)


@pytest.mark.parametrize("admin", ["", "-43", "42,abc", "4 2"])
def test_invalid_admin(tmp_path, monkeypatch, admin):
    monkeypatch.setenv("BOT_TOKEN", "11:fixture")
    monkeypatch.setenv("ADMIN_IDS", admin)
    with pytest.raises(SystemExit, match="ADMIN_IDS"):
        main.settings(tmp_path)


def test_no_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "fixture-secret")
    with pytest.raises(SystemExit, match="BOT_TOKEN") as error:
        main.settings(tmp_path)
    assert "fixture-secret" not in str(error.value)
    monkeypatch.setenv("PTERO_CHECK_ONLY", "1")
    assert main.settings(tmp_path)


@pytest.mark.parametrize("flag,host", [("0", "127.0.0.1"), ("1", "0.0.0.0")])
async def test_private_proxy(monkeypatch, flag, host):
    monkeypatch.setenv("PTERO_PRIVATE_PROXY", flag)
    cfg = Config(miniapp_port=8080, miniapp_url="https://example.org/miniapp/")
    with patch.object(miniapp, "make_app"), patch.object(miniapp.web, "AppRunner", return_value=AsyncMock()), \
            patch.object(miniapp.web, "TCPSite", return_value=AsyncMock()) as site:
        runner = await miniapp.start(None, cfg, None)
        site.assert_called_once_with(runner, host, 8080)
