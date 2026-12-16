from __future__ import annotations

import re
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from app.adapters.base import AdapterError, BaseAdapter, Ctx
from app.models import Course, Item, kind_from_url, VIDEO, PDF
from app.utils.http import FetchError, get_json
from app.utils.text import fill, jget, short


class RecipeAdapter(BaseAdapter):
    """Config-driven adapter. One JSON file per coaching platform lives in app/adapters/recipes/.

    Supports the two auth styles the bot is asked for:
      * login  -> POST username/password, read token out of the JSON reply, reuse it
      * token  -> user pasted an access token / cookie string, sent as a header
      * none   -> public endpoints, no credentials at all
    """

    def __init__(self, recipe: dict[str, Any]) -> None:
        self.recipe = recipe
        self.id = str(recipe.get("id") or "recipe")
        self.name = str(recipe.get("name") or self.id.upper())
        self.base = str(recipe.get("base") or "").rstrip("/")
        self.match_keys = [str(x).lower() for x in recipe.get("match") or []]
        auth = recipe.get("auth") or {}
        self.requires_auth = bool(auth.get("required", True))
        self.auth_hint = str(auth.get("hint") or "")
        self.description = str(recipe.get("description") or "")

    # ------------------------------------------------------------------
    def matches(self, url: str) -> bool:
        if not self.match_keys:
            return False
        low = url.lower()
        return any(key and key in low for key in self.match_keys)

    def supports_login(self) -> bool:
        return bool((self.recipe.get("auth") or {}).get("login"))

    # ------------------------------------------------------------------
    async def extract(self, url: str, creds: Optional[dict[str, Any]], ctx: Ctx) -> Course:
        batch_id = self._batch_id(url)
        if not batch_id:
            raise AdapterError(f"could not read a batch id out of that link for {self.name}")

        headers = self.headers_from_creds(creds)
        cookies = self.cookies_from_creds(creds)

        token = (creds or {}).get("token")
        if not token and creds and creds.get("username") and self.supports_login():
            token = await self._login(creds, ctx, cookies)
            if token:
                auth = self.recipe.get("auth") or {}
                header_name = str(auth.get("header") or "Authorization")
                value = str(auth.get("value") or "Bearer {token}").replace("{token}", token)
                headers[header_name] = value

        if self.requires_auth and not headers and not cookies:
            raise AdapterError(f"{self.name} needs a login or token first")

        batch = self.recipe.get("batch") or {}
        path = fill(str(batch.get("path") or ""), {"batch_id": batch_id, "base": self.base})
        target = path if path.startswith("http") else self.base + ("" if path.startswith("/") else "/") + path
        extra_headers = {str(k): str(v) for k, v in (batch.get("headers") or {}).items()}
        all_headers = {**headers, **extra_headers}
        batch_json = fill(batch.get("json"), {"batch_id": batch_id}) if batch.get("json") else None
        batch_data = fill(batch.get("data"), {"batch_id": batch_id}) if batch.get("data") else None

        items: list[Item] = []
        page = 0
        max_pages = int((batch.get("pagination") or {}).get("max_pages") or 1)
        next_url: Optional[str] = target

        while next_url and page < max_pages:
            page += 1
            try:
                payload = await get_json(
                    ctx.session,
                    next_url,
                    headers=all_headers or None,
                    cookies=cookies or None,
                    method=str(batch.get("method") or "GET"),
                    json_body=batch_json,
                    data=batch_data,
                )
            except FetchError as exc:
                if page == 1:
                    raise AdapterError(f"{self.name}: {exc}") from exc
                break

            raw_items = jget(payload, batch.get("items_path") or "data")
            if isinstance(raw_items, dict):
                raw_items = list(raw_items.values())
            if not isinstance(raw_items, list):
                raise AdapterError(
                    f"{self.name}: items_path '{(batch.get('items_path'))}' did not return a list"
                )

            items.extend(self._map_items(raw_items, batch, ctx))

            paging = batch.get("pagination") or {}
            if paging.get("next_path"):
                nxt = jget(payload, paging.get("next_path"))
                next_url = str(nxt) if isinstance(nxt, str) and nxt.startswith("http") else None
            else:
                next_url = None

        if not items:
            raise AdapterError(f"{self.name}: batch returned 0 items (empty batch or expired token)")

        title = str(jget(payload, batch.get("title_path") or "") or "") or f"{self.name} batch {batch_id}"
        return Course(title=short(title, 110), source=url, adapter=self.id, items=items)

    # ------------------------------------------------------------------
    def _batch_id(self, url: str) -> str:
        spec = (self.recipe.get("batch") or {}).get("id") or {}
        if isinstance(spec, str):
            spec = {"query": spec}
        query_key = spec.get("query")
        if query_key:
            values = parse_qs(urlparse(url).query)
            if values.get(str(query_key)):
                return str(values[str(query_key)][0])
        regex = spec.get("regex")
        if regex:
            match = re.search(str(regex), url)
            if match:
                return match.group(1) if match.groups() else match.group(0)
        if spec.get("last_path", True):
            tail = urlparse(url).path.rstrip("/").split("/")[-1]
            if tail and not tail.lower().endswith((".html", ".php", ".aspx")):
                return tail
        return ""

    async def _login(self, creds: dict[str, Any], ctx: Ctx, cookies: dict[str, str]) -> str:
        login = (self.recipe.get("auth") or {}).get("login") or {}
        path = fill(str(login.get("path") or ""), {"batch_id": ""})
        target = path if path.startswith("http") else self.base + ("" if path.startswith("/") else "/") + path
        values = {
            "username": creds.get("username"),
            "password": creds.get("password"),
            "email": creds.get("username"),
            "phone": creds.get("username"),
        }
        json_body = fill(login.get("json") or {}, values) or None
        form_body = fill(login.get("data") or {}, values) or None
        try:
            payload = await get_json(
                ctx.session,
                target,
                method=str(login.get("method") or "POST"),
                json_body=json_body,
                data=form_body,
                cookies=cookies or None,
            )
        except FetchError as exc:
            raise AdapterError(f"{self.name} login failed: {exc}") from exc

        token = jget(payload, login.get("token_path") or "token")
        if not token:
            for key in ("data", "result", "payload"):
                token = jget(payload, key) if isinstance(jget(payload, key), str) else None
                if token:
                    break
        if not token:
            raise AdapterError(f"{self.name} login failed: no token in the login response")
        return str(token)

    def _map_items(self, raw_items: list[Any], batch: dict[str, Any], ctx: Ctx) -> list[Item]:
        mapping = batch.get("map") or {}
        out: list[Item] = []
        for raw in raw_items[: ctx.cfg.max_items_per_batch]:
            if not isinstance(raw, dict):
                continue
            title = self._pick(raw, mapping.get("title")) or "untitled"
            section = str(self._pick(raw, mapping.get("section")) or "")
            chapter = str(self._pick(raw, mapping.get("chapter")) or "")

            video = self._pick(raw, mapping.get("video"))
            pdf = self._pick(raw, mapping.get("pdf"))

            if not video and not pdf and mapping.get("url"):
                single = self._pick(raw, mapping.get("url"))
                if single:
                    out.append(Item(title=str(title), url=str(single), kind=kind_from_url(str(single)),
                                    section=section, chapter=chapter, number=len(out) + 1))
                continue

            if video:
                out.append(Item(title=str(title), url=str(video), kind=VIDEO,
                                section=section, chapter=chapter, number=len(out) + 1))
            if pdf:
                pdf_title = str(title) + " (notes)" if video else str(title)
                out.append(Item(title=pdf_title, url=str(pdf), kind=PDF,
                                section=section, chapter=chapter, number=len(out) + 1))
        return out

    @staticmethod
    def _pick(raw: dict[str, Any], spec: Any) -> str:
        if not spec:
            return ""
        if isinstance(spec, str):
            val = jget(raw, spec)
            return str(val).strip() if isinstance(val, (str, int, float)) else ""
        if isinstance(spec, list):
            for path in spec:
                val = jget(raw, path)
                if isinstance(val, (str, int, float)) and str(val).strip():
                    return str(val).strip()
        return ""
