"""Turn a real request captured from a coaching app into a working recipe.

Two accepted inputs:
  * a cURL command copied from the app / devtools / HTTP Toolkit
  * a .har file exported from devtools / HTTP Toolkit / Charles

The builder picks the request that actually carries the files, works out where the
batch id sits in the URL, where the item list lives in the response, and which
keys hold the title / video / pdf. Result: a JSON recipe the bot can run.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlparse

from app.services.deepscan import (
    TITLE_KEYS,
    find_items_path,
    looks_media_url,
    media_hits,
)
from app.utils.http import FetchError, get_text
from app.utils.text import jget, slug

log = logging.getLogger(__name__)

AUTH_HEADERS = (
    "authorization", "x-api-key", "x-auth-token", "x-access-token", "token",
    "access-token", "auth", "api-key", "x-token",
)
LOGIN_HINTS = ("login", "signin", "sign-in", "auth/login", "authenticate", "token")
SKIP_HEADERS = {
    "host", "content-length", "connection", "accept-encoding", "user-agent",
    "content-type", "accept", "accept-language", "origin", "referer", "cookie",
}


@dataclass
class Call:
    url: str
    method: str = "GET"
    headers: dict[str, str] = field(default_factory=dict)
    body: str = ""
    response: str = ""

    @property
    def json_body(self) -> Any:
        return _load_json(self.body)

    @property
    def json_reply(self) -> Any:
        return _load_json(self.response)


# --------------------------------------------------------------------- inputs
def _load_json(text: str) -> Any:
    if not text or not text.strip():
        return None
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None


def parse_curl(command: str) -> Optional[Call]:
    text = (command or "").strip()
    if "curl" not in text[:40].lower():
        return None
    text = re.sub(r"\\\r?\n", " ", text)
    text = text.replace("\r", " ").replace("\n", " ")
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    if tokens and tokens[0].lower().endswith("curl"):
        tokens = tokens[1:]

    headers: dict[str, str] = {}
    body = ""
    method = ""
    url = ""
    skip_next = False
    for idx, token in enumerate(tokens):
        if skip_next:
            skip_next = False
            continue
        low = token.lower()
        if low in ("-h", "--header"):
            if idx + 1 < len(tokens):
                raw = tokens[idx + 1]
                if ":" in raw:
                    key, val = raw.split(":", 1)
                    headers[key.strip()] = val.strip()
                skip_next = True
        elif low in ("-x", "--request"):
            if idx + 1 < len(tokens):
                method = tokens[idx + 1].upper()
                skip_next = True
        elif low in ("-d", "--data", "--data-raw", "--data-binary", "--data-ascii"):
            if idx + 1 < len(tokens):
                body = tokens[idx + 1]
                skip_next = True
        elif low in ("-b", "--cookie"):
            if idx + 1 < len(tokens):
                headers["Cookie"] = tokens[idx + 1]
                skip_next = True
        elif low in ("-a", "--user-agent"):
            if idx + 1 < len(tokens):
                headers["User-Agent"] = tokens[idx + 1]
                skip_next = True
        elif token.startswith(("http://", "https://")) and not url:
            url = token

    if not url:
        return None
    return Call(url=url, method=method or ("POST" if body else "GET"), headers=headers, body=body)


def parse_har(text: str) -> list[Call]:
    data = _load_json(text)
    if not isinstance(data, dict):
        return []
    entries = (data.get("log") or {}).get("entries")
    if not isinstance(entries, list):
        return []

    out: list[Call] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        request = entry.get("request") or {}
        response = entry.get("response") or {}
        url = str(request.get("url") or "")
        if not url.startswith("http"):
            continue
        if int(response.get("status") or 200) >= 400:
            continue
        headers = {
            str(h.get("name")): str(h.get("value"))
            for h in request.get("headers") or []
            if isinstance(h, dict) and h.get("name")
        }
        post = request.get("postData") or {}
        body = str(post.get("text") or "")
        content = response.get("content") or {}
        reply = str(content.get("text") or "")
        out.append(
            Call(
                url=url,
                method=str(request.get("method") or "GET").upper(),
                headers=headers,
                body=body,
                response=reply,
            )
        )
    return out


async def hydrate_calls(calls: list[Call], session: Any, *, max_calls: int = 12) -> list[Call]:
    """Replay captured requests that carry no response body.

    A "Copy as cURL" gives you the request but never the reply, so the bot sends it
    once more itself and keeps the JSON that comes back. HAR files already carry the
    reply, so those are left untouched.
    """
    for call in calls[:max_calls]:
        if call.response or not call.url.lower().startswith(("http://", "https://")):
            continue
        headers = {
            str(k): str(v) for k, v in (call.headers or {}).items()
            if str(k).lower() not in {"content-length", "host", "accept-encoding"}
        }
        try:
            body, _ = await get_text(
                session,
                call.url,
                headers=headers or None,
                data=call.body or None,
                method=(call.method or "GET").upper(),
            )
        except (FetchError, asyncio.TimeoutError, OSError) as exc:
            log.info("could not replay %s: %s", call.url, exc)
            continue
        call.response = body
    return calls


# --------------------------------------------------------------------- build
def build_recipe(
    site_id: str,
    calls: list[Call],
    batch_url: str = "",
    name: str = "",
) -> Optional[dict[str, Any]]:
    scored: list[tuple[int, Call]] = []
    for call in calls:
        reply = call.json_reply
        if reply is None:
            continue
        score = len(media_hits(reply, max_hits=400))
        if score:
            # a JSON list endpoint beats an HTML player page
            scored.append((score, call))
    if not scored:
        return None
    scored.sort(key=lambda pair: pair[0], reverse=True)
    call = scored[0][1]
    payload = call.json_reply

    parsed = urlparse(call.url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    batch_id = _batch_id_from(batch_url) if batch_url else ""

    path = parsed.path or "/"
    query = parse_qsl(parsed.query, keep_blank_values=True)
    id_spec: dict[str, Any] = {"last_path": True}

    if batch_id:
        if batch_id in path:
            path = path.replace(batch_id, "{batch_id}")
            id_spec = {"regex": r"([A-Za-z0-9_-]{3,})/?$", "last_path": True}
        else:
            new_query = []
            matched_key = ""
            for key, val in query:
                if val == batch_id and not matched_key:
                    matched_key = key
                    new_query.append((key, "{batch_id}"))
                else:
                    new_query.append((key, val))
            if matched_key:
                id_spec = {"query": matched_key}
            query = new_query
    elif "{batch_id}" not in path:
        # the endpoint is not batch-specific (e.g. /api/my-courses) — nothing to fill
        id_spec = {"last_path": True}

    items_path = find_items_path(payload) or _guess_items_path(payload)
    if not items_path:
        return None

    mapping = _build_map(payload, items_path)
    if not mapping.get("video") and not mapping.get("pdf") and not mapping.get("url"):
        return None

    auth_header = _auth_header(call.headers)
    recipe: dict[str, Any] = {
        "id": site_id,
        "name": name or site_id.upper(),
        "match": sorted({parsed.netloc, parsed.netloc.replace("api.", "")} - {""}),
        "base": base,
        "_note": "Generated by /learn from a captured request. Edit freely; the bot reloads it on restart.",
        "auth": {
            "required": bool(auth_header or call.headers.get("Cookie")),
            "hint": f"Send /token {site_id} <token> if the token expires.",
        },
        "batch": {
            "method": call.method,
            "path": path + (("?" + urlencode(query)) if query else ""),
            "id": id_spec,
            "items_path": items_path,
            "map": mapping,
            "headers": {
                k: v for k, v in call.headers.items()
                if k.lower() not in SKIP_HEADERS and k.lower() not in AUTH_HEADERS and k.lower() != "cookie"
            },
        },
    }

    if auth_header:
        header_name, value = auth_header
        template = "Bearer {token}" if value.lower().startswith("bearer ") else "{token}"
        recipe["auth"]["header"] = header_name
        recipe["auth"]["value"] = template

    cookies = call.headers.get("Cookie")
    if cookies:
        recipe["auth"]["required"] = True
        recipe["auth"]["cookie_hint"] = "Send /cookie %s <cookie string>" % site_id

    body_json = call.json_body if call.method != "GET" else None
    if isinstance(body_json, dict):
        filled = _fill_body(body_json, batch_id)
        recipe["batch"]["json"] = filled

    title_path = _title_path(payload)
    if title_path:
        recipe["batch"]["title_path"] = title_path

    next_path = _next_path(payload)
    if next_path:
        recipe["batch"]["pagination"] = {"next_path": next_path, "max_pages": 20}

    login = _login_spec(calls, base)
    if login:
        recipe["auth"]["login"] = login
        recipe["auth"]["required"] = True

    return recipe


def _batch_id_from(url: str) -> str:
    parsed = urlparse(url)
    values = dict(parse_qsl(parsed.query))
    for key in ("batch_id", "batchId", "id", "bid", "course_id", "courseId", "batch"):
        if values.get(key):
            return str(values[key])
    tail = parsed.path.rstrip("/").split("/")[-1]
    if tail and not tail.lower().endswith((".html", ".php", ".aspx")):
        return tail
    return ""


def _guess_items_path(payload: Any) -> str:
    """Fallback: first list of dicts anywhere."""
    best = ("", 0)

    def walk(node: Any, trail: list[str], depth: int) -> None:
        nonlocal best
        if depth > 8:
            return
        if isinstance(node, dict):
            for key, val in node.items():
                walk(val, trail + [str(key)], depth + 1)
        elif isinstance(node, list):
            dicts = [x for x in node if isinstance(x, dict)]
            if len(dicts) > best[1]:
                best = (".".join(trail), len(dicts))
            for val in node:
                walk(val, trail, depth + 1)

    walk(payload, [], 0)
    return best[0] if best[1] else ""


def _first_item(payload: Any, items_path: str) -> dict[str, Any]:
    got = jget(payload, items_path)
    if isinstance(got, dict):
        got = list(got.values())
    if isinstance(got, list):
        for entry in got:
            if isinstance(entry, dict):
                return entry
    return {}


def _build_map(payload: Any, items_path: str) -> dict[str, Any]:
    item = _first_item(payload, items_path)
    mapping: dict[str, Any] = {}

    for key in TITLE_KEYS:
        if isinstance(item.get(key), str) and item.get(key).strip():
            mapping["title"] = [key]
            break
    for key in ("subject", "subject_name", "subjectName", "section"):
        if isinstance(item.get(key), str) and item.get(key).strip():
            mapping["section"] = [key]
            break
    for key in ("chapter", "chapter_name", "chapterName", "topic"):
        if isinstance(item.get(key), str) and item.get(key).strip():
            mapping["chapter"] = [key]
            break

    hits = media_hits(item, max_hits=50, max_depth=6)
    video_hit = next((h for h in hits if h.kind == "video"), None)
    pdf_hit = next((h for h in hits if h.kind in {"pdf", "other"}), None)
    if not video_hit and hits:
        video_hit = hits[0]

    if video_hit:
        mapping["video"] = [video_hit.path]
    if pdf_hit and pdf_hit is not video_hit:
        mapping["pdf"] = [pdf_hit.path]
    if not video_hit and not pdf_hit:
        for key in ("url", "file", "link"):
            if isinstance(item.get(key), str):
                mapping["url"] = [key]
                break
    return mapping


def _fill_body(body: Any, batch_id: str, depth: int = 0) -> Any:
    if depth > 5:
        return body
    if isinstance(body, str):
        if batch_id and body == batch_id:
            return "{batch_id}"
        return body
    if isinstance(body, dict):
        return {k: _fill_body(v, batch_id, depth + 1) for k, v in body.items()}
    if isinstance(body, list):
        return [_fill_body(v, batch_id, depth + 1) for v in body]
    if isinstance(body, int) and batch_id.isdigit() and body == int(batch_id):
        return "{batch_id}"
    return body


def _auth_header(headers: dict[str, str]) -> Optional[tuple[str, str]]:
    for key, val in headers.items():
        if key.lower() in AUTH_HEADERS and val:
            return key, val
    return None


def _title_path(payload: Any) -> str:
    for path in ("data.title", "data.name", "data.batch_name", "result.title", "title", "name", "batch_name"):
        val = jget(payload, path)
        if isinstance(val, str) and val.strip() and not val.startswith("http"):
            return path
    return ""


def _next_path(payload: Any) -> str:
    found = {"path": ""}

    def walk(node: Any, trail: list[str], depth: int) -> None:
        if depth > 6 or found["path"]:
            return
        if isinstance(node, dict):
            for key, val in node.items():
                if key.lower() in {"next", "next_page", "nextpage", "next_url", "nexturl"}:
                    if isinstance(val, str) and val.startswith(("http", "/")):
                        found["path"] = ".".join(trail + [str(key)])
                        return
                walk(val, trail + [str(key)], depth + 1)
        elif isinstance(node, list):
            for val in node:
                walk(val, trail, depth + 1)

    walk(payload, [], 0)
    return found["path"]


def _login_spec(calls: list[Call], base: str) -> Optional[dict[str, Any]]:
    best: Optional[tuple[int, Call, dict[str, Any]]] = None
    for call in calls:
        if call.method != "POST":
            continue
        low = call.url.lower()
        if not any(hint in low for hint in LOGIN_HINTS):
            continue
        body = call.json_body
        if not isinstance(body, dict):
            continue
        user_key = next((k for k in body if any(w in k.lower() for w in ("user", "email", "phone", "mobile", "login"))), "")
        pass_key = next((k for k in body if "pass" in k.lower()), "")
        reply = call.json_reply
        if reply is None:
            continue
        token_path = _token_path(reply)
        if not token_path:
            continue
        score = 2 + (1 if user_key else 0) + (1 if pass_key else 0)
        if best is None or score > best[0]:
            spec = {
                "method": "POST",
                "path": urlparse(call.url).path or "/",
                "json": {
                    user_key or "username": "{username}",
                    pass_key or "password": "{password}",
                },
                "token_path": token_path,
            }
            for key, val in body.items():
                if key not in spec["json"] and isinstance(val, (str, int, bool)):
                    spec["json"][key] = val
            best = (score, call, spec)
    return best[2] if best else None


def _token_path(reply: Any, depth: int = 0, trail: str = "") -> str:
    if depth > 5:
        return ""
    if isinstance(reply, dict):
        for key, val in reply.items():
            path = f"{trail}.{key}" if trail else str(key)
            if isinstance(val, str) and "token" in key.lower() and len(val) >= 8:
                return path
            if isinstance(val, (dict, list)):
                got = _token_path(val, depth + 1, path)
                if got:
                    return got
        for key, val in reply.items():
            path = f"{trail}.{key}" if trail else str(key)
            if isinstance(val, str) and len(val) >= 24 and re.fullmatch(r"[A-Za-z0-9._\-]+", val):
                return path
            if isinstance(val, (dict, list)):
                got = _token_path(val, depth + 1, path)
                if got:
                    return got
    elif isinstance(reply, list):
        for val in reply:
            got = _token_path(val, depth + 1, trail)
            if got:
                return got
    return ""


# --------------------------------------------------------------------- output
def recipe_summary(recipe: dict[str, Any]) -> str:
    batch = recipe.get("batch") or {}
    mapping = batch.get("map") or {}
    lines = [
        f"site id: <code>{recipe.get('id')}</code>",
        f"base: <code>{recipe.get('base')}</code>",
        f"endpoint: <code>{batch.get('method', 'GET')} {batch.get('path', '')}</code>",
        f"items at: <code>{batch.get('items_path', '?')}</code>",
        f"title: <code>{', '.join(mapping.get('title') or ['-'])}</code>",
        f"video: <code>{', '.join(mapping.get('video') or ['-'])}</code>",
        f"pdf: <code>{', '.join(mapping.get('pdf') or ['-'])}</code>",
    ]
    if recipe.get("auth", {}).get("header"):
        lines.append(f"auth header: <code>{recipe['auth']['header']}</code>")
    if recipe.get("auth", {}).get("login"):
        lines.append("login endpoint: <code>detected</code>")
    return "\n".join(lines)


def safe_site_id(raw: str) -> str:
    return slug(raw.lower().strip(), fallback="site", max_len=24).replace(" ", "_")
