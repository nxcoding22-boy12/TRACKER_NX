import asyncio
import os
from datetime import datetime, timezone
from telegram import Bot
import database as db

BOT_TOKEN = os.getenv("BOT_TOKEN", "")


async def run_once():
    db.init_db()
    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN environment variable set nahi hai.")

    bot = Bot(token=BOT_TOKEN)
    now = datetime.now(timezone.utc)

    for chat in db.list_chats():
        if not chat["auto_ban"]:
            continue
        for m in db.get_members_filtered(chat["chat_id"], "active"):
            if not m["is_lifetime"] and m["expires_at"]:
                if datetime.fromisoformat(m["expires_at"]) <= now:
                    try:
                        await bot.ban_chat_member(chat_id=chat["chat_id"], user_id=m["user_id"])
                        if chat["ban_only"]:
                            await bot.unban_chat_member(chat_id=chat["chat_id"], user_id=m["user_id"])
                        db.mark_member_banned(chat["chat_id"], m["user_id"])
                    except Exception as e:
                        print(f"Error banning {m['user_id']} in {chat['chat_id']}: {e}")


if __name__ == "__main__":
    asyncio.run(run_once())
  
