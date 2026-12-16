from __future__ import annotations

import json
from typing import Any, Optional

from app.db import Database
from app.utils.crypto import SecretBox


def encode(secret: SecretBox, payload: dict[str, Any]) -> str:
    return secret.encrypt(json.dumps(payload, ensure_ascii=False))


def decode(secret: SecretBox, blob: Optional[str]) -> dict[str, Any]:
    if not blob:
        return {}
    raw = secret.decrypt(blob)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


async def load_creds(
    db: Database,
    secret: SecretBox,
    tg_id: int,
    adapter_id: str,
) -> dict[str, Any]:
    return decode(secret, await db.get_creds(tg_id, adapter_id))


async def download_headers(
    db: Database,
    secret: SecretBox,
    tg_id: int,
    adapter_id: str,
) -> dict[str, str]:
    """Headers that should be attached when pulling the actual files."""
    creds = await load_creds(db, secret, tg_id, adapter_id)
    headers: dict[str, str] = {}
    extra = creds.get("headers")
    if isinstance(extra, dict):
        headers.update({str(k): str(v) for k, v in extra.items()})
    token = creds.get("token")
    if token and "Authorization" not in headers:
        token = str(token)
        headers["Authorization"] = token if " " in token else f"Bearer {token}"
    cookies = creds.get("cookies")
    if isinstance(cookies, str) and cookies.strip():
        headers["Cookie"] = cookies.strip()
    elif isinstance(cookies, dict) and cookies:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    return headers


def describe_creds(creds: dict[str, Any]) -> str:
    if not creds:
        return "none"
    bits = []
    if creds.get("username"):
        bits.append(f"login: {creds['username']}")
    if creds.get("token"):
        token = str(creds["token"])
        bits.append(f"token: {token[:6]}…{token[-4:]}" if len(token) > 12 else "token: set")
    if creds.get("cookies"):
        bits.append("cookies: set")
    return " · ".join(bits) or "set"
