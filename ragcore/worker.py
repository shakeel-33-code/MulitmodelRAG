"""Process durable ingestion jobs using the same source configuration as the API."""

import argparse
from contextlib import ExitStack, contextmanager
import json
import logging
import os
from pathlib import Path
import signal
from threading import Event, Thread
from time import monotonic, time
from types import SimpleNamespace

from dotenv import load_dotenv

from .connectors import build_sources
from .embedding_cache import cache_from_environment
from .enterprise.tenant import tenant, validate as validate_tenants
from .ingestion import scan
from .ingestion_jobs import IngestionQueue, QueueBusy
from .qdrant_index import QdrantIndex
from .state import StateStore
from .vector_index import index_from_environment

log = logging.getLogger("ragcore.worker")


class SourceChanged(Exception):
    """The job's source or actor is no longer authorized for the same scope."""


class Worker:
    def __init__(self, queue, index, config_path):
        self.queue = queue
        self.index = index
        self.config_path = Path(config_path)

    def _configuration(self):
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        validate_tenants(config)
        return config

    @staticmethod
    def interval(spec):
        return spec.get("sync_interval_seconds", 0)

    def _approved_spec(self, config, job):
        spec = config.get("sources", {}).get(job["source"])
        if not spec or tenant(spec) != job["tenant"] or not spec.get("allow_model_egress", False):
            raise SourceChanged()
        if job["scheduled"]:
            if not self.interval(spec):
                raise SourceChanged()
        else:
            actor = config["users"].get(job["actor"])
            if not actor or not actor.get("admin") or tenant(actor) != job["tenant"] or job["source"] not in actor["sources"]:
                raise SourceChanged()
        if self.index.scope_for(SimpleNamespace(name=job["source"], spec=spec)) != job["scope"]:
            raise SourceChanged()
        return spec

    @contextmanager
    def _heartbeat(self, job):
        stop = Event()

        def maintain():
            while not stop.wait(self.queue.lease_seconds / 3):
                try:
                    if not self.queue.renew(job):
                        return
                except Exception:
                    log.warning("ingestion lease renewal unavailable for %s", job["id"])

        thread = Thread(target=maintain, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(timeout=5)

    def run_once(self):
        job = self.queue.claim()
        if job is None:
            return False
        try:
            with self._heartbeat(job), ExitStack() as resources:
                config = self._configuration()
                spec = self._approved_spec(config, job)
                name = job["source"]
                source = build_sources({"sources": {name: spec}, "extensions": config.get("extensions", [])})[name]
                resources.callback(source.close)
                hits = scan(source)

                def guard(connection):
                    try:
                        self._approved_spec(self._configuration(), job)
                    except SourceChanged:
                        return False
                    return self.queue.guard(connection, job)

                self.index.publish(source, hits, guard=guard,
                                   complete=lambda connection, result: self.queue.complete(connection, job, result))
                log.info("published ingestion job %s", job["id"])
        except SourceChanged:
            self.queue.fail(job, "source_or_grant_changed", retry=False)
        except Exception:
            self.queue.fail(job, "refresh_failed", retry=True)
            log.warning("ingestion refresh failed for %s", job["id"])
        return True

    def maintenance(self):
        now = time()
        for name, spec in self._configuration().get("sources", {}).items():
            interval = self.interval(spec)
            if not interval or not spec.get("allow_model_egress", False) or not os.getenv("RAG_EMBED_URL"):
                continue
            source = SimpleNamespace(name=name, spec=spec)
            status = self.index.status(source)
            if status["built_at"] is not None and now - status["built_at"] < interval:
                continue
            try:
                self.queue.enqueue(scope=self.index.scope_for(source), source=name, tenant=tenant(spec),
                                   actor="scheduler", scheduled=True, request_key=f"schedule:{int(now // interval)}")
            except QueueBusy:
                continue
        self.index.prune()
        self.queue.prune()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file")
    parser.add_argument("--once", action="store_true", help="Process at most one queued job and exit")
    args = parser.parse_args()
    if args.env_file:
        load_dotenv(args.env_file)
    logging.basicConfig(level=logging.INFO)
    stop = Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    with ExitStack() as resources:
        store = StateStore(os.environ["RAG_STATE_URL"])
        resources.callback(store.close)
        cache = cache_from_environment()
        if cache is not None:
            resources.callback(cache.close)
        index = index_from_environment(store, cache)
        resources.callback(index.close)
        if not isinstance(index, QdrantIndex):
            parser.error("distributed ingestion requires RAG_QDRANT_URL")
        worker = Worker(IngestionQueue(store, index.namespace), index, os.environ["RAG_CONFIG"])
        if args.once:
            worker.run_once()
            return
        next_maintenance = 0.0
        while not stop.is_set():
            if monotonic() >= next_maintenance:
                try:
                    worker.maintenance()
                except Exception:
                    log.warning("ingestion maintenance unavailable")
                next_maintenance = monotonic() + 30
            try:
                if not worker.run_once():
                    stop.wait(1)
            except Exception:
                log.warning("ingestion queue unavailable")
                stop.wait(2)


if __name__ == "__main__":
    main()
