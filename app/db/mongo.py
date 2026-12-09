"""MongoDB connection (PyMongo's async client) and indexes from section 8."""

from __future__ import annotations

import logging

from pymongo import ASCENDING, DESCENDING, AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from app.config import Settings

logger = logging.getLogger(__name__)

JOB_TTL_SECONDS = 60 * 24 * 60 * 60  # keep jobs for 60 days


async def connect(settings: Settings) -> tuple[AsyncMongoClient, AsyncDatabase]:
    client: AsyncMongoClient = AsyncMongoClient(
        settings.mongo_uri.get_secret_value(),
        tz_aware=True,
        serverSelectionTimeoutMS=10_000,
        connectTimeoutMS=10_000,
    )
    try:
        await client.admin.command("ping")
        db = client[settings.mongo_db]
        await ensure_indexes(db)
    except Exception:
        await client.close()
        raise
    logger.info("Connected to MongoDB database %r", settings.mongo_db)
    return client, db


async def ensure_indexes(db: AsyncDatabase) -> None:
    jobs = db["jobs"]
    await jobs.create_index([("fingerprint", ASCENDING)], unique=True, name="fingerprint_unique")
    await jobs.create_index([("status", ASCENDING)], name="status")
    await jobs.create_index([("posted_at", DESCENDING)], name="posted_at_desc")
    # The job lists and the alert run ask for "these statuses, posted since then".
    await jobs.create_index([("status", ASCENDING), ("posted_at", DESCENDING)], name="status_posted_at")
    await jobs.create_index(
        [("created_at", ASCENDING)], expireAfterSeconds=JOB_TTL_SECONDS, name="created_at_ttl"
    )

    mails = db["mails"]
    await mails.create_index([("key", ASCENDING)], unique=True, name="key_unique")
    await mails.create_index([("status", ASCENDING)], name="status")
    await mails.create_index([("received_at", DESCENDING)], name="received_at_desc")

    applications = db["applications"]  # _id is the job fingerprint, so one application per job
    await applications.create_index([("status", ASCENDING), ("applied_at", DESCENDING)], name="status_applied_at")
