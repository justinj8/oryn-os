"""python -m oryn.seed [--no-backfill] [--days N]"""

import argparse
import asyncio

from oryn.core.logging import configure_logging, log
from oryn.orchestration.client import get_temporal_client
from oryn.seed.backfill import backfill
from oryn.seed.fixtures import seed_base


async def main() -> None:
    p = argparse.ArgumentParser(description="Seed Oryn OS demo data")
    p.add_argument("--no-backfill", action="store_true")
    p.add_argument("--days", type=int, default=14)
    args = p.parse_args()
    configure_logging()
    # First: a workspace that already exists isn't filled again, so nothing may be made before Temporal answers.
    client = await get_temporal_client()
    summary = await seed_base()
    log.info("seed.base", tenants=[t.slug for t in summary.tenants], created=summary.created)
    from oryn.services.schedules import resync_all

    log.info("seed.schedules", started=await resync_all(client))
    if args.no_backfill or not summary.created:
        log.info("seed.backfill_skipped", reason="flag" if args.no_backfill else "tenants already existed")
        return
    result = await backfill(client, days=args.days, tenants=summary.created)
    log.info("seed.backfill_done", runs=result.runs_started, approvals_decided=result.approvals_decided)


if __name__ == "__main__":
    asyncio.run(main())
