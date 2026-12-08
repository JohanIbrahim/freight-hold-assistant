"""Display the private chat ID for an exact, one-time fictional demo phrase.

Run locally with a dedicated demo bot before starting its polling worker.
The command does not send messages or acknowledge offsets.
"""

import os
import secrets

from src.freight_hold_assistant.transports import Telegram


def main():
    phrase = "PAIR-DEMO-" + secrets.token_hex(6)
    print(f"Send {phrase} in a private chat with your dedicated demo bot.")
    input("Then press Enter here. ")
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    try:
        matches = set()
        for update in Telegram("https://api.telegram.org", token).updates(0):
            message = update.get("message") or {}
            chat = message.get("chat") or {}
            if message.get("text") == phrase and chat.get("type") == "private" and type(chat.get("id")) is int:
                matches.add(chat["id"])
    except Exception:
        raise SystemExit("Could not read demo pairing updates. Check the token and polling setup.") from None
    if len(matches) != 1:
        raise SystemExit("No unique demo chat matched. Retry after checking the bot.")
    print(f"Demo chat ID for Admin link setup, keep off camera: {matches.pop()}")


if __name__ == "__main__":
    main()
