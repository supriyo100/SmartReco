"""Golden-set instruments: the metrics, the label file, and the CI gate.

None of these touch the database: the metric functions are pure, the label
file is checked against the catalog JSON on disk, and the gate is fed a
results document directly.
"""
from __future__ import annotations

import json
import math
import pathlib

import pytest

from evals.metrics import mrr, ndcg_at_k

GOLDEN = pathlib.Path("evals/golden")


def test_ndcg_perfect_is_one():
    gains = {"a": 3, "b": 2, "c": 1}
    assert ndcg_at_k(["a", "b", "c"], gains, 3) == pytest.approx(1.0)


def test_ndcg_known_value():
    # DCG  = 1/log2(2) + 3/log2(3) + 0          = 1 + 1.892789 = 2.892789
    # IDCG = 3/log2(2) + 1/log2(3)              = 3 + 0.630930 = 3.630930
    expected = (1 + 3 / math.log2(3)) / (3 + 1 / math.log2(3))
    assert ndcg_at_k(["a", "b", "c"], {"a": 1, "b": 3}, 3) == pytest.approx(expected)
    assert expected == pytest.approx(0.79671, abs=1e-5)


def test_mrr():
    assert mrr(["x", "y", "a"], {"a"}) == pytest.approx(1 / 3)
    assert mrr(["a"], {"a"}) == 1.0
    assert mrr(["x", "y"], {"a"}) == 0.0


def _slugs(directory: str) -> set[str]:
    return {p.stem for p in pathlib.Path(directory).glob("*.json")}


@pytest.mark.parametrize("name,catalog", [("queries.jsonl", "data/synthetic"),
                                          ("queries_original.jsonl", "data/data_1")])
def test_golden_labels_reference_real_slugs(name, catalog):
    """A typo in a label silently scores as a miss forever; catch it here."""
    slugs = _slugs(catalog)
    rows = [json.loads(line) for line in (GOLDEN / name).read_text(encoding="utf-8").splitlines()
            if line.strip()]
    assert rows
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids))
    for r in rows:
        assert {"exact", "paraphrase", "skill_gap", "level", "ood"} & set(r["tags"]), r["id"]
        assert set(r["relevant"]) <= slugs, (r["id"], set(r["relevant"]) - slugs)
        assert all(0 <= g <= 3 for g in r["relevant"].values()), r["id"]
        assert ("ood" in r["tags"]) == (not r["relevant"]), r["id"]


def test_check_exits_nonzero_below_floor(tmp_path):
    from evals.golden.__main__ import main

    thresholds = tmp_path / "thresholds.json"
    thresholds.write_text(json.dumps({
        "ood_score_floor": 0.0,
        "floors": {"hybrid+cross_encoder": {"ndcg@5": 1.01}},
    }))
    results = tmp_path / "latest.json"
    results.write_text(json.dumps({
        "catalog": "synthetic",
        "systems": {"hybrid+cross_encoder": {"ndcg@5": 0.9}},
    }))
    argv = ["--check", "--results", str(results), "--thresholds", str(thresholds)]
    assert main(argv) == 1

    thresholds.write_text(json.dumps({
        "ood_score_floor": 0.0,
        "floors": {"hybrid+cross_encoder": {"ndcg@5": 0.5}},
    }))
    assert main(argv) == 0


def test_langfuse_sync_pushes_dataset_and_scores(monkeypatch):
    """--langfuse: one dataset item per row (stable ids) and one numeric
    score per system x metric on a single golden-eval trace."""
    import contextlib
    from types import SimpleNamespace

    import app.observability as obs
    from evals.golden import langfuse_sync

    calls: dict[str, list] = {"items": [], "scores": []}

    class FakeLangfuse:
        def create_dataset(self, **kw):
            calls["dataset"] = kw["name"]

        def create_dataset_item(self, **kw):
            calls["items"].append(kw["id"])

        def create_score(self, **kw):
            calls["scores"].append((kw["name"], kw["value"], kw["trace_id"]))

        @contextlib.contextmanager
        def start_as_current_observation(self, **kw):
            yield SimpleNamespace(trace_id="t1")

        def flush(self):
            calls["flushed"] = True

    monkeypatch.setattr(obs, "langfuse_client", lambda: FakeLangfuse())
    rows = [{"id": "ex01", "query": "q", "relevant": {"a": 3}, "tags": ["exact"]}]
    doc = {"catalog": "synthetic",
           "systems": {"vector": {"ndcg@5": 0.8, "ood_precision": None, "ndcg@5_by_tag": {}}}}
    assert langfuse_sync.push(rows, doc) is True
    assert calls["dataset"] == "smartreco-golden-synthetic"
    assert calls["items"] == ["synthetic-ex01"]
    assert calls["scores"] == [("vector/ndcg@5", 0.8, "t1")]
    assert calls["flushed"]

    monkeypatch.setattr(obs, "langfuse_client", lambda: None)
    assert langfuse_sync.push(rows, doc) is False
