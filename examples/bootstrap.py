"""Generate synthetic demo sources; never commit generated tokens or databases."""
import json
import secrets
import sqlite3
from pathlib import Path

root = Path(__file__).resolve().parent
db = root / "demo.db"
with sqlite3.connect(db) as c:
    c.execute("CREATE TABLE IF NOT EXISTS products (name TEXT PRIMARY KEY, category TEXT, price REAL)")
    c.executemany("INSERT OR REPLACE INTO products VALUES (?, ?, ?)",
                  [("Notebook", "office", 15), ("Pencil", "office", 2), ("Lamp", "home", 40)])
docs = root / "documents"
docs.mkdir(exist_ok=True)
(docs / "handbook.txt").write_text("Returns are accepted within 30 days with a receipt.")
config = {"users": {"demo": {"token_env": "RAG_API_TOKEN", "sources": ["inventory", "docs"], "admin": True}},
          "sources": {"inventory": {"kind": "sql", "url_env": "DEMO_DB_URL",
                                    "tables": {"products": ["name", "category", "price"]}},
                      "docs": {"kind": "files", "root": str(docs)}}}
path = root / "config.local.json"
path.write_text(json.dumps(config, indent=2))
print("Set these environment variables (keep token private):")
print("RAG_CONFIG=" + str(path))
print("DEMO_DB_URL=sqlite:///" + str(db))
print("RAG_API_TOKEN=" + secrets.token_urlsafe(32))
