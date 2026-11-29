"""
Posts the contents of message.txt once to every chat in a Telegram folder, then exits.
- Groups that reject the post (Stars required, no text-only posts, banned, slow mode...)
  are skipped and logged - the run continues with the rest.
- Groups listed in skip.txt are never posted to.
- After each run, a summary is sent to your Saved Messages (the previous summary is deleted,
  so only the latest one is kept).
GitHub Actions runs this on a schedule (see .github/workflows/post.yml).
"""
import asyncio
import os
import random
import sys
from datetime import datetime, timedelta, timezone

from telethon import TelegramClient, errors, functions, types, utils
from telethon.sessions import StringSession

API_ID = int(os.environ["TG_API_ID"])
API_HASH = os.environ["TG_API_HASH"]
SESSION = os.environ["TG_SESSION"]
FOLDER_NAME = os.environ["FOLDER_NAME"].strip()

SUMMARY_TAG = "#tgposter_summary"         # used to find and delete the previous summary
LOCAL_TZ = timezone(timedelta(hours=4))   # UAE time, for the summary timestamp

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
    return f"{code} - {e}"  # full detail for unrecognised errors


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
    print(f"Folder '{FOLDER_NAME}' not found. {len(names)} other folders exist - check the exact name in Telegram.")
    sys.exit(1)


def peer_key(p):
    try:
        return utils.get_peer_id(p)
    except Exception:
        return None


async def prefetch_entities(client, peers):
    """Look up all chats in a few batched requests instead of one request per chat.
    Any chat that can't be batched is simply looked up one by one later, as before."""
    cache = {}
    for i in range(0, len(peers), 40):
        chunk = peers[i:i + 40]
        try:
            entities = await client.get_entity(chunk)
        except Exception as e:
            print(f"Batch lookup failed for {len(chunk)} chats ({type(e).__name__}) - using one-by-one lookup for them")
            continue
        for ent in entities:
            key = peer_key(ent)
            if key is not None:
                cache[key] = ent
    return cache


async def send_summary(client, total, sent, skipped, failed, stopped_early):
    """Replace the previous summary in Saved Messages with this run's summary."""
    lines = [
        f"📊 Poster run - {datetime.now(LOCAL_TZ):%d %b, %I:%M %p} (UAE)",
        f"Folder: {FOLDER_NAME} ({total} chats)",
        "",
        f"✅ Sent: {len(sent)}",
        f"⏭ Skipped: {len(skipped)}",
        f"❌ Failed: {len(failed)}",
    ]
    for name, reason in failed:
        lines.append(f"   • {name}: {reason}")
    if stopped_early:
        lines += ["", "⚠️ Round stopped early - Telegram asked the account to pause."]
    if not sent:
        lines += ["", "🚨 Nothing was sent this run - check GitHub Actions."]
    lines += ["", SUMMARY_TAG]

    try:
        old = [m.id async for m in client.iter_messages("me", search=SUMMARY_TAG, limit=20)]
        if old:
            await client.delete_messages("me", old)
        await client.send_message("me", "\n".join(lines), parse_mode=None, link_preview=False)
        print("Summary sent to Saved Messages")
    except Exception as e:  # never let the summary break the run
        print("Could not send summary:", e)


async def main():
    client = TelegramClient(StringSession(SESSION), API_ID, API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        sys.exit("Session is invalid or was logged out - generate a new TG_SESSION")

    peers = await get_folder_peers(client)
    print(f"Folder '{FOLDER_NAME}': {len(peers)} chats")
    cache = await prefetch_entities(client, peers)
    print(f"Batch lookup: {len(cache)} of {len(peers)} chats\n")
    sent, skipped, failed = [], [], []
    stopped_early = False

    for idx, peer in enumerate(peers, 1):
        label = f"#{idx}"   # public-safe label for the GitHub log
        pid = getattr(peer, "channel_id", None) or getattr(peer, "chat_id", None) or getattr(peer, "user_id", "?")
        name = f"unknown chat (id {pid})"
        try:
            entity = cache.get(peer_key(peer))
            if entity is None:
                entity = await client.get_entity(peer)
            name = chat_name(entity)

            if any(s in name.casefold() for s in SKIP):
                skipped.append(name)
                print(f"  SKIP  {label}  (in skip.txt)")
                continue

            await client.send_message(entity, MESSAGE, link_preview=True)
            sent.append(name)
            print(f"  SENT  {label}")

        except errors.FloodWaitError as e:
            if e.seconds > 120:
                failed.append((name, f"Telegram flood limit ({e.seconds}s) - round stopped early"))
                print(f"  STOP  Telegram asked for a {e.seconds}s pause - ending this round")
                stopped_early = True
                break
            failed.append((name, f"flood wait {e.seconds}s - will try again next round"))
            print(f"  WAIT  {e.seconds}s flood wait at {label}")
            await asyncio.sleep(e.seconds + 5)

        except Exception as e:  # any other problem: log it and move on to the next group
            reason = friendly_reason(e)
            failed.append((name, reason))
            print(f"  FAIL  {label}: {reason}")

        await asyncio.sleep(random.uniform(2, 4))

    print("\n========== SUMMARY ==========")
    print(f"Sent:    {len(sent)}")
    print(f"Skipped: {len(skipped)} (skip.txt)")
    print(f"Failed:  {len(failed)}")
    for _name, reason in failed:
        print(f"   - {reason[:90]}")
    print("(group names are in your Telegram Saved Messages summary)")

    await send_summary(client, len(peers), sent, skipped, failed, stopped_early)
    await client.disconnect()

    if not sent:
        sys.exit("Nothing was sent - check the log above")  # makes GitHub email you


asyncio.run(main())
