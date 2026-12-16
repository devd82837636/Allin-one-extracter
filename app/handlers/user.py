from __future__ import annotations

import logging
import re

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message

from app.adapters import adapter_by_id, recipe_adapters, register_recipe, save_recipe
from app.adapters.base import AdapterError, Ctx
from app.config import Config
from app.db import Database
from app.export.txt import parse, summarize
from app.handlers.common import (
    pop_pending,
    quota_state,
    send_course_txt,
    set_pending,
)
from app.keyboards import confirm_series, menu
from app.models import Course
from app.services.creds import describe_creds, encode, load_creds, download_headers
from app.services.delivery import deliver_series, request_cancel
from app.services.extract import do_extract
from app.services.recipe_builder import (
    build_recipe,
    hydrate_calls,
    parse_curl,
    parse_har,
    recipe_summary,
    safe_site_id,
)
from app.utils.crypto import SecretBox
from app.utils.http import make_session
from app.utils.text import esc, looks_like_url, short

log = logging.getLogger(__name__)
router = Router()

HELP = (
    "<b>BatchX — batch → txt → files</b>\n\n"
    "<b>1. Extract a batch</b>\n"
    "Paste a batch link (or /extract &lt;link&gt;). The bot reads the batch and sends you a .txt "
    "where every video and every PDF is its own line.\n\n"
    "<b>2. Turn the txt back into files</b>\n"
    "Send that .txt to the bot, hit “Send all N files”, and it uploads the videos and PDFs "
    "one by one, in order.\n\n"
    "<b>3. Logins (only when the site needs one)</b>\n"
    "/login &lt;site&gt; &lt;username&gt; &lt;password&gt; — the bot logs in and keeps the token\n"
    "/token &lt;site&gt; &lt;access token&gt; — paste a bearer token\n"
    "/cookie &lt;site&gt; &lt;cookies&gt; — paste a cookie string\n"
    "/creds — what is stored · /logout &lt;site&gt; — forget it\n\n"
    "<b>Sites you can name in those commands</b>\n"
    "{sites}\n\n"
    "<b>4. A site that is not listed yet</b>\n"
    "Just paste the link: the universal reader opens the page, the JSON inside it, its XHR "
    "endpoints and the player pages, and keeps every video and PDF it finds.\n"
    "If the app is API-only (nothing on the page), teach the bot once:\n"
    "<code>/learn kgs https://app.example.com/batch/123</code> then send one cURL copied from "
    "that app (or a .har capture). The bot builds the adapter itself, tests it on the link, "
    "and keeps it.\n\n"
    "Big lectures/PDFs over the upload limit are split into ordered parts and sent anyway.\n\n"
    "/account — limits and today's usage\n"
    "/stop — stop a running series · /resume — continue the last one"
)


def _sites(adapters) -> str:
    rows = [f"• <code>{a.id}</code> — {a.name}" for a in recipe_adapters(adapters)]
    return "\n".join(rows) or "• (no recipes loaded)"


# ---------------------------------------------------------------- basics
@router.message(CommandStart())
async def cmd_start(message: Message, user, is_admin: bool, adapters):
    pending = user["status"] != "approved" and not is_admin
    text = (
        "👋 <b>BatchX</b>\n\n"
        "Paste a coaching batch link → I send back a txt with every video and PDF link, "
        "one per line.\n"
        "Send a txt back → I upload those files to you one by one, in order.\n\n"
        "Tap below to see the full flow."
    )
    if pending:
        text += "\n\n⏳ Your account is waiting for admin approval."
    await message.answer(text, reply_markup=menu(is_admin))


@router.message(Command("help"))
async def cmd_help(message: Message, adapters):
    await message.answer(HELP.format(sites=_sites(adapters)))


@router.message(Command("myid"))
async def cmd_myid(message: Message):
    await message.answer(f"Your Telegram id: <code>{message.from_user.id}</code>")


@router.message(Command("account"))
async def cmd_account(message: Message, db: Database, cfg: Config, user, is_admin: bool, secret: SecretBox):
    q = await quota_state(db, cfg, user, is_admin)
    creds = await db.list_creds(int(user["tg_id"]))
    lines: list[str] = []
    for row in creds:
        cand = await load_creds(db, secret, int(user["tg_id"]), row["adapter_id"])
        lines.append(f"• <code>{row['adapter_id']}</code> — {describe_creds(cand)}")
    cred_lines = "\n".join(lines) or "• none"
    status = "admin" if is_admin else user["status"]
    await message.answer(
        f"<b>Account</b>\n"
        f"Status: <b>{status}</b>\n"
        f"Extracts today: {q['used_extracts']}/{q['max_extracts']}\n"
        f"Files sent today: {q['used_sends']}/{q['max_sends']}\n\n"
        f"<b>Saved logins</b>\n{cred_lines}",
    )


@router.callback_query(F.data == "ui:howto")
async def cb_howto(cb: CallbackQuery, adapters):
    await cb.answer()
    await cb.message.answer(HELP.format(sites=_sites(adapters)))


@router.callback_query(F.data == "ui:usage")
async def cb_usage(cb: CallbackQuery, db: Database, cfg: Config, user, is_admin: bool):
    q = await quota_state(db, cfg, user, is_admin)
    await cb.answer()
    await cb.message.answer(
        f"📊 Extracts today: {q['used_extracts']}/{q['max_extracts']}\n"
        f"📤 Files sent today: {q['used_sends']}/{q['max_sends']}"
    )


async def _creds_text(db: Database, secret: SecretBox, tg_id: int) -> str:
    rows = await db.list_creds(tg_id)
    if not rows:
        return "🔑 No logins stored. Public links need none — everything else takes /token or /login."
    lines = ["🔑 <b>Stored logins</b>"]
    for row in rows:
        creds = await load_creds(db, secret, tg_id, row["adapter_id"])
        lines.append(f"• <code>{row['adapter_id']}</code> — {describe_creds(creds)}")
    return "\n".join(lines)


@router.message(Command("creds"))
async def cmd_creds(message: Message, db: Database, secret: SecretBox, user):
    await message.answer(await _creds_text(db, secret, int(user["tg_id"])))


@router.callback_query(F.data == "ui:creds")
async def cb_creds(cb: CallbackQuery, db: Database, secret: SecretBox, user):
    await cb.answer()
    await cb.message.answer(await _creds_text(db, secret, int(user["tg_id"])))


# ---------------------------------------------------------------- creds
@router.message(Command("token"))
async def cmd_token(message: Message, command: CommandObject, db: Database, secret: SecretBox, adapters, user):
    args = (command.args or "").split(maxsplit=1)
    if len(args) < 2:
        set_pending(message.from_user.id, "token")
        await message.answer(
            "Which site is this token for? Send: <code>&lt;site&gt; &lt;token&gt;</code>\n"
            f"Sites: {', '.join(a.id for a in recipe_adapters(adapters)) or 'none loaded'}"
        )
        return
    await _save_token(message, db, secret, adapters, user, args[0], args[1])


async def _save_token(message: Message, db, secret, adapters, user, site: str, token: str):
    adapter = adapter_by_id(adapters, site.strip().lower())
    if adapter is None or adapter.id == "public":
        await message.answer(f"Unknown site <code>{site}</code>. Use one of: "
                             f"{', '.join(a.id for a in recipe_adapters(adapters))}")
        return
    payload = {"token": token.strip()}
    await db.save_creds(int(user["tg_id"]), adapter.id, encode(secret, payload))
    await db.log_event(int(user["tg_id"]), "creds_token", adapter.id)
    await message.answer(f"✅ Token saved for <b>{adapter.name}</b>. Now paste a batch link.")


@router.message(Command("login"))
async def cmd_login(message: Message, command: CommandObject, db: Database, secret: SecretBox, adapters, user):
    args = (command.args or "").split()
    if len(args) < 3:
        set_pending(message.from_user.id, "login")
        await message.answer(
            "Send: <code>&lt;site&gt; &lt;username&gt; &lt;password&gt;</code>\n"
            f"Sites: {', '.join(a.id for a in recipe_adapters(adapters)) or 'none loaded'}"
        )
        return
    site, username, password = args[0], args[1], " ".join(args[2:])
    await _save_login(message, db, secret, adapters, user, site, username, password)


async def _save_login(message: Message, db, secret, adapters, user, site: str, username: str, password: str):
    adapter = adapter_by_id(adapters, site.strip().lower())
    if adapter is None or adapter.id == "public":
        await message.answer(f"Unknown site <code>{site}</code>. Use one of: "
                             f"{', '.join(a.id for a in recipe_adapters(adapters))}")
        return
    payload = {"username": username, "password": password}
    await db.save_creds(int(user["tg_id"]), adapter.id, encode(secret, payload))
    await db.log_event(int(user["tg_id"]), "creds_login", adapter.id)
    try:
        await message.delete()
    except Exception:  # deleting the password message is best effort
        pass
    await message.answer(f"✅ Login saved for <b>{adapter.name}</b>. Now paste a batch link.")


@router.message(Command("cookie"))
async def cmd_cookie(message: Message, command: CommandObject, db: Database, secret: SecretBox, adapters, user):
    args = (command.args or "").split(maxsplit=1)
    if len(args) < 2:
        set_pending(message.from_user.id, "cookie")
        await message.answer("Send: <code>&lt;site&gt; &lt;cookie string&gt;</code>")
        return
    adapter = adapter_by_id(adapters, args[0].strip().lower())
    if adapter is None or adapter.id == "public":
        await message.answer(f"Unknown site <code>{args[0]}</code>.")
        return
    await db.save_creds(int(user["tg_id"]), adapter.id, encode(secret, {"cookies": args[1].strip()}))
    await message.answer(f"✅ Cookies saved for <b>{adapter.name}</b>.")


@router.message(Command("logout"))
async def cmd_logout(message: Message, command: CommandObject, db: Database, user):
    site = (command.args or "").strip().lower()
    await db.delete_creds(int(user["tg_id"]), site or None)
    await message.answer("🧹 Cleared." if not site else f"🧹 Cleared <code>{site}</code>.")


# ---------------------------------------------------------------- learn a site
LEARN_HELP = (
    "<b>Teach the bot a coaching app it does not know yet</b>\n\n"
    "1) <code>/learn &lt;site id&gt; &lt;one batch link&gt;</code>\n"
    "2) Send one capture of that app:\n"
    "   • the request as cURL — in devtools → Network, right click the request → "
    "Copy → Copy as cURL\n"
    "   • or a .har file exported from devtools / HTTP Toolkit / Proxyman / Charles\n\n"
    "Pick the request whose response contains the lesson list (you will see "
    ".mp4 / .m3u8 / .pdf inside it), not the login call.\n"
    "The bot works out the endpoint, the batch id, the item list and the "
    "title/video/PDF keys, tests it on your link, and saves it.\n"
    "After that: <code>/extract &lt;site id&gt; &lt;batch link&gt;</code> works like any built-in site."
)


@router.message(Command("learn"))
async def cmd_learn(message: Message, command: CommandObject, user):
    args = (command.args or "").strip()
    if not args:
        await message.answer(LEARN_HELP)
        return
    bits = args.split(maxsplit=1)
    site = safe_site_id(bits[0])
    batch = bits[1].strip() if len(bits) > 1 else ""
    if batch and not looks_like_url(batch):
        await message.answer(
            "Usage: <code>/learn &lt;site id&gt; &lt;batch link&gt;</code> — "
            "the second part must be a link."
        )
        return
    set_pending(message.from_user.id, "learn", site=site, batch=batch)
    await message.answer(
        f"🧪 Learning <b>{esc(site)}</b>.\n\nNow send the capture: one cURL from that app "
        "(Copy as cURL) or a .har file. Choose the request that returns the lesson list."
    )


@router.callback_query(F.data == "ui:learn")
async def cb_learn(cb: CallbackQuery):
    await cb.answer()
    await cb.message.answer(LEARN_HELP)


async def _learn_from_capture(
    message: Message,
    pending: dict,
    text: str,
    db,
    cfg,
    secret,
    user,
    adapters,
    is_admin: bool,
    is_har: bool,
) -> None:
    site = safe_site_id(str(pending.get("site") or "site"))
    batch = str(pending.get("batch") or "")
    calls = parse_har(text) if is_har else [c for c in [parse_curl(text)] if c]
    if not calls:
        await message.answer(
            "🤔 I could not read that capture. Send a real cURL (starting with <code>curl</code>) "
            "or a .har file, and keep /learn &lt;site&gt; in mind."
        )
        return

    status = await message.answer("🔧 Reading that capture…")
    # "Copy as cURL" carries the request only — send it once so we can see the reply.
    if not any(call.response for call in calls):
        await status.edit_text("🔧 Sending that request once to read its response…")
        try:
            async with make_session(cfg.download_timeout) as session:
                await hydrate_calls(calls, session)
        except Exception:  # noqa: BLE001 - replay must never kill /learn
            log.exception("replay failed for %s", site)

    await status.edit_text("🔧 Building the adapter from that capture…")
    recipe = build_recipe(site, calls, batch, name=site.upper())
    if not recipe:
        await status.edit_text(
            "❌ None of the requests in that capture returned video or PDF links.\n"
            "Pick the request that loads the lesson list (open it in devtools and check the "
            "Response tab — it should contain .mp4 / .m3u8 / .pdf), then send it again."
        )
        return

    save_recipe(cfg, recipe)
    register_recipe(adapters, recipe)
    await db.log_event(int(user["tg_id"]), "recipe_saved", site)

    lines = ["✅ Adapter saved.", recipe_summary(recipe)]
    course = None
    if batch:
        try:
            creds = await load_creds(db, secret, int(user["tg_id"]), site)
            async with make_session(cfg.download_timeout) as session:
                ctx = Ctx(session=session, cfg=cfg, tg_id=int(user["tg_id"]))
                result = await do_extract(adapters, ctx, batch, creds, site)
            course = result.course
            lines.append(
                f"\nTest on your link: <b>{len(course.items)}</b> files — {esc(course.title)}"
            )
        except AdapterError as exc:
            lines.append(f"\n⚠️ Test failed: {esc(short(str(exc), 180))}")
            lines.append(
                f"The recipe is saved. Add a token with <code>/token {site} &lt;token&gt;</code> "
                "and paste the link, or send another capture."
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("learn test crashed")
            lines.append(f"\n⚠️ Test crashed: {esc(short(str(exc), 140))}")

    await status.edit_text("\n".join(lines))

    if course is not None:
        await send_course_txt(message.bot, message.chat.id, course, cfg)
        job_id = await db.create_job(int(user["tg_id"]), course.to_json())
        if await db.get_bool("series_enabled"):
            await message.answer(
                f"That txt holds {len(course.items)} links. Upload the actual files here, one by one?",
                reply_markup=confirm_series(job_id, len(course.items)),
            )


# ---------------------------------------------------------------- extract
@router.message(Command("extract"))
async def cmd_extract(message: Message, command: CommandObject, db, cfg, secret, user, adapters, is_admin):
    if not command.args:
        await message.answer("Usage: <code>/extract &lt;batch link&gt;</code>")
        return
    parts = command.args.split()
    url = next((p for p in parts if looks_like_url(p)), "")
    if not url:
        await message.answer("That does not look like a link. Send <code>/extract https://…</code>")
        return
    forced = next((p for p in parts if not looks_like_url(p)), None)
    await _extract_flow(message, url, db, cfg, secret, user, adapters, is_admin, forced)


def _is_single_link(message: Message) -> bool:
    text = (message.text or "").strip()
    return bool(text) and bool(re.match(r"^https?://\S+$", text))


@router.message(_is_single_link)
async def on_plain_link(message: Message, db, cfg, secret, user, adapters, is_admin):
    await _extract_flow(message, message.text.strip(), db, cfg, secret, user, adapters, is_admin, None)


async def _extract_flow(message, url, db, cfg, secret, user, adapters, is_admin, forced_adapter):
    tg_id = int(user["tg_id"])
    if await db.get_bool("host_only") and not is_admin:
        await message.answer("Only the admin can extract right now.")
        return

    q = await quota_state(db, cfg, user, is_admin)
    if q["left_extracts"] <= 0:
        await message.answer(
            "🚫 Daily extract limit reached "
            f"({q['used_extracts']}/{q['max_extracts']}). Ask the admin for more."
        )
        return

    adapter = adapter_by_id(adapters, forced_adapter) if forced_adapter else None
    if adapter is None:
        from app.adapters import get_adapter

        adapter = get_adapter(url, adapters)
    if adapter is None:
        await message.answer("No adapter can read that link.")
        return

    if adapter.id in {"public", "auto"} and not await db.get_bool("public_mode") and not is_admin:
        await message.answer("Public link mode is off. Use a site that needs a login (/token or /login).")
        return

    creds = await load_creds(db, secret, tg_id, adapter.id)
    if adapter.requires_auth and not creds:
        await message.answer(
            f"🔐 <b>{adapter.name}</b> needs a login.\n"
            f"Send <code>/token {adapter.id} &lt;token&gt;</code> or "
            f"<code>/login {adapter.id} &lt;user&gt; &lt;pass&gt;</code>, then paste the link again."
        )
        return

    status = await message.answer(f"🔍 Reading batch with <b>{adapter.name}</b>…")
    await message.bot.send_chat_action(message.chat.id, "typing")

    try:
        async with make_session(cfg.download_timeout) as session:
            ctx = Ctx(session=session, cfg=cfg, tg_id=tg_id)
            result = await do_extract(adapters, ctx, url, creds, adapter.id)
            course = result.course
    except AdapterError as exc:
        await db.log_event(tg_id, "extract_fail", f"{url} :: {exc}")
        await status.edit_text(f"❌ {esc(exc)}")
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("extract crashed")
        await db.log_event(tg_id, "extract_error", f"{url} :: {exc}")
        await status.edit_text("❌ Could not read that batch. Check the link (or your token) and try again.")
        return

    await db.bump_usage(tg_id, "extracts", 1)
    await db.log_event(tg_id, "extract_ok", f"{course.adapter} :: {len(course.items)} items :: {short(url, 120)}")
    await status.edit_text(f"✅ {esc(course.title)}\n{summarize(course)}")

    await send_course_txt(message.bot, message.chat.id, course, cfg)

    job_id = await db.create_job(tg_id, course.to_json())
    if await db.get_bool("series_enabled"):
        if await db.get_bool("auto_series"):
            await _start_series(message.bot, message.chat.id, job_id, db, cfg, secret, user, is_admin)
        else:
            await message.answer(
                f"This txt holds {len(course.items)} links.\n"
                "Want me to upload the actual videos/PDFs here, one by one?",
                reply_markup=confirm_series(job_id, len(course.items)),
            )


# ---------------------------------------------------------------- txt import
@router.message(F.document)
async def on_document(message: Message, db: Database, cfg: Config, secret: SecretBox, user, adapters, is_admin):
    doc = message.document
    name = (doc.file_name or "").lower()

    if name.endswith((".har", ".json")):
        pending = pop_pending(message.from_user.id)
        if not pending or pending.get("kind") != "learn":
            await message.answer(
                "A capture file needs a target first: send <code>/learn &lt;site id&gt; "
                "&lt;batch link&gt;</code>, then the .har file."
            )
            return
        if doc.file_size and doc.file_size > 40 * 1024 * 1024:
            await message.answer("That capture is over 40 MB — trim it to the one request that matters.")
            return
        target = cfg.tmp_dir / f"har-{message.from_user.id}-{doc.file_unique_id[:10]}.json"
        await message.bot.download(doc, destination=target)
        try:
            raw = target.read_text(encoding="utf-8", errors="ignore")
        finally:
            target.unlink(missing_ok=True)
        await _learn_from_capture(
            message, pending, raw, db, cfg, secret, user, adapters, is_admin, is_har=True
        )
        return

    if doc.file_size and doc.file_size > 4 * 1024 * 1024:
        await message.answer("That file is too big for a txt list (max 4 MB).")
        return

    target = cfg.tmp_dir / f"import-{message.from_user.id}-{doc.file_unique_id[:10]}.txt"
    await message.bot.download(doc, destination=target)
    try:
        text = target.read_text(encoding="utf-8", errors="ignore")
    finally:
        target.unlink(missing_ok=True)

    course = parse(text)
    if not course.items:
        await message.answer(
            "🤔 I could not find any links in that file.\n"
            "Send a txt produced by this bot, or any list where each line is a link."
        )
        return

    tg_id = int(user["tg_id"])
    job_id = await db.create_job(tg_id, course.to_json())
    await db.log_event(tg_id, "txt_import", f"{name} :: {len(course.items)} items")
    await message.answer(
        f"📥 Imported <b>{esc(short(course.title, 60))}</b>\n"
        f"{summarize(course)} · {len(course.items)} links\n"
        "Send them here one by one?",
        reply_markup=confirm_series(job_id, len(course.items)),
    )


# ---------------------------------------------------------------- series
@router.callback_query(F.data.startswith("job:start:"))
async def cb_job_start(cb: CallbackQuery, db, cfg, secret, user, is_admin):
    job_id = int(cb.data.split(":")[2])
    job = await db.get_job(job_id)
    if not job or int(job["tg_id"]) != int(user["tg_id"]):
        await cb.answer("Job not found.", show_alert=True)
        return
    await cb.answer("Starting…")
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await _start_series(cb.bot, cb.message.chat.id, job_id, db, cfg, secret, user, is_admin)


@router.callback_query(F.data.startswith("job:cancel:"))
async def cb_job_cancel(cb: CallbackQuery):
    await cb.answer("Kept the txt, nothing sent.")
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass


@router.callback_query(F.data.startswith("job:stop:"))
async def cb_job_stop(cb: CallbackQuery):
    request_cancel(cb.message.chat.id)
    await cb.answer("Stopping after the current file…", show_alert=True)


@router.message(Command("stop"))
async def cmd_stop(message: Message):
    request_cancel(message.chat.id)
    await message.answer("⏹ Stopping after the current file. /resume continues later.")


@router.message(Command("resume"))
async def cmd_resume(message: Message, db: Database, cfg: Config, secret: SecretBox, user, is_admin: bool):
    job = await db.last_job(int(user["tg_id"]))
    if not job:
        await message.answer("Nothing to resume.")
        return
    await _start_series(message.bot, message.chat.id, int(job["id"]), db, cfg, secret, user, is_admin)


async def _start_series(bot, chat_id, job_id, db, cfg, secret, user, is_admin: bool):
    tg_id = int(user["tg_id"])
    job = await db.get_job(job_id)
    if not job:
        await bot.send_message(chat_id, "Job not found.")
        return

    course = Course.from_json(job["course"])
    if not await db.get_bool("series_enabled") and not is_admin:
        await bot.send_message(chat_id, "File sending is switched off right now.")
        return

    q = await quota_state(db, cfg, user, is_admin)
    start = int(job["cursor"] or 0)
    total = len(course.items)
    if start >= total:
        await bot.send_message(chat_id, "That job is already finished.")
        return

    remaining = total - start
    allowed = remaining if is_admin else min(remaining, q["left_sends"])
    if allowed <= 0:
        await bot.send_message(
            chat_id,
            f"🚫 Daily file limit reached ({q['used_sends']}/{q['max_sends']}). "
            "Ask the admin to raise it, then /resume.",
        )
        return

    headers = await download_headers(db, secret, tg_id, course.adapter)
    if course.source and "Referer" not in headers:
        headers["Referer"] = course.source
    status = await bot.send_message(
        chat_id,
        f"📤 Starting: {allowed} of {remaining} files left in this batch…",
        reply_markup=None,
    )

    async def on_sent(_n: int) -> None:
        await db.bump_usage(tg_id, "sends", 1)

    async def persist(cursor: int) -> None:
        await db.update_job(job_id, cursor=cursor, status="running")

    truncated = Course(
        title=course.title, source=course.source, adapter=course.adapter,
        created=course.created, items=course.items[: start + allowed],
    )

    await db.update_job(job_id, status="running")
    async with make_session(cfg.download_timeout) as session:
        stats = await deliver_series(
            bot,
            chat_id,
            truncated,
            cfg,
            session,
            headers=headers or None,
            start_index=start,
            status=status,
            job_id=job_id,
            on_sent=on_sent,
            persist=persist,
        )

    done_by = start + stats.sent + stats.skipped + stats.failed
    await db.update_job(
        job_id,
        cursor=done_by,
        status="done" if done_by >= total else ("stopped" if stats.stopped else "running"),
    )

    lines = [f"✅ Done — {stats.sent} files sent."]
    if stats.skipped:
        lines.append(f"⏭ Skipped {stats.skipped} (too big / refused by Telegram).")
    if stats.failed:
        lines.append(f"⚠️ {stats.failed} failed.")
    if stats.errors:
        lines.append("\n<i>" + "\n".join(esc(e) for e in stats.errors[:4]) + "</i>")
    if done_by < total:
        lines.append(f"\n{total - done_by} left — send /resume to continue.")
    try:
        await status.edit_text("\n".join(lines))
    except Exception:
        await bot.send_message(chat_id, "\n".join(lines))


# ---------------------------------------------------------------- free text (auth input)
@router.message(F.text)
async def on_text(message: Message, db: Database, cfg: Config, secret: SecretBox, user, adapters, is_admin: bool):
    pending = pop_pending(message.from_user.id)
    text = (message.text or "").strip()

    if pending:
        kind = pending.get("kind")
        parts = text.split(maxsplit=1)
        if kind == "learn":
            await _learn_from_capture(
                message, pending, text, db, cfg, secret, user, adapters, is_admin, is_har=False
            )
            return
        if kind == "token" and len(parts) >= 2:
            await _save_token(message, db, secret, adapters, user, parts[0], parts[1])
            return
        if kind == "login":
            bits = text.split()
            if len(bits) >= 3:
                await _save_login(message, db, secret, adapters, user, bits[0], bits[1], " ".join(bits[2:]))
                return
        if kind == "cookie" and len(parts) >= 2:
            adapter = adapter_by_id(adapters, parts[0].lower())
            if adapter:
                await db.save_creds(int(user["tg_id"]), adapter.id, encode(secret, {"cookies": parts[1].strip()}))
                await message.answer(f"✅ Cookies saved for <b>{adapter.name}</b>.")
                return
        await message.answer("That did not look right. Try /help.")

    if looks_like_url(text):
        await _extract_flow(message, text, db, cfg, secret, user, adapters, is_admin, None)
        return

    await message.answer(
        "Paste a batch link to extract it, or send a .txt to turn back into files.\n/help for the full flow."
    )
