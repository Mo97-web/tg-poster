"""
Posts the contents of message.txt once to every chat in a Telegram folder, then exits.
- Groups that reject the post (Stars required, no text-only posts, banned, slow mode...)
  are skipped and logged - the run continues with the rest.
- Groups listed in skip.txt are never posted to.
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
FOLDER_NAME = os.environ["FOLDER_NAME"].strip()

with open("message.txt", encoding="utf-8") as f:
    MESSAGE = f.read().strip()

# skip.txt: one group name per line; lines starting with # are ignored
SKIP = []
if os.path.exists("skip.txt"):
    with open("skip.txt", encoding="utf-8") as f:
        SKIP = [line.strip().casefold() for line in f
                if line.strip() and not line.strip().startswith("#")]


def folder_title(f):
    return f.title if isinstance(f.title, str) else f.title.text


def chat_name(entity):
    return getattr(entity, "title", None) or getattr(entity, "first_name", None) or str(entity.id)


def friendly_reason(e):
    """Turn Telegram error codes into readable reasons for the log."""
    code = getattr(e, "message", None) or f"{type(e).__name__}: {e}"
    upper = code.upper()
    if "PAYMENT" in upper or "STARS" in upper:
        return "group currently requires Stars (not paid, skipped)"
    if "PLAIN" in upper:
        return "group doesn't allow text-only posts"
    if "SLOWMODE" in upper:
        return "slow mode active"
    if "BANNED" in upper or "WRITE_FORBIDDEN" in upper or "RESTRICTED" in upper:
        return "you can't post here right now (banned/restricted/admins only)"
    return code


async def get_folder_peers(client):
    result = await client(functions.messages.GetDialogFiltersRequest())
    filters = getattr(result, "filters", result)
    names = []
    for f in filters:
        if isinstance(f, (types.DialogFilter, types.DialogFilterChatlist)):
            title = folder_title(f)
            names.append(title)
            if title.strip().casefold() == FOLDER_NAME.casefold():
                return list(f.pinned_peers) + list(f.include_peers)
    print(f"Folder '{FOLDER_NAME}' not found. Your folders are:")
    for n in names:
        print("   -", n)
    sys.exit(1)


async def main():
    client = TelegramClient(StringSession(SESSION), API_ID, API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        sys.exit("Session is invalid or was logged out - generate a new TG_SESSION")

    peers = await get_folder_peers(client)
    print(f"Folder '{FOLDER_NAME}': {len(peers)} chats\n")
    sent, skipped, failed = [], [], []

    for peer in peers:
        name = "unknown chat"
        try:
            entity = await client.get_entity(peer)
            name = chat_name(entity)

            if any(s in name.casefold() for s in SKIP):
                skipped.append(name)
                print(f"  SKIP  {name}  (in skip.txt)")
                continue

            await client.send_message(entity, MESSAGE, link_preview=True)
            sent.append(name)
            print(f"  SENT  {name}")

        except errors.FloodWaitError as e:
            if e.seconds > 120:
                failed.append((name, f"Telegram flood limit ({e.seconds}s) - round stopped early"))
                print(f"  STOP  Telegram asked for a {e.seconds}s pause - ending this round")
                break
            failed.append((name, f"flood wait {e.seconds}s - will try again next round"))
            print(f"  WAIT  {e.seconds}s flood wait at {name}")
            await asyncio.sleep(e.seconds + 5)

        except Exception as e:  # any other problem: log it and move on to the next group
            reason = friendly_reason(e)
            failed.append((name, reason))
            print(f"  FAIL  {name}: {reason}")

        await asyncio.sleep(random.uniform(3, 6))

    await client.disconnect()

    print("\n========== SUMMARY ==========")
    print(f"Sent:    {len(sent)}")
    print(f"Skipped: {len(skipped)} (skip.txt)")
    print(f"Failed:  {len(failed)}")
    for name, reason in failed:
        print(f"   - {name}: {reason}")

    if not sent:
        sys.exit("Nothing was sent - check the log above")  # makes GitHub email you


asyncio.run(main())
