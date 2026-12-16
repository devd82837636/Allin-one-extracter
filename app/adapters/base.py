from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import aiohttp

from app.config import Config
from app.models import Course


class AdapterError(RuntimeError):
    """Raised when a batch cannot be read (no login, wrong endpoint, empty batch...)."""


@dataclass
class Ctx:
    session: aiohttp.ClientSession
    cfg: Config
    tg_id: int


class BaseAdapter:
    id: str = "base"
    name: str = "Base"
    requires_auth: bool = False
    auth_hint: str = ""
    description: str = ""

    def matches(self, url: str) -> bool:
        return False

    async def extract(
        self,
        url: str,
        creds: Optional[dict[str, Any]],
        ctx: Ctx,
    ) -> Course:
        raise NotImplementedError

    # helpers shared by subclasses -------------------------------------------
    @staticmethod
    def headers_from_creds(creds: Optional[dict[str, Any]]) -> dict[str, str]:
        out: dict[str, str] = {}
        if not creds:
            return out
        extra = creds.get("headers")
        if isinstance(extra, dict):
            out.update({str(k): str(v) for k, v in extra.items()})
        token = creds.get("token")
        if token and "Authorization" not in out:
            out["Authorization"] = token if " " in str(token) else f"Bearer {token}"
        return out

    @staticmethod
    def cookies_from_creds(creds: Optional[dict[str, Any]]) -> dict[str, str]:
        if not creds:
            return {}
        jar = creds.get("cookies")
        if isinstance(jar, dict):
            return {str(k): str(v) for k, v in jar.items()}
        if isinstance(jar, str) and jar.strip():
            out = {}
            for part in jar.replace("\n", ";").split(";"):
                if "=" in part:
                    k, v = part.split("=", 1)
                    out[k.strip()] = v.strip()
            return out
        return {}
