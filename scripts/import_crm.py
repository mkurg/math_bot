"""Import reviewed CRM records from JSON. Does not send Telegram messages."""

import argparse
import asyncio
import sys
from pathlib import Path

from app.config import get_settings
from app.database.session import create_engine_and_sessionmaker
from app.services.crm_import import CrmBundle, import_bundle
from app.services.users import ensure_initial_records


async def run(bundle: CrmBundle) -> None:
    settings = get_settings()
    engine, sessions = create_engine_and_sessionmaker(settings.database_url)
    try:
        async with sessions() as session, session.begin():
            await ensure_initial_records(session, settings)
            applied = await import_bundle(session, settings, bundle)
        print("CRM import applied." if applied else "CRM import already applied; no changes.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="JSON file, or - for standard input")
    source = parser.parse_args().source
    raw = sys.stdin.read() if source == "-" else Path(source).read_text()
    asyncio.run(run(CrmBundle.model_validate_json(raw)))
