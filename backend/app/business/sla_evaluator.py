"""Trusted backend job. Run one sweep or opt into a minute loop with --loop."""

import argparse
import asyncio
import logging
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from app.models import Complaint, Hotel, Review
from app.models.enums import ComplaintStatus

from .policies import ACTIONABLE
from .sessions import business_engine, sessions
from .sla_alerts import evaluate_locked

logger = logging.getLogger(__name__)
ACTIVE = (*ACTIONABLE, ComplaintStatus.PENDING_APPROVAL)


@dataclass(frozen=True)
class Batch:
    after: UUID | None
    evaluated: int
    skipped: int
    unavailable: int
    failed: int


async def _candidate(hotel_id, review_id, complaint_id):
    for attempt in range(3):
        try:
            async with sessions.begin() as session:
                hotel = await session.scalar(select(Hotel.id).where(
                    Hotel.id == hotel_id, Hotel.is_active, Hotel.deleted_at.is_(None)
                ).with_for_update(read=True, skip_locked=True))
                if hotel is None:
                    return "skipped"
                review = await session.scalar(select(Review.id).where(
                    Review.hotel_id == hotel, Review.id == review_id, Review.deleted_at.is_(None)
                ).with_for_update(skip_locked=True))
                if review is None:
                    return "skipped"
                ticket = await session.scalar(select(Complaint).where(
                    Complaint.hotel_id == hotel, Complaint.review_id == review,
                    Complaint.id == complaint_id, Complaint.deleted_at.is_(None),
                    Complaint.status.in_(ACTIVE),
                ).with_for_update(skip_locked=True))
                if ticket is None:
                    return "skipped"
                instant = await session.scalar(select(func.clock_timestamp()))
                result = await evaluate_locked(session, ticket, instant, strict=False)
            return "evaluated" if result.timing is not None else "unavailable"
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) not in ("40P01", "40001") or attempt == 2:
                raise


async def run_batch(*, after: UUID | None = None, limit: int = 100) -> Batch:
    """Keyset page over the primary key, including closed rows in the scan bound."""
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("Batch size must be between 1 and 500")
    query = select(Complaint.hotel_id, Complaint.review_id, Complaint.id,
                   Complaint.status, Complaint.deleted_at).order_by(Complaint.id).limit(limit + 1)
    if after is not None:
        query = query.where(Complaint.id > after)
    async with sessions.begin() as session:
        rows = (await session.execute(query)).all()
    counts = dict(evaluated=0, skipped=0, unavailable=0, failed=0)
    for row in rows[:limit]:
        if row.status not in ACTIVE or row.deleted_at is not None:
            counts["skipped"] += 1
            continue
        try:
            outcome = await _candidate(row.hotel_id, row.review_id, row.id)
            counts[outcome] += 1
        except Exception:
            # Never log SQL, guest content or credentials. The next sweep retries this ticket.
            logger.error("SLA candidate failed")
            counts["failed"] += 1
    cursor = rows[limit - 1].id if len(rows) > limit else None
    return Batch(cursor, **counts)


async def sweep(limit: int = 100) -> int:
    after = None
    failures = 0
    while True:
        batch = await run_batch(after=after, limit=limit)
        logger.info("SLA batch evaluated=%d skipped=%d unavailable=%d failed=%d",
                    batch.evaluated, batch.skipped, batch.unavailable, batch.failed)
        failures += batch.failed
        after = batch.after
        if after is None:
            return failures


async def _main(loop, limit):
    try:
        while True:
            start = asyncio.get_running_loop().time()
            try:
                failures = await sweep(limit)
            except Exception:
                logger.error("SLA sweep failed")
                failures = 1
            if not loop:
                return int(bool(failures))
            elapsed = asyncio.get_running_loop().time() - start
            await asyncio.sleep(max(0, 60 - elapsed))
    finally:
        await business_engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--batch-size", type=int, default=100)
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 500:
        parser.error("Batch size must be between 1 and 500")
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(asyncio.run(_main(args.loop, args.batch_size)))
