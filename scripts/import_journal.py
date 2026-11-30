"""Import an approved journal bundle; preview by default, --apply saves it."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from sqlalchemy import select

from app.config import get_settings
from app.database.models import User
from app.database.session import create_engine_and_sessionmaker
from app.services.journal_import import JournalBundle, import_bundle


async def run(bundle: JournalBundle, apply: bool) -> None:
    settings = get_settings()
    engine, sessions = create_engine_and_sessionmaker(settings.database_url)
    try:
        async with sessions() as session:
            async with session.begin():
                actor = await session.scalar(
                    select(User).where(User.telegram_user_id == settings.admin_telegram_id)
                )
                if actor is None:
                    raise ValueError("Владелец бота не найден.")
                result = await import_bundle(session, actor, bundle)
                if not apply:
                    await session.rollback()
                print(json.dumps({"applied": apply, **result}))
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    bundle = JournalBundle.model_validate_json(args.bundle.read_text())
    asyncio.run(run(bundle, args.apply))


if __name__ == "__main__":
    main()
