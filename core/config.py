"""Configuração local; senha armazenada no cofre de credenciais do Windows."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = DATA_DIR / "config.json"
KEYRING_SERVICE = "MonitorEmailContabilidadeYahoo"
DEFAULT_EMAIL = "aupostolaercio@yahoo.com.br"
DEFAULTS: dict[str, Any] = {
    "email": DEFAULT_EMAIL,
    "initial_import_limit": 100,
    "auto_sync_enabled": True,
    "auto_sync_interval_minutes": 15,
    "auto_manage_read_status": True,
    "ollama_enabled": False,
    "ollama_model": "llama3.2:3b",
}


def ensure_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> dict[str, Any]:
    ensure_data_dir()
    if not CONFIG_PATH.exists():
        return DEFAULTS.copy()
    try:
        with CONFIG_PATH.open("r", encoding="utf-8") as file:
            data = json.load(file)
        merged = DEFAULTS.copy()
        if isinstance(data, dict):
            merged.update(data)
        merged["email"] = str(merged.get("email", DEFAULT_EMAIL)).strip()
        merged["initial_import_limit"] = max(10, min(int(merged.get("initial_import_limit", 100)), 500))
        merged["auto_sync_enabled"] = bool(merged.get("auto_sync_enabled", True))
        merged["auto_sync_interval_minutes"] = max(5, min(int(merged.get("auto_sync_interval_minutes", 15)), 120))
        merged["auto_manage_read_status"] = bool(merged.get("auto_manage_read_status", True))
        merged["ollama_enabled"] = bool(merged.get("ollama_enabled", False))
        merged["ollama_model"] = str(merged.get("ollama_model", "llama3.2:3b")).strip() or "llama3.2:3b"
        return merged
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return DEFAULTS.copy()


def update_config(**updates: Any) -> dict[str, Any]:
    current = load_config()
    current.update(updates)
    current["email"] = str(current.get("email", DEFAULT_EMAIL)).strip()
    current["initial_import_limit"] = max(10, min(int(current.get("initial_import_limit", 100)), 500))
    current["auto_sync_enabled"] = bool(current.get("auto_sync_enabled", True))
    current["auto_sync_interval_minutes"] = max(5, min(int(current.get("auto_sync_interval_minutes", 15)), 120))
    current["auto_manage_read_status"] = bool(current.get("auto_manage_read_status", True))
    current["ollama_enabled"] = bool(current.get("ollama_enabled", False))
    current["ollama_model"] = str(current.get("ollama_model", "llama3.2:3b")).strip() or "llama3.2:3b"
    ensure_data_dir()
    temp_path = CONFIG_PATH.with_suffix(".tmp")
    with temp_path.open("w", encoding="utf-8") as file:
        json.dump(current, file, ensure_ascii=False, indent=2)
    temp_path.replace(CONFIG_PATH)
    return current


def save_config(email: str, initial_import_limit: int = 100, **preferences: Any) -> None:
    update_config(email=email, initial_import_limit=initial_import_limit, **preferences)


def get_saved_password(email: str) -> str | None:
    try:
        import keyring
        return keyring.get_password(KEYRING_SERVICE, email)
    except Exception:
        return None


def save_password(email: str, password: str) -> None:
    import keyring
    keyring.set_password(KEYRING_SERVICE, email, password)


def delete_password(email: str) -> None:
    import keyring
    try:
        keyring.delete_password(KEYRING_SERVICE, email)
    except keyring.errors.PasswordDeleteError:
        pass
