"""Create a disposable Compose configuration and synthetic sources."""

import json
import os
from pathlib import Path
from secrets import token_urlsafe
import sqlite3


def main():
    root = Path(__file__).resolve().parents[1] / ".rag-platform"
    config_root = root / "config"
    data = root / "data"
    documents = data / "documents"
    config_root.mkdir(parents=True, exist_ok=True)
    documents.mkdir(parents=True, exist_ok=True)
    config_path = config_root / "config.local.json"
    if not config_path.exists():
        config_path.write_text(json.dumps({
            "users": {"demo": {"token_env": "RAG_API_TOKEN", "sources": ["inventory", "docs"], "admin": True}},
            "sources": {
                "inventory": {"kind": "sql", "url_env": "DEMO_DB_URL",
                              "tables": {"products": ["id", "name", "price", "day"]}},
                "docs": {"kind": "files", "root": "/workspace/documents", "allow_model_egress": True},
            },
            "connector_templates": {"handbook": {"kind": "files", "root": "/workspace/documents"}},
        }, indent=2) + "\n", encoding="utf-8")
    database = data / "inventory.db"
    if not database.exists():
        with sqlite3.connect(database) as connection:
            connection.execute("CREATE TABLE products (id INTEGER PRIMARY KEY, name TEXT, price INTEGER, day TEXT)")
            connection.executemany("INSERT INTO products VALUES (?, ?, ?, ?)", [
                (1, "Notebook", 15, "2026-01-01"), (2, "Pencil", 2, "2026-01-02"), (3, "Lamp", 40, "2026-01-03"),
            ])
    handbook = documents / "handbook.txt"
    if not handbook.exists():
        handbook.write_text("Returns are accepted within 30 days with a receipt.\n", encoding="utf-8")
    env_path = root / ".env"
    if not env_path.exists():
        settings = {variable: token_urlsafe(32) for variable in (
            "RAG_API_TOKEN", "RAG_POSTGRES_PASSWORD", "RAG_QDRANT_API_KEY", "RAG_REDIS_PASSWORD", "RAG_STORAGE_NAMESPACE",
        )}
        settings.update(DEMO_DB_URL="sqlite:////workspace/inventory.db", RAG_AGENT_ENABLED="false")
        if hasattr(os, "getuid") and os.getuid() != 0:
            settings.update(RAG_CONTAINER_UID=str(os.getuid()), RAG_CONTAINER_GID=str(os.getgid()))
        fd = os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as env:
            env.writelines(f"{key}={value}\n" for key, value in settings.items())
    print("Compose demo ready. Use the RAG_API_TOKEN in .rag-platform/.env to authenticate.")


if __name__ == "__main__":
    main()
