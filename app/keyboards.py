from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def menu(is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="📥 How to extract", callback_data="ui:howto")],
        [InlineKeyboardButton(text="🔑 My logins", callback_data="ui:creds")],
        [InlineKeyboardButton(text="🧪 Teach a new site", callback_data="ui:learn")],
        [InlineKeyboardButton(text="📊 My usage", callback_data="ui:usage")],
    ]
    if is_admin:
        rows.append([InlineKeyboardButton(text="🛠 Admin panel", callback_data="adm:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_series(job_id: int, count: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"▶️ Send all {count} files", callback_data=f"job:start:{job_id}")],
            [InlineKeyboardButton(text="❌ Keep the txt only", callback_data=f"job:cancel:{job_id}")],
        ]
    )


def job_running(job_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⏹ Stop", callback_data=f"job:stop:{job_id}")]]
    )


def back(target: str = "adm:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Back", callback_data=target)]]
    )


def admin_home(pending: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"👥 Pending ({pending})", callback_data="adm:pending:0")],
            [InlineKeyboardButton(text="📋 Users", callback_data="adm:users:0")],
            [InlineKeyboardButton(text="⚙️ Settings", callback_data="adm:settings")],
            [InlineKeyboardButton(text="📈 Stats", callback_data="adm:stats")],
            [InlineKeyboardButton(text="📣 Broadcast", callback_data="adm:broadcast")],
        ]
    )


def pending_list(rows, page: int, has_next: bool) -> InlineKeyboardMarkup:
    kb: list[list[InlineKeyboardButton]] = []
    for row in rows:
        tg_id = row["tg_id"]
        label = f"@{row['username']}" if row["username"] else (row["first_name"] or str(tg_id))
        kb.append(
            [
                InlineKeyboardButton(text=f"✅ {label}", callback_data=f"adm:approve:{tg_id}"),
                InlineKeyboardButton(text="❌", callback_data=f"adm:ban:{tg_id}"),
            ]
        )
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"adm:pending:{page - 1}"))
    if has_next:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"adm:pending:{page + 1}"))
    if nav:
        kb.append(nav)
    kb.append([InlineKeyboardButton(text="⬅️ Admin", callback_data="adm:home")])
    return InlineKeyboardMarkup(inline_keyboard=kb)


def users_page(rows, page: int, has_next: bool) -> InlineKeyboardMarkup:
    kb: list[list[InlineKeyboardButton]] = []
    for row in rows:
        label = f"@{row['username']}" if row["username"] else (row["first_name"] or str(row["tg_id"]))
        mark = {"approved": "✅", "pending": "⏳", "banned": "🚫"}.get(row["status"], "•")
        kb.append([InlineKeyboardButton(text=f"{mark} {label}", callback_data=f"adm:user:{row['tg_id']}")])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"adm:users:{page - 1}"))
    if has_next:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"adm:users:{page + 1}"))
    if nav:
        kb.append(nav)
    kb.append([InlineKeyboardButton(text="⬅️ Admin", callback_data="adm:home")])
    return InlineKeyboardMarkup(inline_keyboard=kb)


def user_card(tg_id: int, status: str) -> InlineKeyboardMarkup:
    kb: list[list[InlineKeyboardButton]] = []
    if status != "approved":
        kb.append([InlineKeyboardButton(text="✅ Approve", callback_data=f"adm:approve:{tg_id}")])
    if status != "banned":
        kb.append([InlineKeyboardButton(text="🚫 Ban", callback_data=f"adm:ban:{tg_id}")])
    else:
        kb.append([InlineKeyboardButton(text="♻️ Unban", callback_data=f"adm:unban:{tg_id}")])
    kb.append(
        [
            InlineKeyboardButton(text="🔢 Set extract limit", callback_data=f"adm:setlim:{tg_id}:extracts"),
            InlineKeyboardButton(text="🔢 Set send limit", callback_data=f"adm:setlim:{tg_id}:sends"),
        ]
    )
    kb.append(
        [
            InlineKeyboardButton(text="♻️ Reset usage", callback_data=f"adm:reset:{tg_id}"),
            InlineKeyboardButton(text="🔑 Drop logins", callback_data=f"adm:droppk:{tg_id}"),
        ]
    )
    kb.append([InlineKeyboardButton(text="⬅️ Users", callback_data="adm:users:0")])
    return InlineKeyboardMarkup(inline_keyboard=kb)


def settings_kb(flags: dict[str, str]) -> InlineKeyboardMarkup:
    def sw(key: str, label: str) -> InlineKeyboardButton:
        on = str(flags.get(key, "false")).lower() in {"1", "true", "yes", "on"}
        return InlineKeyboardButton(
            text=f"{'🟢' if on else '⚪️'} {label}", callback_data=f"adm:toggle:{key}"
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [sw("require_approval", "Approve new users"), sw("public_mode", "Public no-login mode")],
            [sw("series_enabled", "Txt → files sending"), sw("auto_series", "Auto-send after extract")],
            [sw("host_only", "Admins only")],
            [
                InlineKeyboardButton(text="📦 Max MB", callback_data="adm:setint:max_upload_mb"),
                InlineKeyboardButton(text="📥 Daily extracts", callback_data="adm:setint:default_daily_extracts"),
            ],
            [InlineKeyboardButton(text="📤 Daily sends", callback_data="adm:setint:default_daily_sends")],
            [InlineKeyboardButton(text="⬅️ Admin", callback_data="adm:home")],
        ]
    )
