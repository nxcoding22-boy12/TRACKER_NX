import csv
import io
import os
from datetime import datetime, timezone
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatJoinRequestHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
import database as db

BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}


def is_admin(user_id: int) -> bool:
    return not ADMIN_IDS or user_id in ADMIN_IDS


def fmt_expiry(row) -> str:
    if row["is_lifetime"]:
        return "Lifetime (∞)"
    if not row["expires_at"]:
        return "N/A"
    exp = datetime.fromisoformat(row["expires_at"])
    now = datetime.now(timezone.utc)
    days_left = max(0, (exp - now).days)
    return f"{exp.strftime('%b %d, %Y')} ({days_left}d left)"


def home_keyboard() -> InlineKeyboardMarkup:
    chats = db.list_chats()
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"📁 My Chats · {len(chats)}", callback_data="my_chats")],
        [
            InlineKeyboardButton("🔔 Pending", callback_data="noop"),
            InlineKeyboardButton("⏰ Expiring", callback_data="noop"),
        ],
        [InlineKeyboardButton("➕ Add Group / Channel", callback_data="add_chat_info")],
        [InlineKeyboardButton("📖 Help", callback_data="help_info")],
    ])


def chat_dashboard_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👥 Members", callback_data=f"members:{chat_id}:active"),
            InlineKeyboardButton("⏰ Expiring", callback_data=f"members:{chat_id}:expiring"),
        ],
        [
            InlineKeyboardButton("🔗 Invite Links", callback_data=f"invites:{chat_id}"),
            InlineKeyboardButton("⚙️ Settings", callback_data=f"settings:{chat_id}"),
        ],
        [InlineKeyboardButton("📤 Export CSV", callback_data=f"export:{chat_id}")],
        [InlineKeyboardButton("🏠 Home", callback_data="home")],
    ])


def member_card_keyboard(chat_id: int, user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("+1w", callback_data=f"ext:{chat_id}:{user_id}:7"),
            InlineKeyboardButton("+1m", callback_data=f"ext:{chat_id}:{user_id}:30"),
            InlineKeyboardButton("+3m", callback_data=f"ext:{chat_id}:{user_id}:90"),
        ],
        [
            InlineKeyboardButton("∞ Lifetime", callback_data=f"ext:{chat_id}:{user_id}:life"),
            InlineKeyboardButton("🚫 Ban Member", callback_data=f"ban:{chat_id}:{user_id}"),
        ],
        [InlineKeyboardButton("👥 Members", callback_data=f"members:{chat_id}:active")],
    ])


async def send_or_edit(query, text: str, reply_markup: InlineKeyboardMarkup):
    if query.message.photo:
        await query.message.delete()
        await query.message.chat.send_message(text, reply_markup=reply_markup, parse_mode="HTML")
    else:
        await query.edit_message_text(text, reply_markup=reply_markup, parse_mode="HTML")


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("Access denied.")
        return
    context.user_data.clear()
    chats = db.list_chats()
    total_exp = sum(db.get_dashboard_counts(c["chat_id"])["expiring"] for c in chats)
    text = (
        f"👋 <b>Welcome back, Admin</b>\n\n"
        f"📁 <b>Chats:</b> {len(chats)} · ⏰ <b>Expiring (7d):</b> {total_exp}\n\n"
        f"<i>Manage all your groups and expiring members below.</i>"
    )
    await update.message.reply_text(text, reply_markup=home_keyboard(), parse_mode="HTML")


async def track_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Bot ko group/channel mein add/promote karne par chat save karega
    res = update.my_chat_member
    if res and res.new_chat_member.status in ("administrator", "member"):
        db.add_or_update_chat(res.chat.id, res.chat.title or str(res.chat.id))
        return

    # Naye member join hone par invite link duration apply karega
    cm = update.chat_member
    if cm and cm.old_chat_member.status in ("left", "kicked") and cm.new_chat_member.status in ("member", "restricted"):
        user = cm.new_chat_member.user
        chat = cm.chat
        chat_row = db.get_chat(chat.id)
        default_days = chat_row["default_days"] if chat_row else 30
        days = default_days
        lifetime = False

        if cm.invite_link:
            inv = db.get_invite_link(cm.invite_link.invite_link)
            if inv:
                lifetime = bool(inv["is_lifetime"])
                days = inv["duration_days"]

        db.upsert_member(
            chat_id=chat.id,
            user_id=user.id,
            full_name=user.full_name or "",
            username=user.username or "",
            days=days,
            lifetime=lifetime,
        )


async def handle_join_request(update: Update, context: ContextTypes.DEFAULT_TYPE):
    req = update.chat_join_request
    if not req:
        return
    chat_row = db.get_chat(req.chat.id)
    if chat_row:
        db.upsert_member(
            chat_id=req.chat.id,
            user_id=req.from_user.id,
            full_name=req.from_user.full_name or "",
            username=req.from_user.username or "",
            days=chat_row["default_days"],
        )


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return

    data = query.data
    parts = data.split(":")

    if data == "home":
        context.user_data.clear()
        chats = db.list_chats()
        total_exp = sum(db.get_dashboard_counts(c["chat_id"])["expiring"] for c in chats)
        await send_or_edit(
            query,
            f"👋 <b>Welcome back, Admin</b>\n\n📁 <b>Chats:</b> {len(chats)} · ⏰ <b>Expiring (7d):</b> {total_exp}",
            home_keyboard(),
        )

    elif data == "add_chat_info":
        await send_or_edit(
            query,
            "➕ <b>Add Group / Channel</b>\n\nBot ko apne Group ya Channel mein <b>Admin</b> banayein (invite links aur ban permissions ke saath). Bot automatically chat list mein aa jayega.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Home", callback_data="home")]]),
        )

    elif data == "help_info":
        await send_or_edit(
            query,
            "📖 <b>Help</b>\n\n• <b>My Chats</b> se group/channel kholein\n• <b>Add Member</b> se user_id aur days/lifetime add karein\n• <b>Invite Links</b> se duration preset link banayein\n• <b>Export CSV</b> se report download karein",
            InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Home", callback_data="home")]]),
        )

    elif data == "my_chats":
        chats = db.list_chats()
        rows = [[InlineKeyboardButton(f"💬 {c['title']}", callback_data=f"dash:{c['chat_id']}")] for c in chats]
        rows.append([InlineKeyboardButton("🏠 Home", callback_data="home")])
        await send_or_edit(query, "Home › <b>My Chats</b>\n\nSelect a group or channel:", InlineKeyboardMarkup(rows))

    elif parts[0] == "dash":
        chat_id = int(parts[1])
        chat = db.get_chat(chat_id)
        c = db.get_dashboard_counts(chat_id)
        text = (
            f"My Chats › <b>Dashboard</b>\n📊 <b>{chat['title']}</b>\n\n"
            f"🟢 Active: <b>{c['active']}</b> · ∞ Lifetime: <b>{c['lifetime']}</b>\n"
            f"⏰ Expiring (7d): <b>{c['expiring']}</b> · 🕓 Past: <b>{c['past']}</b>"
        )
        await send_or_edit(query, text, chat_dashboard_keyboard(chat_id))

    elif parts[0] == "members":
        chat_id = int(parts[1])
        m_filter = parts[2]
        chat = db.get_chat(chat_id)
        members = db.get_members_filtered(chat_id, m_filter)

        lines = [f"<b>{chat['title']}</b> › Members (<b>{m_filter.title()}</b>)\n"]
        btns = []
        for m in members[:15]:
            name = m["full_name"] or m["username"] or str(m["user_id"])
            lines.append(f"• {name} (<code>{m['user_id']}</code>) — {fmt_expiry(m)}")
            btns.append([InlineKeyboardButton(f"👤 {name}", callback_data=f"card:{chat_id}:{m['user_id']}")])

        if not members:
            lines.append("<i>Is filter mein koi member nahi hai.</i>")

        btns.append([
            InlineKeyboardButton("🟢 Active", callback_data=f"members:{chat_id}:active"),
            InlineKeyboardButton("⏰ Expiring", callback_data=f"members:{chat_id}:expiring"),
        ])
        btns.append([
            InlineKeyboardButton("∞ Lifetime", callback_data=f"members:{chat_id}:lifetime"),
            InlineKeyboardButton("🕓 Past", callback_data=f"members:{chat_id}:past"),
        ])
        btns.append([
            InlineKeyboardButton("➕ Add Member", callback_data=f"add_mem:{chat_id}"),
            InlineKeyboardButton("⬅️ Dashboard", callback_data=f"dash:{chat_id}"),
        ])
        await send_or_edit(query, "\n".join(lines), InlineKeyboardMarkup(btns))

    elif parts[0] == "card":
        chat_id, user_id = int(parts[1]), int(parts[2])
        m = db.get_member(chat_id, user_id)
        if not m:
            return
        text = (
            f"🪪 <b>Member Card</b>\n"
            f"👤 <b>{m['full_name'] or 'User'}</b> (@{m['username'] or 'none'})\n"
            f"🆔 <code>{m['user_id']}</code>\n\n"
            f"📌 Status: <b>{m['status'].title()}</b>\n"
            f"⏳ Expiry: <b>{fmt_expiry(m)}</b>"
        )
        await send_or_edit(query, text, member_card_keyboard(chat_id, user_id))

    elif parts[0] == "ext":
        chat_id, user_id, val = int(parts[1]), int(parts[2]), parts[3]
        if val == "life":
            db.extend_member(chat_id, user_id, lifetime=True)
        else:
            db.extend_member(chat_id, user_id, add_days=int(val))
        m = db.get_member(chat_id, user_id)
        await send_or_edit(
            query,
            f"✅ Updated!\n👤 <code>{user_id}</code>\n⏳ New Expiry: <b>{fmt_expiry(m)}</b>",
            member_card_keyboard(chat_id, user_id),
        )

    elif parts[0] == "ban":
        chat_id, user_id = int(parts[1]), int(parts[2])
        try:
            await context.bot.ban_chat_member(chat_id=chat_id, user_id=user_id)
        except Exception as e:
            await send_or_edit(query, f"❌ Ban failed: {e}", member_card_keyboard(chat_id, user_id))
            return
        db.mark_member_banned(chat_id, user_id)
        await send_or_edit(
            query,
            f"🚫 Member <code>{user_id}</code> banned.",
            InlineKeyboardMarkup([[InlineKeyboardButton("👥 Members", callback_data=f"members:{chat_id}:active")]]),
        )

    elif parts[0] == "add_mem":
        chat_id = int(parts[1])
        context.user_data["awaiting_add_member_chat_id"] = chat_id
        await send_or_edit(
            query,
            "➕ <b>Add Member</b>\n\nBhejein: <code>user_id days</code> ya <code>user_id lifetime</code>\nExample: <code>123456789 30</code> ya <code>123456789 lifetime</code>",
            InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"members:{chat_id}:active")]]),
        )

    elif parts[0] == "invites":
        chat_id = int(parts[1])
        links = db.list_invite_links(chat_id)
        text = f"🔗 <b>Invite Links ({len(links)})</b>\n\nNaya link banane ke liye duration chunein:"
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("1 week", callback_data=f"mklink:{chat_id}:7"),
                InlineKeyboardButton("1 month", callback_data=f"mklink:{chat_id}:30"),
                InlineKeyboardButton("3 months", callback_data=f"mklink:{chat_id}:90"),
            ],
            [InlineKeyboardButton("∞ Lifetime", callback_data=f"mklink:{chat_id}:life")],
            [InlineKeyboardButton("⬅️ Dashboard", callback_data=f"dash:{chat_id}")],
        ])
        await send_or_edit(query, text, kb)

    elif parts[0] == "mklink":
        chat_id, dur = int(parts[1]), parts[2]
        days = None if dur == "life" else int(dur)
        label = "Lifetime" if dur == "life" else f"{days}d"
        invite = await context.bot.create_chat_invite_link(chat_id=chat_id, name=f"Track-{label}")
        db.save_invite_link(chat_id, invite.invite_link, label, days, dur == "life")
        await send_or_edit(
            query,
            f"✅ <b>Invite Link Created ({label})</b>\n\n<code>{invite.invite_link}</code>",
            InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Invite Links", callback_data=f"invites:{chat_id}")]]),
        )

    elif parts[0] == "settings":
        chat_id = int(parts[1])
        chat = db.get_chat(chat_id)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"Auto-Ban: {'ON ✅' if chat['auto_ban'] else 'OFF ❌'}", callback_data=f"tset:{chat_id}:auto_ban")],
            [InlineKeyboardButton(f"Ban Only: {'ON ✅' if chat['ban_only'] else 'OFF ❌'}", callback_data=f"tset:{chat_id}:ban_only")],
            [InlineKeyboardButton("⬅️ Dashboard", callback_data=f"dash:{chat_id}")],
        ])
        await send_or_edit(query, f"⚙️ <b>Settings — {chat['title']}</b>", kb)

    elif parts[0] == "tset":
        chat_id, field = int(parts[1]), parts[2]
        db.toggle_chat_setting(chat_id, field)
        chat = db.get_chat(chat_id)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"Auto-Ban: {'ON ✅' if chat['auto_ban'] else 'OFF ❌'}", callback_data=f"tset:{chat_id}:auto_ban")],
            [InlineKeyboardButton(f"Ban Only: {'ON ✅' if chat['ban_only'] else 'OFF ❌'}", callback_data=f"tset:{chat_id}:ban_only")],
            [InlineKeyboardButton("⬅️ Dashboard", callback_data=f"dash:{chat_id}")],
        ])
        await send_or_edit(query, f"⚙️ <b>Settings — {chat['title']}</b>", kb)

    elif parts[0] == "export":
        chat_id = int(parts[1])
        chat = db.get_chat(chat_id)
        members = db.get_members_filtered(chat_id, "active") + db.get_members_filtered(chat_id, "past")
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["user_id", "full_name", "username", "status", "is_lifetime", "joined_at", "expires_at"])
        for m in members:
            writer.writerow([m["user_id"], m["full_name"], m["username"], m["status"], m["is_lifetime"], m["joined_at"], m["expires_at"]])
        buf.seek(0)
        await query.message.chat.send_document(
            document=io.BytesIO(buf.getvalue().encode("utf-8")),
            filename=f"{chat_id}_members.csv",
            caption=f"📤 Export for {chat['title']}",
        )


async def text_input_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    chat_id = context.user_data.get("awaiting_add_member_chat_id")
    if not chat_id:
        return

    parts = update.message.text.strip().split()
    if len(parts) < 1 or not parts[0].lstrip("-").isdigit():
        await update.message.reply_text("Sahi format bhejein: <code>123456789 30</code> ya <code>123456789 lifetime</code>", parse_mode="HTML")
        return

    user_id = int(parts[0])
    second = parts[1].lower() if len(parts) > 1 else "30"
    if second in ("lifetime", "life", "inf"):
        db.upsert_member(chat_id=chat_id, user_id=user_id, lifetime=True)
    else:
        days = int(second) if second.isdigit() else 30
        db.upsert_member(chat_id=chat_id, user_id=user_id, days=days)

    context.user_data.pop("awaiting_add_member_chat_id", None)
    await update.message.reply_text(
        f"✅ Member <code>{user_id}</code> add ho gaya!",
        reply_markup=member_card_keyboard(chat_id, user_id),
        parse_mode="HTML",
    )


async def check_expired_job(context: ContextTypes.DEFAULT_TYPE):
    now = datetime.now(timezone.utc)
    for chat in db.list_chats():
        if not chat["auto_ban"]:
            continue
        for m in db.get_members_filtered(chat["chat_id"], "active"):
            if not m["is_lifetime"] and m["expires_at"]:
                if datetime.fromisoformat(m["expires_at"]) <= now:
                    try:
                        await context.bot.ban_chat_member(chat_id=chat["chat_id"], user_id=m["user_id"])
                        if chat["ban_only"]:
                            await context.bot.unban_chat_member(chat_id=chat["chat_id"], user_id=m["user_id"])
                        db.mark_member_banned(chat["chat_id"], m["user_id"])
                    except Exception:
                        pass


def main():
    db.init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(ChatMemberHandler(track_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(ChatMemberHandler(track_chat_member, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(ChatJoinRequestHandler(handle_join_request))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_input_handler))

    app.job_queue.run_repeating(check_expired_job, interval=300, first=30)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
      
