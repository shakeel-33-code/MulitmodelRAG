"""Regression tests for cross-source evidence starvation under RRF."""
from ragcore.orchestrator import fuse
from ragcore.connectors import FileConnector
from PIL import Image


def hit(source, ref, modality="document"):
    return {"source": source, "ref": ref, "modality": modality,
            "text": "matching evidence", "score": 1}


def test_hybrid_preserves_minority_source_under_rank_pressure():
    documents = [hit("docs", f"doc-{i:02}") for i in range(20)]
    image = hit("images", "map.jpg", "image_metadata")
    groups = [documents, list(documents), [image]]
    assert {h["source"] for h in fuse(groups, 10)} == {"docs"}
    selected = fuse(groups, 10, diversify=True)
    assert len(selected) == 10
    assert {h["source"] for h in selected} == {"docs", "images"}
    assert any(h["ref"] == "map.jpg" for h in selected)
    assert len({(h["source"], h["ref"], h["modality"]) for h in selected}) == 10


def test_hybrid_keeps_modality_within_single_source():
    docs = [hit("mixed", f"doc-{i:02}") for i in range(20)]
    image = hit("mixed", "map.jpg", "image_metadata")
    trend = hit("mixed", "trend", "analytics")
    selected = fuse([docs, docs, [image, trend]], 4, diversify=True)
    assert {h["modality"] for h in selected} == {"document", "image_metadata", "analytics"}


def test_fusion_respects_small_budget_and_empty_sources():
    docs = [hit("docs", "one")]
    image = hit("images", "map", "image_metadata")
    assert len(fuse([docs, docs, [image], []], 1, diversify=True)) == 1
    assert fuse([[], []], 10, diversify=True) == []
    assert fuse([docs, []], 10, diversify=True)[0]["source"] == "docs"


def test_fusion_is_deterministic_and_does_not_double_count_duplicate_in_group():
    a, b = hit("a", "1"), hit("b", "1")
    left = fuse([[a, a], [b]], 2, diversify=True)
    right = fuse([[b], [a, a]], 2, diversify=True)
    assert left == right
    assert left[0]["fusion_score"] == left[1]["fusion_score"]


def test_image_sidecar_is_not_a_competing_document(tmp_path):
    Image.new("RGB", (12, 12)).save(tmp_path / "map.png")
    (tmp_path / "map.png.caption.txt").write_text("ground shaking map")
    (tmp_path / "notes.txt").write_text("ground shaking notes")
    source = FileConnector("mixed", {"root": str(tmp_path)})
    hits = source.search("ground shaking", 20)
    assert any(h.get("image_ref") == "map.png" for h in hits)
    assert not any("map.png.caption.txt#" in h["ref"] for h in hits)
    assert any("notes.txt#" in h["ref"] for h in hits)
