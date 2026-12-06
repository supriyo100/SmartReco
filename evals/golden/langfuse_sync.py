"""Push the golden set and one run's scores to Langfuse (`--langfuse`).

The queries become a Langfuse dataset (`smartreco-golden-<catalog>`, item id =
row id, so re-syncing updates rather than duplicates). Each run becomes one
trace, `golden-eval`, carrying every system × metric as a numeric score — the
Langfuse UI then charts a metric across runs, which is how a regression from a
model or prompt change is spotted after the fact.
"""
from __future__ import annotations

import logging

log = logging.getLogger("evals.golden.langfuse")


def push(rows: list[dict], doc: dict) -> bool:
    """Returns False (and logs why) when Langfuse is not configured."""
    from app.observability import langfuse_client

    lf = langfuse_client()
    if lf is None:
        log.warning("Langfuse keys not set; skipping sync")
        return False

    dataset = f"smartreco-golden-{doc['catalog']}"
    lf.create_dataset(name=dataset, description="Hand-labelled retrieval queries, graded 0-3.")
    for row in rows:
        lf.create_dataset_item(dataset_name=dataset, id=f"{doc['catalog']}-{row['id']}",
                               input={"query": row["query"]},
                               expected_output={"relevant": row["relevant"]},
                               metadata={"tags": row["tags"]})

    with lf.start_as_current_observation(name="golden-eval", as_type="evaluator",
                                         input={"catalog": doc["catalog"], "rows": len(rows)},
                                         output=doc["systems"]) as span:
        for system, metrics in doc["systems"].items():
            for metric, value in metrics.items():
                if isinstance(value, (int, float)):
                    lf.create_score(name=f"{system}/{metric}", value=float(value),
                                    trace_id=span.trace_id, data_type="NUMERIC")
    lf.flush()
    return True
