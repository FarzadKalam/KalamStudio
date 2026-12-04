"""Text provider routing. Bare model IDs retain the existing AvalAI route."""
from __future__ import annotations

import json
import hmac
import os
import re
import sqlite3
import time
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path

PROVIDERS = {"avalai": "AvalAI", "tars": "تارس"}


class ProviderKeyStore:
    """Private instance-owned credentials; never placed inside a served directory.

    SQLite transactions serialize changes across gateway and worker processes.
    Environment credentials remain referenced in memory, never copied to disk.
    Explicitly deleting the active key leaves the provider disabled.
    """
    def __init__(self, path: Path, environment: dict[str, str]):
        self.path, self.environment = path, environment

    @contextmanager
    def _database(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        # Create privately before SQLite can write credentials into the file.
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        os.chmod(self.path, 0o600)
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute('PRAGMA secure_delete=ON')
            connection.execute('CREATE TABLE IF NOT EXISTS provider_state (provider TEXT PRIMARY KEY, active_id TEXT, env_deleted INTEGER NOT NULL DEFAULT 0)')
            connection.execute('CREATE TABLE IF NOT EXISTS provider_keys (id TEXT PRIMARY KEY, provider TEXT NOT NULL, label TEXT NOT NULL, secret TEXT NOT NULL, created_at INTEGER NOT NULL)')
            connection.execute('CREATE INDEX IF NOT EXISTS provider_keys_provider ON provider_keys(provider)')
            connection.execute('BEGIN IMMEDIATE')
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _validate_provider(self, provider: str):
        if provider not in PROVIDERS:
            raise ValueError("سرویس‌دهنده معتبر نیست.")

    def _rows(self, connection, provider: str):
        self._validate_provider(provider)
        state = connection.execute('SELECT active_id, env_deleted FROM provider_state WHERE provider=?', (provider,)).fetchone()
        env_id = 'environment:' + provider
        rows = [dict(row) for row in connection.execute('SELECT * FROM provider_keys WHERE provider=? ORDER BY created_at,id', (provider,))]
        if self.environment.get(provider) and not (state and state['env_deleted']):
            rows.insert(0, {'id': env_id, 'provider': provider, 'label': 'کلید فعلی سرور', 'secret': self.environment[provider], 'source': 'environment', 'created_at': None})
        active_id = state['active_id'] if state else env_id
        return rows, active_id

    def resolve(self, provider: str) -> str:
        with self._database() as connection:
            rows, active_id = self._rows(connection, provider)
            return next((row['secret'] for row in rows if row['id'] == active_id), '')

    def list_providers(self) -> dict:
        with self._database() as connection:
            providers = []
            for provider, label in PROVIDERS.items():
                rows, active_id = self._rows(connection, provider)
                providers.append({'id': provider, 'label': label, 'keys': [
                    {'id': row['id'], 'label': row['label'], 'masked': '••••••••' + (row['secret'][-4:] if len(row['secret']) > 8 else ''),
                     'source': row.get('source', 'studio'), 'active': row['id'] == active_id, 'createdAt': row['created_at']}
                    for row in rows]})
            return {'providers': providers}

    def add(self, provider: str, label: str, secret: str, activate: bool):
        self._validate_provider(provider)
        if not isinstance(secret, str) or not 10 <= len(secret.strip()) <= 4096 or re.search(r'\s', secret.strip()):
            raise ValueError("کلید معتبر بدون فاصله وارد کنید.")
        secret, label = secret.strip(), str(label).strip()[:100] or 'کلید سرویس‌دهنده'
        with self._database() as connection:
            rows, active_id = self._rows(connection, provider)
            if any(hmac.compare_digest(row['secret'].encode(), secret.encode()) for row in rows):
                raise ValueError("این کلید قبلاً برای همین سرویس‌دهنده ثبت شده است.")
            key_id = str(uuid.uuid4())
            connection.execute('INSERT INTO provider_keys VALUES (?,?,?,?,?)', (key_id, provider, label, secret, int(time.time())))
            next_id = key_id if activate else (active_id if rows else None)
            connection.execute('INSERT INTO provider_state(provider,active_id) VALUES (?,?) ON CONFLICT(provider) DO UPDATE SET active_id=excluded.active_id', (provider, next_id))

    def change(self, provider: str, key_id: str, action: str) -> str | None:
        with self._database() as connection:
            rows, active_id = self._rows(connection, provider)
            row = next((row for row in rows if row['id'] == key_id), None)
            if not row:
                raise ValueError("کلید انتخاب‌شده پیدا نشد.")
            if action == 'reveal':
                return row['secret']
            if action not in {'activate', 'delete'}:
                raise ValueError("اقدام مدیریت کلید معتبر نیست.")
            if action == 'activate':
                connection.execute('INSERT INTO provider_state(provider,active_id) VALUES (?,?) ON CONFLICT(provider) DO UPDATE SET active_id=excluded.active_id', (provider, key_id))
            else:
                if row.get('source') == 'environment':
                    connection.execute('INSERT INTO provider_state VALUES (?,?,1) ON CONFLICT(provider) DO UPDATE SET env_deleted=1, active_id=excluded.active_id', (provider, None if active_id == key_id else active_id))
                else:
                    connection.execute('DELETE FROM provider_keys WHERE id=? AND provider=?', (key_id, provider))
                    connection.execute('INSERT INTO provider_state(provider,active_id) VALUES (?,?) ON CONFLICT(provider) DO UPDATE SET active_id=excluded.active_id', (provider, None if active_id == key_id else active_id))
        return None

TARS_PREFIX = "tars::"
TARS_BASE_URL = "https://api.tars.chat/v1"
AVALAI_BASE_URL = "https://api.avalai.ir/v1"
DEFAULT_TARS_MODELS = (
    "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5",
    "gpt-6-luna", "gpt-6.1-terra", "gpt-6.1-sol", "gpt-6-astra",
)


def extend_text_catalog(original: dict) -> dict:
    result = {model: {**row, "provider": "avalai", "label": f"{row['label']} · AvalAI"}
              for model, row in original.items()}
    configured = os.getenv("KALAM_TARS_TEXT_MODELS")
    models = configured.split(",") if configured is not None else DEFAULT_TARS_MODELS
    for value in models:
        model = value.strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,150}", model):
            continue
        catalog_id = TARS_PREFIX + model
        result[catalog_id] = {"id": catalog_id, "provider": "tars", "label": f"{model} · تارس"}
    return result


def resolve_text_connection(model: str, catalog: dict, avalai_key: str, tars_key: str) -> dict:
    if model not in catalog:
        raise ValueError("مدل متنی انتخاب‌شده معتبر نیست.")
    provider = catalog[model].get("provider", "avalai")
    is_tars = provider == "tars"
    key = tars_key if is_tars else avalai_key
    if not key:
        raise ValueError(f"کلید {'تارس' if is_tars else 'AvalAI'} روی سرور تنظیم نشده است.")
    return {"provider": provider, "label": "تارس" if is_tars else "AvalAI", "api_key": key,
            "base_url": TARS_BASE_URL if is_tars else AVALAI_BASE_URL,
            "model": model.removeprefix(TARS_PREFIX) if is_tars else model,
            "idempotency_key": str(uuid.uuid4())}


class _RejectRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_text_request(connection: dict, payload: dict, timeout: int):
    headers = {"Authorization": f"Bearer {connection['api_key']}", "Content-Type": "application/json"}
    if connection["provider"] == "tars":
        headers["Idempotency-Key"] = connection["idempotency_key"]
    request = urllib.request.Request(connection["base_url"] + "/chat/completions",
        data=json.dumps({**payload, "model": connection["model"]}, ensure_ascii=False).encode("utf-8"),
        method="POST", headers=headers)
    if connection["provider"] == "tars":
        return urllib.request.build_opener(_RejectRedirect()).open(request, timeout=timeout)
    return urllib.request.urlopen(request, timeout=timeout)
