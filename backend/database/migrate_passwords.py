"""Preview password migration; pass --apply to update the configured database."""
import argparse
import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from motor.motor_asyncio import AsyncIOMotorClient
from cryptography.fernet import InvalidToken
from app.config import settings
from app.services.passwords import migrate_legacy_hash


async def migrate_users(collection, apply=False):
    counts = dict(argon2=0, sha256_requires_login=0, legacy=0, invalid=0, migrated=0, changed_concurrently=0)
    async for user in collection.find({}, {"id": 1, "password_hash": 1}):
        stored = user.get("password_hash")
        if not isinstance(stored, str) or not stored:
            counts["invalid"] += 1
        elif stored.startswith("$argon2"):
            counts["argon2"] += 1
        elif re.fullmatch(r"[a-fA-F0-9]{64}", stored):
            counts["sha256_requires_login"] += 1
        else:
            counts["legacy"] += 1
            if not apply:
                continue
            try:
                upgraded = await asyncio.to_thread(migrate_legacy_hash, stored)
            except (InvalidToken, ValueError, TypeError, UnicodeError):
                counts["invalid"] += 1
                continue
            result = await collection.update_one(
                {"_id": user["_id"], "password_hash": stored},
                {"$set": {"password_hash": upgraded}, "$unset": {"plain_password": "", "password": ""}},
            )
            counts["migrated" if result.modified_count else "changed_concurrently"] += 1
    if apply:
        await collection.update_many({}, {"$unset": {"plain_password": "", "password": ""}})
    return counts


async def main(apply=False):
    client = AsyncIOMotorClient(settings.mongodb_url, serverSelectionTimeoutMS=5000)
    try:
        counts = await migrate_users(client[settings.mongodb_db_name].users, apply)
        print("APPLY" if apply else "PREVIEW (no database writes)")
        for key, count in counts.items():
            print(f"{key}: {count}")
    finally:
        client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Write Argon2id hashes after taking a private backup")
    args = parser.parse_args()
    try:
        asyncio.run(main(args.apply))
    except Exception:
        print("Migration failed; check database access and the legacy key. No credential values are logged.", file=sys.stderr)
        sys.exit(1)
