"""Monitor local do usuário Windows. Executa ciclos sem depender de uma sessão Streamlit."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path

from . import scheduled_sync, storage
from .config import BASE_DIR


@contextmanager
def worker_lock():
    """Uma conexão exclusiva por instalação. O Windows libera o arquivo ao sair."""
    storage.DATA_DIR.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(storage.DATA_DIR / "background.lock", timeout=0)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            yield False
        else:
            yield True


def background_active() -> bool:
    with worker_lock() as acquired:
        return not acquired


def stop_file() -> Path:
    return storage.DATA_DIR / "background.stop"


def worker_error() -> str:
    try:
        return (storage.DATA_DIR / "background.log").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def watch() -> None:
    with worker_lock() as acquired:
        if not acquired:
            return
        log = storage.DATA_DIR / "background.log"
        while not stop_file().exists():
            try:
                scheduled_sync.main()
                if log.exists():
                    log.unlink(missing_ok=True)
            except Exception as exc:
                # O pythonw não tem console. Guarde só o tipo do erro, sem dados da caixa.
                log.write_text(
                    f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__}", encoding="utf-8"
                )
            for _ in range(12):
                if stop_file().exists():
                    return
                time.sleep(5)


def launch(*args: str) -> subprocess.Popen:
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    return subprocess.Popen(
        [str(pythonw), *args], cwd=BASE_DIR, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )


def start() -> None:
    stop_file().unlink(missing_ok=True)
    if background_active():
        return
    process = launch("-m", "core.background", "run")
    for _ in range(300):
        if background_active():
            return
        if process.poll() is not None:
            break
        time.sleep(0.2)
    raise RuntimeError("O processo em segundo plano não confirmou a inicialização.")


def open_panel() -> None:
    import webbrowser
    from urllib.request import ProxyHandler, build_opener

    url = "http://127.0.0.1:8501"
    local = build_opener(ProxyHandler({}))
    process = None
    for _ in range(200):
        try:
            with local.open(url + "/_stcore/health", timeout=0.3) as response:
                if response.read(10).strip() == b"ok":
                    webbrowser.open(url)
                    return
        except OSError:
            pass
        if process is None:
            process = launch(
                "-m", "streamlit", "run", "app.py", "--server.address", "127.0.0.1",
                "--server.port", "8501", "--server.headless", "true",
                "--browser.gatherUsageStats", "false",
            )
        if process.poll() is not None:
            break
        time.sleep(0.25)
    raise RuntimeError("O painel não respondeu na porta 8501.")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["run", "start", "stop", "panel"])
    action = parser.parse_args().action
    if action == "run":
        watch()
    elif action == "start":
        start()
    elif action == "stop":
        storage.DATA_DIR.mkdir(parents=True, exist_ok=True)
        stop_file().touch()
    else:
        open_panel()
