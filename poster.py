"""
Posts the contents of message.txt once to every chat in a Telegram folder, then exits.
GitHub Actions runs this on a schedule (see .github/workflows/post.yml).
"""
import asyncio
import os
import random
import sys

from telethon import TelegramClient, errors, functions, types
from telethon.sessions import StringSession

API_ID = int(os.environ["TG_API_ID"])
API_HASH = os.environ["TG_API_HASH"]
SESSION = os.environ["TG_SESSION"]
FOLDER_NAME = os.environ["FOLDER_NAME"]

with open("message.txt", encoding="utf-8") as f:
    MESSAGE = f.read().strip()


def folder_title(f):
    return f.title if isinstance(f.title, str) else f.title.text


async def get_folder_peers(client):
    result = await client(functions.messages.GetDialogFiltersRequest())
    filters = getattr(result, "filters", result)
    for f in filters:
        if isinstance(f, (types.DialogFilter, types.DialogFilterChatlist)):
            if folder_title(f) == FOLDER_NAME:
                return list(f.pinned_peers) + list(f.include_peers)
    sys.exit(f"Folder '{FOLDER_NAME}' not found - check the exact name")


async def main():
    client = TelegramClient(StringSession(SESSION), API_ID, API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        sys.exit("Session is invalid or was logged out - generate a new TG_SESSION")

    peers = await get_folder_peers(client)
    print(f"Posting to {len(peers)} chats")
    sent = 0

    for peer in peers:
        try:
            await client.send_message(peer, MESSAGE, link_preview=True)
            sent += 1
            print("  sent")
        except errors.FloodWaitError as e:
            if e.seconds > 120:
                print(f"  Telegram asked for a {e.seconds}s pause - stopping this round")
                break
            await asyncio.sleep(e.seconds + 5)
        except (errors.ChatWriteForbiddenError, errors.SlowModeWaitError,
                errors.UserBannedInChannelError, errors.ChannelPrivateError) as e:
            print(f"  skipped a chat: {type(e).__name__}")
        # Randomized gap between groups looks less robotic than a fixed one
        await asyncio.sleep(random.uniform(8, 20))

    await client.disconnect()
    print(f"Done: {sent}/{len(peers)} sent")
    if sent == 0:
        sys.exit("Nothing was sent - check the log above")  # makes GitHub email you


asyncio.run(main())
