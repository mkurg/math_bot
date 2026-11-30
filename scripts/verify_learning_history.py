"""Fingerprint learning rows before an upgrade, or verify an existing baseline. Read-only DB."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.config import get_settings
from app.database.models import (
    Attempt,
    DailyDelivery,
    PracticeSession,
    Question,
    SkillMastery,
    User,
)
from app.database.session import create_engine_and_sessionmaker


async def capture(baseline: dict[str, Any] | None = None) -> dict[str, Any]:
    engine, sessions = create_engine_and_sessionmaker(get_settings().database_url)
    try:
        async with sessions() as session, session.begin():
            original_ids = (
                baseline["original_user_ids"]
                if baseline
                else list((await session.scalars(select(User.id).order_by(User.id))).all())
            )
            tables = {}
            for model in (Attempt, SkillMastery, PracticeSession, Question, DailyDelivery, User):
                query = select(model.__table__).order_by(model.id)
                if model is User:
                    query = query.where(User.id.in_(original_ids))
                rows = (await session.execute(query)).mappings().all()
                digest = hashlib.sha256(
                    json.dumps([dict(r) for r in rows], default=str, sort_keys=True).encode()
                ).hexdigest()
                tables[model.__tablename__] = dict(count=len(rows), sha256=digest)
            return dict(original_user_ids=original_ids, tables=tables)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write-baseline", type=Path)
    group.add_argument("--verify", type=Path)
    args = parser.parse_args()
    previous = json.loads(args.verify.read_text()) if args.verify else None
    current = asyncio.run(capture(previous))
    if args.write_baseline:
        args.write_baseline.write_text(json.dumps(current, indent=2))
        args.write_baseline.chmod(0o600)
        print("Baseline captured (hashes and counts only).")
    else:
        assert previous is not None
        if current != previous:
            changed = [
                name
                for name, value in current["tables"].items()
                if value != previous["tables"].get(name)
            ]
            raise SystemExit("History differs: " + ", ".join(changed))
        print("All original users and all learning-history rows match the baseline exactly.")
