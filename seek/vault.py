"""Credential vault for accounts SEEK is allowed to use.

Values are encrypted at rest with Fernet (AES-128-CBC + HMAC). The key comes from the
``SEEK_VAULT_KEY`` environment variable, or a key file next to the vault (mode 600) on
first run. A key file on the same disk protects against casual disclosure (backups,
screen-shares), not against someone who already controls this machine; set
``SEEK_VAULT_KEY`` from your OS keychain / password manager for real separation.

The model never sees secret values: it sees names and descriptions, and asks a tool
(``type_secret``) to type a value into an approved machine. Tool outputs are scrubbed of
secret values before they reach the model or the UI.
"""
from __future__ import annotations

import json
import os
import threading

from cryptography.fernet import Fernet

from .config import DATA_DIR

_lock = threading.Lock()


class Vault:
    def __init__(self) -> None:
        self.path = DATA_DIR / "vault.json"
        key = os.environ.get("SEEK_VAULT_KEY")
        if not key:
            kp = DATA_DIR / "vault.key"
            if not kp.exists():
                kp.write_bytes(Fernet.generate_key())
                os.chmod(kp, 0o600)
            key = kp.read_bytes().decode().strip()
        self._f = Fernet(key.encode() if isinstance(key, str) else key)

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text())

    def _save(self, data: dict) -> None:
        self.path.write_text(json.dumps(data, indent=2))
        os.chmod(self.path, 0o600)

    def set(self, name: str, value: str, description: str = "", machines: list[str] | None = None) -> None:
        with _lock:
            data = self._load()
            data[name] = {
                "value": self._f.encrypt(value.encode()).decode(),
                "description": description,
                "machines": machines or [],  # empty = usable on any enabled machine
            }
            self._save(data)

    def delete(self, name: str) -> bool:
        with _lock:
            data = self._load()
            ok = data.pop(name, None) is not None
            self._save(data)
            return ok

    def get(self, name: str) -> str | None:
        item = self._load().get(name)
        return self._f.decrypt(item["value"].encode()).decode() if item else None

    def allowed_on(self, name: str, machine_id: str) -> bool:
        item = self._load().get(name)
        return bool(item) and (not item["machines"] or machine_id in item["machines"])

    def list(self) -> list[dict]:
        return [{"name": k, "description": v.get("description", ""), "machines": v.get("machines", [])}
                for k, v in sorted(self._load().items())]

    def scrub(self, text: str) -> str:
        """Replace any secret value appearing in ``text`` with a placeholder."""
        if not text:
            return text
        for name in self._load():
            val = self.get(name)
            if val and len(val) >= 4 and val in text:
                text = text.replace(val, f"[secret:{name}]")
        return text


vault = Vault()
