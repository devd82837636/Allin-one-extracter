from __future__ import annotations

import asyncio
import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from app.config import Config
from app.db import Database
from app.keyboards import admin_home, back, pending_list, settings_kb, user_card, users_page
from app.utils.text import short

log = logging.getLogger(__name__)
router = Router()

PAGE = 5
ADMIN_INPUT: dict[int, dict] = {}

TOGGLE_KEYS = {"require_approval", "public_mode", "series_enabled", "auto_series", "host_only"}
INT_KEYS = {"max_upload_mb", "default_daily_extracts", "default_daily_sends"}


def _is_admin(is_admin: bool) -> bool:
    return bool(is_admin)


async def _deny(cb: CallbackQuery) -> None:
    await cb.answer("Admins only.", show_alert=True)


@router.message(Command("admin"))
async def cmd_admin(message: Message, db: Database, is_admin: bool):
    if not is_admin:
        await message.answer("Admins only.")
        return
    counts = await db.count_users()
    await message.answer(
        "🛠 <b>Admin panel</b>\n"
        f"Users: {counts['total']} · approved {counts['approved']} · "
        f"pending {counts['pending']} · banned {counts['banned']}",
        reply_markup=admin_home(counts["pending"]),
    )


@router.callback_query(F.data == "adm:home")
async def cb_home(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    counts = await db.count_users()
    await cb.answer()
    await cb.message.edit_text(
        "🛠 <b>Admin panel</b>\n"
        f"Users: {counts['total']} · approved {counts['approved']} · "
        f"pending {counts['pending']} · banned {counts['banned']}",
        reply_markup=admin_home(counts["pending"]),
    )


# ------------------------------------------------------------- pending / users
@router.callback_query(F.data.startswith("adm:pending:"))
async def cb_pending(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    page = int(cb.data.split(":")[2])
    rows = await db.list_users("pending", limit=PAGE, offset=page * PAGE)
    await cb.answer()
    if not rows:
        await cb.message.edit_text("No pending requests. 🎉", reply_markup=back())
        return
    await cb.message.edit_text(
        "<b>Pending approvals</b>\nTap ✅ to let someone in, ❌ to block.",
        reply_markup=pending_list(rows, page, len(rows) == PAGE),
    )


@router.callback_query(F.data.startswith("adm:users:"))
async def cb_users(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    page = int(cb.data.split(":")[2])
    rows = await db.list_users(None, limit=PAGE, offset=page * PAGE)
    await cb.answer()
    if not rows:
        await cb.message.edit_text("No users yet.", reply_markup=back())
        return
    await cb.message.edit_text("<b>Users</b>", reply_markup=users_page(rows, page, len(rows) == PAGE))


@router.callback_query(F.data.startswith("adm:user:"))
async def cb_user(cb: CallbackQuery, db: Database, is_admin: bool, cfg: Config):
    if not _is_admin(is_admin):
        return await _deny(cb)
    tg_id = int(cb.data.split(":")[2])
    row = await db.get_user(tg_id)
    if not row:
        await cb.answer("Gone.", show_alert=True)
        return
    extracts, sends = await db.get_usage(tg_id)
    creds = await db.list_creds(tg_id)
    events = await db.user_events(tg_id, 5)
    ev = "\n".join(f"· {short(e['kind'], 18)} {short(e['detail'], 46)}" for e in events) or "· none"
    await cb.answer()
    await cb.message.edit_text(
        f"<b>{(row['first_name'] or 'user')}</b> "
        f"{('@' + row['username']) if row['username'] else ''}\n"
        f"id: <code>{tg_id}</code> · status: <b>{row['status']}</b> · role: {row['role']}\n"
        f"limits: extracts {row['daily_extracts'] if row['daily_extracts'] is not None else 'default'} · "
        f"sends {row['daily_sends'] if row['daily_sends'] is not None else 'default'}\n"
        f"today: {extracts} extracts · {sends} files\n"
        f"logins: {', '.join(c['adapter_id'] for c in creds) or 'none'}\n\n"
        f"<b>Recent</b>\n{ev}",
        reply_markup=user_card(tg_id, row["status"]),
    )


async def _set_status(bot, db: Database, tg_id: int, status: str, notify: str) -> None:
    from app.db import utc_now

    await db.set_user(tg_id, status=status, approved_at=utc_now() if status == "approved" else None)
    await db.log_event(tg_id, f"admin_{status}", "")
    try:
        await bot.send_message(tg_id, notify)
    except Exception:
        log.info("could not notify %s", tg_id)


@router.callback_query(F.data.startswith("adm:approve:"))
async def cb_approve(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    tg_id = int(cb.data.split(":")[2])
    await _set_status(
        cb.bot, db, tg_id, "approved",
        "✅ Access granted. Paste a batch link and I will send you the txt with every video and PDF.",
    )
    await cb.answer("Approved.")
    rows = await db.list_users("pending", limit=PAGE, offset=0)
    if rows:
        await cb.message.edit_text("<b>Pending approvals</b>", reply_markup=pending_list(rows, 0, len(rows) == PAGE))
    else:
        await cb.message.edit_text("No pending requests. 🎉", reply_markup=back())


@router.callback_query(F.data.startswith("adm:ban:"))
async def cb_ban(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    tg_id = int(cb.data.split(":")[2])
    await _set_status(cb.bot, db, tg_id, "banned", "🚫 Your access was revoked.")
    await cb.answer("Banned.")
    await cb.message.edit_text("Done.", reply_markup=back("adm:users:0"))


@router.callback_query(F.data.startswith("adm:unban:"))
async def cb_unban(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    tg_id = int(cb.data.split(":")[2])
    await _set_status(cb.bot, db, tg_id, "approved", "✅ Access restored.")
    await cb.answer("Unbanned.")
    await cb.message.edit_text("Done.", reply_markup=back("adm:users:0"))


@router.callback_query(F.data.startswith("adm:reset:"))
async def cb_reset(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    tg_id = int(cb.data.split(":")[2])
    await db.reset_usage(tg_id)
    await cb.answer("Usage reset for today.")


@router.callback_query(F.data.startswith("adm:droppk:"))
async def cb_droppk(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    tg_id = int(cb.data.split(":")[2])
    await db.delete_creds(tg_id)
    await db.log_event(tg_id, "admin_drop_creds", "")
    await cb.answer("Stored logins deleted.")


@router.callback_query(F.data.startswith("adm:setlim:"))
async def cb_setlim(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    _, _, tg_id, field = cb.data.split(":")
    ADMIN_INPUT[cb.from_user.id] = {"kind": "user_limit", "tg_id": int(tg_id), "field": field}
    await cb.answer()
    label = "daily extracts" if field == "extracts" else "daily files"
    await cb.message.answer(
        f"Send the new limit for <code>{tg_id}</code> ({label}).\n"
        "Number, or <code>default</code> to fall back to the global value."
    )


# ------------------------------------------------------------- settings
@router.callback_query(F.data == "adm:settings")
async def cb_settings(cb: CallbackQuery, db: Database, is_admin: bool, cfg: Config):
    if not _is_admin(is_admin):
        return await _deny(cb)
    flags = await db.all_settings()
    await cb.answer()
    await cb.message.edit_text(
        "<b>Settings</b>\n"
        f"Max upload: {flags.get('max_upload_mb')} MB\n"
        f"Default daily extracts: {flags.get('default_daily_extracts')}\n"
        f"Default daily sends: {flags.get('default_daily_sends')}\n\n"
        "🟢 = on · ⚪️ = off",
        reply_markup=settings_kb(flags),
    )


@router.callback_query(F.data.startswith("adm:toggle:"))
async def cb_toggle(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    key = cb.data.split(":")[2]
    if key not in TOGGLE_KEYS:
        await cb.answer("Unknown setting.", show_alert=True)
        return
    new_val = "false" if await db.get_bool(key) else "true"
    await db.set_setting(key, new_val)
    await db.log_event(cb.from_user.id, "admin_setting", f"{key}={new_val}")
    flags = await db.all_settings()
    await cb.answer(f"{key} → {new_val}")
    await cb.message.edit_reply_markup(reply_markup=settings_kb(flags))


@router.callback_query(F.data.startswith("adm:setint:"))
async def cb_setint(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    key = cb.data.split(":")[2]
    if key not in INT_KEYS:
        await cb.answer("Unknown setting.", show_alert=True)
        return
    ADMIN_INPUT[cb.from_user.id] = {"kind": "global_int", "key": key}
    await cb.answer()
    await cb.message.answer(f"Send the new value for <code>{key}</code> (whole number).")


# ------------------------------------------------------------- stats / broadcast
@router.callback_query(F.data == "adm:stats")
async def cb_stats(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    counts = await db.count_users()
    day = await db.fetch_one(
        "SELECT COALESCE(SUM(extracts),0) AS e, COALESCE(SUM(sends),0) AS s FROM usage WHERE day = "
        "(SELECT MAX(day) FROM usage)"
    )
    events = await db.recent_events(10)
    ev = "\n".join(f"· <code>{e['tg_id'] or '-'}</code> {short(e['kind'], 16)} {short(e['detail'], 40)}" for e in events)
    await cb.answer()
    await cb.message.edit_text(
        f"<b>Stats</b>\nusers: {counts['total']} (approved {counts['approved']}, pending {counts['pending']}, banned {counts['banned']})\n"
        f"latest day totals: {int(day['e']) if day else 0} extracts · {int(day['s']) if day else 0} files\n\n"
        f"<b>Recent events</b>\n{ev or '· none'}",
        reply_markup=back(),
    )


@router.callback_query(F.data == "adm:broadcast")
async def cb_broadcast(cb: CallbackQuery, db: Database, is_admin: bool):
    if not _is_admin(is_admin):
        return await _deny(cb)
    ADMIN_INPUT[cb.from_user.id] = {"kind": "broadcast"}
    await cb.answer()
    await cb.message.answer("Send the message to broadcast to every approved user. /cancel to abort.")


@router.message(Command("cancel"))
async def cmd_cancel(message: Message):
    ADMIN_INPUT.pop(message.from_user.id, None)
    await message.answer("Cancelled.")


def _has_admin_state(message: Message) -> bool:
    return message.from_user is not None and message.from_user.id in ADMIN_INPUT


@router.message(_has_admin_state, F.text)
async def admin_text(message: Message, db: Database, is_admin: bool):
    state = ADMIN_INPUT.pop(message.from_user.id, None)
    if not state or not is_admin:
        return
    text = (message.text or "").strip()

    if state["kind"] == "user_limit":
        field = state["field"]
        tg_id = state["tg_id"]
        if text.lower() in {"default", "reset", "-"}:
            await db.set_user(tg_id, **{f"daily_{field}": None})
            await message.answer("Back to global default.")
            return
        if not text.isdigit():
            await message.answer("Send a number, or <code>default</code>.")
            ADMIN_INPUT[message.from_user.id] = state
            return
        await db.set_user(tg_id, **{f"daily_{field}": int(text)})
        await db.log_event(tg_id, "admin_limit", f"{field}={text}")
        await message.answer(f"✅ <code>{tg_id}</code> daily {field} → {text}")
        return

    if state["kind"] == "global_int":
        if not text.isdigit():
            await message.answer("Whole number please.")
            ADMIN_INPUT[message.from_user.id] = state
            return
        await db.set_setting(state["key"], text)
        await db.log_event(message.from_user.id, "admin_setting", f"{state['key']}={text}")
        await message.answer(f"✅ {state['key']} → {text}")
        return

    if state["kind"] == "broadcast":
        rows = await db.fetch_all("SELECT tg_id FROM users WHERE status = 'approved'")
        sent = failed = 0
        progress = await message.answer(f"Sending to {len(rows)} users…")
        for idx, row in enumerate(rows, start=1):
            try:
                await message.bot.send_message(int(row["tg_id"]), text)
                sent += 1
            except Exception:
                failed += 1
            if idx % 20 == 0:
                try:
                    await progress.edit_text(f"Sending… {idx}/{len(rows)}")
                except Exception:
                    pass
            await asyncio.sleep(0.05)
        await progress.edit_text(f"📣 Done. sent {sent}, failed {failed}.")
        return
