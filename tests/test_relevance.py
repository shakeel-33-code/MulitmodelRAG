"""Near-match and candidate truncation regressions with independent relevance."""
import sqlite3
from ragcore.connectors import SQLConnector, evidence, rank


def test_near_match_phrase_and_reference_tie_breaking():
    candidates = [
        evidence("docs","a.txt","inverter instructions cover solar energy"),
        evidence("docs","b.txt","solar inverter installation instructions"),
        evidence("docs","solar-inverter.txt","installation instructions"),
        evidence("docs","z.txt","oven cleaning"),
    ]
    ranked=rank("solar inverter",candidates,4)
    assert ranked[0]["ref"] == "b.txt"
    assert ranked[1]["ref"] == "a.txt"
    assert ranked[2]["ref"] == "solar-inverter.txt"
    assert ranked[-1]["score"] == 0
    assert [h["ref"] for h in rank("",candidates,4)] == sorted(h["ref"] for h in candidates)


def test_sql_exact_match_survives_large_candidate_pool(tmp_path, monkeypatch):
    db=tmp_path/"records.db"
    with sqlite3.connect(db) as c:
        c.execute("create table inventory (name text, description text)")
        c.executemany("insert into inventory values (?, ?)",[(f"Item {i}", "solar panel") for i in range(250)])
        c.execute("insert into inventory values ('Target', 'solar inverter')")
    monkeypatch.setenv("RELEVANCE_DB",f"sqlite:///{db}")
    source=SQLConnector("records",{"url_env":"RELEVANCE_DB","tables":{"inventory":["name","description"]}})
    try:
        hits=source.search("solar inverter",1)
        assert len(hits) == 1 and "Target" in hits[0]["text"]
    finally:
        source.close()
