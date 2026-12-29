from __future__ import annotations

import asyncio
import json

from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory, init_db_engine
from app.modules.search.service import search_engine


async def main() -> None:
    settings = get_settings()
    init_db_engine(settings.database_url, settings.db_echo)
    try:
        async with get_session_factory()() as db:
            info = await search_engine.build_from_db(db)
        print(json.dumps(info, ensure_ascii=False, indent=2))
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
