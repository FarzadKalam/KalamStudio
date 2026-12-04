"""Text provider routing. Bare model IDs retain the existing AvalAI route."""
from __future__ import annotations

import json
import os
import re
import urllib.request
import uuid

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
