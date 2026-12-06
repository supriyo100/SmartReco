"""Title cards: HTML pages the recording browser renders between scenes.

Same palette as the docs SVGs, so the video and the README look like one thing.
"""
from __future__ import annotations

from html import escape

_CSS = """
body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
  background:#0b1020;color:#e5e7eb;font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif}
.card{max-width:1000px;padding:0 64px}
.kicker{font-size:18px;letter-spacing:.12em;text-transform:uppercase;color:var(--c)}
h1{font-size:52px;margin:14px 0 18px;line-height:1.1}
p{font-size:24px;color:#9ca3af;line-height:1.45;margin:0}
.bar{height:6px;width:120px;background:var(--c);border-radius:3px;margin-bottom:28px}
table{border-collapse:collapse;font-size:18px;margin-top:18px}
td,th{padding:7px 14px;border-bottom:1px solid #1f2937;text-align:right}
td:first-child,th:first-child{text-align:left}
th{color:#9ca3af;font-weight:600}
tr.best td{color:#c4b5fd;font-weight:700}
"""

COLORS = {"app": "#60a5fa", "ai": "#a78bfa", "data": "#34d399", "obs": "#fbbf24"}


def card(kicker: str, title: str, body: str = "", tone: str = "app") -> str:
    return (f"<!doctype html><html><head><meta charset='utf-8'><style>{_CSS}</style></head>"
            f"<body style='--c:{COLORS[tone]}'><div class='card'><div class='bar'></div>"
            f"<div class='kicker'>{escape(kicker)}</div><h1>{escape(title)}</h1>"
            f"<p>{escape(body)}</p></div></body></html>")


def eval_card(doc: dict) -> str:
    """The golden-set table from evals/results/latest.json."""
    cols = ["recall@5", "ndcg@5", "mrr", "ood_precision", "p50_ms"]
    head = "".join(f"<th>{c}</th>" for c in ["system", *cols])
    rows = []
    for name, m in doc["systems"].items():
        cells = "".join(
            f"<td>{'n/a' if m.get(c) is None else (f'{m[c]:.0f}' if c == 'p50_ms' else f'{m[c]:.3f}')}</td>"
            for c in cols)
        cls = " class='best'" if name == "hybrid+cross_encoder" else ""
        rows.append(f"<tr{cls}><td>{escape(name)}</td>{cells}</tr>")
    table = f"<table><tr>{head}</tr>{''.join(rows)}</table>"
    return (f"<!doctype html><html><head><meta charset='utf-8'><style>{_CSS}</style></head>"
            f"<body style='--c:{COLORS['obs']}'><div class='card'><div class='bar'></div>"
            f"<div class='kicker'>Evaluation · make eval</div>"
            f"<h1 style='font-size:38px'>44 labelled queries, five retrievers</h1>"
            f"<p>The cross-encoder beats fusion; vector-only is strongest here, and the README says so.</p>"
            f"{table}</div></body></html>")
