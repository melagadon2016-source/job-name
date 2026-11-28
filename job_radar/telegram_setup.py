"""Finds your Telegram chat ID.

1. Message your new bot anything (e.g. "hi") in the Telegram app.
2. Run:  TELEGRAM_BOT_TOKEN=<token> python -m job_radar.telegram_setup
"""
import os
import sys

import requests


def main() -> int:
    token = os.getenv("TELEGRAM_BOT_TOKEN") or (sys.argv[1] if len(sys.argv) > 1 else "")
    if not token:
        print(__doc__)
        return 1
    data = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=30).json()
    if not data.get("ok"):
        print("Telegram said:", data.get("description", data))
        return 1
    chats = {}
    for upd in data.get("result", []):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if chat:
            chats[chat["id"]] = chat.get("username") or chat.get("title") or chat.get("first_name")
    if not chats:
        print("No messages found. Send your bot a message in Telegram first, then re-run.")
        return 1
    for cid, who in chats.items():
        print(f"TELEGRAM_CHAT_ID = {cid}   ({who})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
