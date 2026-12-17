"""Versioned application state. Source databases remain read-only."""

import time

from sqlalchemy import (JSON, Boolean, Column, Float, Index, Integer, MetaData, String, Table, UniqueConstraint,
                        create_engine, delete, select, update)
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import make_url

metadata = MetaData()
versions = Table("rag_schema_versions", metadata, Column("version", Integer, primary_key=True))
audit = Table(
    "rag_audit", metadata,
    Column("request_id", String(32), primary_key=True),
    Column("at", Float, nullable=False, index=True),
    Column("tenant", String(64)),
    Column("actor", String(128)),
    Column("method", String(16), nullable=False),
    Column("route", String(160), nullable=False),
    Column("status", Integer, nullable=False),
    Column("elapsed_ms", Float, nullable=False),
)
Index("ix_rag_audit_tenant_at", audit.c.tenant, audit.c.at)
traces = Table(
    "rag_traces", metadata,
    Column("request_id", String(32), primary_key=True),
    Column("tenant", String(64), nullable=False),
    Column("actor", String(128), nullable=False),
    Column("expires_at", Float, nullable=False, index=True),
    Column("payload", JSON, nullable=False),
)
schema_observations = Table(
    "rag_schema_observations", metadata,
    Column("source_scope", String(64), primary_key=True),
    Column("digest", String(64), nullable=False),
)
vector_manifests = Table(
    "rag_vector_manifests", metadata,
    Column("scope", String(64), primary_key=True),
    Column("revision", String(32), nullable=False),
    Column("collection", String(96)),
    Column("built_at", Float),
    Column("items", Integer, nullable=False),
    Column("dimension", Integer),
)
retired_collections = Table(
    "rag_retired_collections", metadata,
    Column("collection", String(96), primary_key=True),
    Column("namespace", String(16), nullable=False),
    Column("retire_after", Float, nullable=False),
)
ingestion_jobs = Table(
    "rag_ingestion_jobs", metadata,
    Column("id", String(32), primary_key=True),
    Column("namespace", String(16), nullable=False),
    Column("scope", String(64), nullable=False),
    Column("source", String(64), nullable=False),
    Column("tenant", String(64), nullable=False),
    Column("actor", String(128), nullable=False),
    Column("scheduled", Boolean, nullable=False),
    Column("request_key", String(128), nullable=False),
    Column("state", String(16), nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    Column("available_at", Float, nullable=False),
    Column("lease_until", Float),
    Column("lease_token", String(32)),
    Column("diagnostic", String(64)),
    Column("result", JSON),
    UniqueConstraint("scope", "request_key", name="uq_rag_ingestion_request"),
)
active_ingestion = ingestion_jobs.c.state.in_(("queued", "running"))
Index("uq_rag_ingestion_active", ingestion_jobs.c.scope, unique=True,
      sqlite_where=active_ingestion, postgresql_where=active_ingestion)
Index("ix_rag_ingestion_claim", ingestion_jobs.c.namespace, ingestion_jobs.c.state, ingestion_jobs.c.available_at)
Index("ix_rag_ingestion_tenant", ingestion_jobs.c.namespace, ingestion_jobs.c.tenant, ingestion_jobs.c.created_at)
workspace_records = Table(
    "rag_workspace_records", metadata,
    Column("kind", String(24), primary_key=True),
    Column("id", String(64), primary_key=True),
    Column("tenant", String(64), primary_key=True),
    Column("owner", String(128), primary_key=True),
    Column("revision", Integer, nullable=False),
    Column("updated_at", Float, nullable=False),
    Column("payload", JSON, nullable=False),
)
Index("ix_rag_workspace_owner", workspace_records.c.kind, workspace_records.c.tenant,
      workspace_records.c.owner, workspace_records.c.updated_at)
model_calls = Table(
    "rag_model_calls", metadata,
    Column("id", String(32), primary_key=True),
    Column("request_id", String(32), nullable=False),
    Column("tenant", String(64), nullable=False),
    Column("actor", String(128), nullable=False),
    Column("at", Float, nullable=False, index=True),
    Column("model", String(128), nullable=False),
    Column("provider", String(16), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("role", String(16), nullable=False),
    Column("status", String(32), nullable=False),
    Column("elapsed_ms", Float, nullable=False),
    Column("input_tokens", Integer),
    Column("output_tokens", Integer),
    Column("total_tokens", Integer),
    Column("cost_usd", Float),
)
Index("ix_rag_model_calls_tenant_at", model_calls.c.tenant, model_calls.c.at)
Index("ix_rag_model_calls_request", model_calls.c.tenant, model_calls.c.request_id)
MIGRATIONS = (
    (1, (audit, traces, schema_observations)), (2, (vector_manifests, retired_collections)), (3, (ingestion_jobs,)),
    (4, (workspace_records,)), (5, (model_calls,)),
)


class StateStore:
    def __init__(self, url: str):
        parsed = make_url(url)
        dialect = parsed.get_backend_name()
        if dialect == "sqlite":
            if not parsed.database or parsed.database == ":memory:" or parsed.query.get("mode") == "memory":
                raise ValueError("RAG_STATE_URL requires a persistent SQLite file")
            connect_args = {"timeout": 5}
        elif dialect == "postgresql":
            connect_args = {"connect_timeout": 3, "options": "-c statement_timeout=5000"}
        else:
            raise ValueError("RAG_STATE_URL must point to SQLite or PostgreSQL")
        self.engine = create_engine(url, pool_pre_ping=True, pool_timeout=3, connect_args=connect_args)
        self.is_postgres = dialect == "postgresql"
        self._last_prune = 0.0
        try:
            self.migrate()
        except Exception:
            self.close()
            raise

    def migrate(self):
        with self.engine.begin() as connection:
            if self.is_postgres:
                connection.exec_driver_sql("SELECT pg_advisory_xact_lock(1772068841)")
            else:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            versions.create(connection, checkfirst=True)
            installed = set(connection.scalars(select(versions.c.version)))
            supported = {version for version, _ in MIGRATIONS}
            if installed - supported:
                raise ValueError("State schema is newer than this application")
            for version, tables in MIGRATIONS:
                if version in installed:
                    continue
                metadata.create_all(connection, tables=tables)
                connection.execute(versions.insert().values(version=version))

    def ping(self):
        with self.engine.connect() as connection:
            connection.execute(select(1)).scalar_one()

    def close(self):
        self.engine.dispose()

    def record_audit(self, event):
        now = time.time()
        with self.engine.begin() as connection:
            connection.execute(audit.insert().values(at=now, **event))
            if now - self._last_prune >= 3600:
                connection.execute(delete(audit).where(audit.c.at < now - 30 * 86400))
                connection.execute(delete(traces).where(traces.c.expires_at < now))
                connection.execute(delete(model_calls).where(model_calls.c.at < now - 30 * 86400))
                self._last_prune = now

    def recent_audit(self, tenant, limit):
        query = select(audit).where(audit.c.tenant == tenant).order_by(audit.c.at.desc(), audit.c.request_id).limit(limit)
        with self.engine.connect() as connection:
            return [dict(row) for row in connection.execute(query).mappings()]

    def record_model_call(self, row):
        with self.engine.begin() as connection:
            connection.execute(model_calls.insert().values(**row))

    def recent_model_calls(self, tenant, owner, since, limit, request_id=None):
        query = select(model_calls).where(model_calls.c.tenant == tenant, model_calls.c.at >= since)
        if owner is not None:
            query = query.where(model_calls.c.actor == owner)
        if request_id is not None:
            query = query.where(model_calls.c.request_id == request_id)
        query = query.order_by(model_calls.c.at.desc(), model_calls.c.id).limit(limit)
        with self.engine.connect() as connection:
            return [dict(row) for row in connection.execute(query).mappings()]

    def put_trace(self, ident, tenant, actor, payload, ttl):
        with self.engine.begin() as connection:
            connection.execute(traces.insert().values(request_id=ident, tenant=tenant, actor=actor,
                                                       payload=payload, expires_at=time.time() + ttl))

    def get_trace(self, ident, tenant, actor):
        with self.engine.connect() as connection:
            return connection.scalar(select(traces.c.payload).where(
                traces.c.request_id == ident, traces.c.tenant == tenant, traces.c.actor == actor,
                traces.c.expires_at >= time.time(),
            ))

    def observe_schema(self, scope, digest):
        insert = postgres_insert if self.is_postgres else sqlite_insert
        first = insert(schema_observations).values(source_scope=scope, digest=digest)
        with self.engine.begin() as connection:
            statement = first.on_conflict_do_nothing(index_elements=[schema_observations.c.source_scope])
            if connection.scalar(statement.returning(schema_observations.c.digest)) is not None:
                return None
            key = schema_observations.c.source_scope == scope
            previous = connection.scalar(select(schema_observations.c.digest).where(key).with_for_update())
            if previous != digest:
                connection.execute(update(schema_observations).where(key).values(digest=digest))
            return previous != digest

    def vector_manifest(self, scope):
        with self.engine.connect() as connection:
            row = connection.execute(select(vector_manifests).where(vector_manifests.c.scope == scope)).mappings().one_or_none()
            return dict(row) if row else None

    def publish_vectors(self, scope, namespace, prior, values, guard=None, finish=None):
        with self.engine.begin() as connection:
            if guard is not None and not guard(connection):
                return False
            if prior is None:
                insert = postgres_insert if self.is_postgres else sqlite_insert
                statement = insert(vector_manifests).values(scope=scope, **values).on_conflict_do_nothing(
                    index_elements=[vector_manifests.c.scope],
                )
            else:
                statement = update(vector_manifests).where(
                    vector_manifests.c.scope == scope, vector_manifests.c.revision == prior["revision"],
                ).values(**values)
            if connection.scalar(statement.returning(vector_manifests.c.revision)) is None:
                return False
            if prior and prior["collection"]:
                connection.execute(retired_collections.insert().values(
                    collection=prior["collection"], namespace=namespace, retire_after=time.time() + 900,
                ))
            if finish is not None:
                finish(connection)
            return True

    def due_collections(self, namespace):
        with self.engine.connect() as connection:
            return list(connection.scalars(select(retired_collections.c.collection).where(
                retired_collections.c.namespace == namespace, retired_collections.c.retire_after <= time.time(),
            ).order_by(retired_collections.c.retire_after).limit(16)))

    def forget_collection(self, collection):
        with self.engine.begin() as connection:
            connection.execute(delete(retired_collections).where(retired_collections.c.collection == collection))

    def records(self, kind, tenant, owner, *, ident=None, limit=1):
        records = workspace_records
        statement = select(records).where(records.c.kind == kind, records.c.tenant == tenant, records.c.owner == owner)
        if ident is not None:
            statement = statement.where(records.c.id == ident)
        statement = statement.order_by(records.c.updated_at.desc(), records.c.id).limit(limit)
        with self.engine.connect() as connection:
            return [dict(row) for row in connection.execute(statement).mappings()]

    def save_record(self, kind, ident, tenant, owner, payload, expected=None):
        records = workspace_records
        now = time.time()
        if expected is None:
            insert = postgres_insert if self.is_postgres else sqlite_insert
            statement = insert(records).values(kind=kind, id=ident, tenant=tenant, owner=owner, revision=1,
                                               updated_at=now, payload=payload).on_conflict_do_nothing()
        else:
            statement = update(records).where(records.c.kind == kind, records.c.id == ident, records.c.tenant == tenant,
                                              records.c.owner == owner, records.c.revision == expected).values(
                revision=expected + 1, updated_at=now, payload=payload,
            )
        with self.engine.begin() as connection:
            row = connection.execute(statement.returning(records.c.revision)).scalar_one_or_none()
        return {"id": ident, "revision": row, "updated_at": now, **payload} if row is not None else None
