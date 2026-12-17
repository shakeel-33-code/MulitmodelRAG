"""Tenant-scoped ingestion jobs with renewable leases and idempotent enqueue."""

from time import time
from uuid import uuid4

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .state import active_ingestion, ingestion_jobs as jobs

MAX_ATTEMPTS = 3
PUBLIC_FIELDS = ("id", "source", "state", "attempts", "created_at", "updated_at", "diagnostic", "result")


class QueueBusy(Exception):
    """A source already has an active refresh with a different request key."""


class IngestionQueue:
    def __init__(self, store, namespace, lease_seconds=60):
        self.store = store
        self.namespace = namespace
        self.lease_seconds = lease_seconds

    def enqueue(self, *, scope, source, tenant, actor, request_key=None, scheduled=False):
        explicit = request_key is not None
        request_key = request_key or uuid4().hex
        same_request = and_(jobs.c.scope == scope, jobs.c.request_key == request_key)
        insert = postgres_insert if self.store.is_postgres else sqlite_insert
        for _ in range(3):
            now = time()
            with self.store.engine.begin() as connection:
                statement = insert(jobs).values(
                    id=uuid4().hex, namespace=self.namespace, scope=scope, source=source, tenant=tenant,
                    actor=actor, scheduled=scheduled,
                    request_key=request_key, state="queued", attempts=0, created_at=now, updated_at=now, available_at=now,
                ).on_conflict_do_nothing().returning(*jobs.c)
                row = connection.execute(statement).mappings().one_or_none()
                if row is not None:
                    return self.public(row)
                existing = select(jobs).where(or_(same_request, and_(jobs.c.scope == scope, active_ingestion)))
                row = connection.execute(existing.order_by(same_request.desc()).limit(1)).mappings().one_or_none()
                if row is not None:
                    if explicit and row["request_key"] != request_key:
                        raise QueueBusy("source already has an active refresh")
                    return self.public(row)
        raise RuntimeError("ingestion queue changed during enqueue")

    def claim(self):
        now = time()
        namespace = jobs.c.namespace == self.namespace
        expired = and_(namespace, jobs.c.state == "running", jobs.c.lease_until <= now)
        queued = and_(namespace, jobs.c.state == "queued", jobs.c.available_at <= now)
        with self.store.engine.begin() as connection:
            if not self.store.is_postgres:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            connection.execute(update(jobs).where(expired, jobs.c.attempts >= MAX_ATTEMPTS).values(
                state="failed", diagnostic="lease_expired", updated_at=now, lease_token=None, lease_until=None,
            ))
            next_job = select(jobs.c.id).where(or_(queued, expired), jobs.c.attempts < MAX_ATTEMPTS).order_by(
                jobs.c.available_at, jobs.c.created_at, jobs.c.id,
            ).limit(1)
            if self.store.is_postgres:
                next_job = next_job.with_for_update(skip_locked=True)
            ident = connection.scalar(next_job)
            if ident is None:
                return None
            statement = update(jobs).where(jobs.c.id == ident).values(
                state="running", attempts=jobs.c.attempts + 1, updated_at=now,
                lease_token=uuid4().hex, lease_until=now + self.lease_seconds,
            ).returning(*jobs.c)
            return dict(connection.execute(statement).mappings().one())

    def _owned(self, job, now):
        return and_(jobs.c.id == job["id"], jobs.c.state == "running", jobs.c.lease_token == job["lease_token"],
                    jobs.c.lease_until > now)

    def renew(self, job):
        now = time()
        with self.store.engine.begin() as connection:
            return connection.scalar(update(jobs).where(self._owned(job, now)).values(
                lease_until=now + self.lease_seconds, updated_at=now,
            ).returning(jobs.c.id)) is not None

    def guard(self, connection, job):
        return connection.scalar(select(jobs.c.id).where(self._owned(job, time())).with_for_update()) is not None

    def complete(self, connection, job, result):
        statement = update(jobs).where(jobs.c.id == job["id"], jobs.c.lease_token == job["lease_token"]).values(
            state="succeeded", updated_at=time(), diagnostic=None, result=result, lease_token=None, lease_until=None,
        ).returning(jobs.c.id)
        if connection.scalar(statement) is None:
            raise ValueError("ingestion lease no longer owns the job")

    def fail(self, job, diagnostic, *, retry):
        now = time()
        reschedule = retry and job["attempts"] < MAX_ATTEMPTS
        with self.store.engine.begin() as connection:
            connection.execute(update(jobs).where(self._owned(job, now)).values(
                state="queued" if reschedule else "failed", diagnostic=diagnostic, updated_at=now,
                available_at=now + 2 ** job["attempts"] if reschedule else now, lease_token=None, lease_until=None,
            ))

    def recent(self, tenant, grants, limit, ident=None):
        statement = select(jobs).where(jobs.c.namespace == self.namespace, jobs.c.tenant == tenant, jobs.c.source.in_(grants))
        if ident is not None:
            statement = statement.where(jobs.c.id == ident)
        statement = statement.order_by(jobs.c.created_at.desc(), jobs.c.id).limit(limit)
        with self.store.engine.connect() as connection:
            return [self.public(row) for row in connection.execute(statement).mappings()]

    def prune(self):
        with self.store.engine.begin() as connection:
            connection.execute(delete(jobs).where(jobs.c.namespace == self.namespace, jobs.c.state.in_(("succeeded", "failed")),
                                                  jobs.c.updated_at < time() - 7 * 86400))

    @staticmethod
    def public(row):
        return {field: row[field] for field in PUBLIC_FIELDS}
