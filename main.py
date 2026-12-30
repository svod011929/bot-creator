"""Pterodactyl entry point. Only the standard library is needed before setup."""
from __future__ import annotations

import hashlib
import os
import platform
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROBE = (
    "import aiogram, aiohttp, cryptography, sqlite3, child.worker, creator.__main__; "
    "from creator.rs29_mt import libraries; libraries()"
)


def settings(root: Path) -> bool:
    from creator.config import load_dotenv

    files = [root / name for name in ("creator.env", ".env") if (root / name).is_file()]
    if len(files) > 1:
        raise SystemExit("Оставьте один файл настроек в корне — creator.env или .env.")
    if files:
        load_dotenv(files[0])
    env = os.environ
    check = "--dry-run" in sys.argv[1:] or env.get("PTERO_CHECK_ONLY", "").strip() == "1"
    if not check:
        if not re.fullmatch(r"[1-9][0-9]*:[A-Za-z0-9_-]+", env.get("BOT_TOKEN", "").strip()):
            raise SystemExit("Заполните BOT_TOKEN из @BotFather в creator.env или Startup.")
        admins = env.get("ADMIN_IDS", "").split(",")
        if not all(re.fullmatch(r"[1-9][0-9]{0,18}", item.strip()) for item in admins):
            raise SystemExit("В ADMIN_IDS укажите числовой Telegram ID. Несколько ID разделите запятыми.")
    if not env.get("CHILD_RUNTIME", "").strip():
        env["CHILD_RUNTIME"] = "shared"
    if env["CHILD_RUNTIME"].strip().lower() not in ("shared", "process"):
        raise SystemExit("CHILD_RUNTIME должен быть shared или process.")
    if env.get("MINIAPP_URL", "").strip() and not env.get("MINIAPP_PORT", "").strip():
        env["MINIAPP_PORT"] = env.get("SERVER_PORT", "").strip()
    if env.get("MINIAPP_URL", "").strip():
        port = env.get("MINIAPP_PORT", "")
        if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
            raise SystemExit("Задайте выделенный Mini App порт в MINIAPP_PORT или SERVER_PORT.")
    return check


def usable(python: Path) -> bool:
    if not python.is_file():
        return False
    return subprocess.run(
        [str(python), "-Es", "-c", PROBE], cwd=ROOT, stderr=subprocess.DEVNULL,
    ).returncode == 0


def runtime() -> Path:
    import venv

    req = ROOT / "requirements.txt"
    cache = ROOT / ".ptero"
    cache.mkdir(mode=0o700, exist_ok=True)
    # Some panel images have a very small or read-only /tmp.
    scratch = cache / "tmp"
    scratch.mkdir(mode=0o700, exist_ok=True)
    os.environ["TMPDIR"] = str(scratch)
    identity = f"{sys.version}|{sys.executable}|{platform.machine()}|{ROOT}|1".encode()
    key = hashlib.sha256(identity + req.read_bytes()).hexdigest()[:20]
    folder = cache / key
    python = folder / "bin" / "python"
    marker = folder / ".ready"
    if marker.is_file() and usable(python):
        print("[Креатор] Зависимости проверены, повторная установка не требуется.", flush=True)
        return python

    print("[Креатор] Установка зависимостей в .ptero …", flush=True)
    # Use the image's pip even when ensurepip is absent. Children reuse sys.executable.
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        stage = Path(tmp) / "runtime"
        venv.EnvBuilder(with_pip=False, symlinks=True).create(stage)
        interpreter = stage / "bin" / "python"
        site = subprocess.check_output(
            [str(interpreter), "-Es", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True
        ).strip()
        install_env = {k: v for k, v in os.environ.items() if k in (
            "PATH", "HOME", "LANG", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "HTTPS_PROXY", "NO_PROXY",
        )}
        install_env.update(TMPDIR=tmp, PIP_CONFIG_FILE=os.devnull)
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--no-input", "--disable-pip-version-check",
             "--no-cache-dir", "--only-binary=:all:", "--no-compile", "--target", site, "-r", str(req)],
            env=install_env, check=True,
        )
        if not usable(interpreter):
            raise SystemExit("Не загрузились модули Креатора. Проверьте комплект файлов и образ Python 3.13.")
        (stage / ".ready").touch()
        if folder.exists():
            folder.rename(Path(tmp) / "previous")
        stage.rename(folder)
    return python


def main() -> None:
    if sys.version_info < (3, 10):
        raise SystemExit("Выберите Linux-образ Python 3.13 в Startup.")
    os.chdir(ROOT)
    os.umask(0o077)
    try:
        check = settings(ROOT)
        python = runtime()
    except (OSError, UnicodeError, subprocess.CalledProcessError, ImportError) as exc:
        raise SystemExit(
            f"Ошибка подготовки ({type(exc).__name__}). Проверьте файлы, права записи, место, "
            "доступ к PyPI и наличие pip и venv в образе Python 3.13."
        ) from None
    print("[Креатор] " + ("Самопроверка без Telegram" if check else "Запуск Telegram-бота"), flush=True)
    args = ["--dry-run"] if check else sys.argv[1:]
    os.execv(str(python), [str(python), "-Esu", "-m", "creator", *args])


if __name__ == "__main__":
    main()
