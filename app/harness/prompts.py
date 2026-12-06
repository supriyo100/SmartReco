"""Versioned prompt registry.

Each prompt is a file in app/harness/templates/ with front matter:

    ---
    name: recommend_explain
    version: v1
    description: ...
    ---
    template text with $placeholders

Prompts live in files, not string literals, so a prompt change is a reviewable
diff with a version bump, and every LLM call can record exactly which prompt
version produced it (app/harness/llm.py puts name+version on the trace span
and the Langfuse generation). `string.Template` rather than str.format: prompt
text is full of JSON braces, and `$name` cannot collide with them. Rendering
with a missing variable raises instead of shipping a literal `$name` to a model.
"""
from __future__ import annotations

import functools
import pathlib
from dataclasses import dataclass
from string import Template

TEMPLATE_DIR = pathlib.Path(__file__).with_name("templates")


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    template: str
    description: str = ""

    def render(self, **kw: object) -> str:
        return Template(self.template).substitute(**kw)

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"


def _parse(path: pathlib.Path) -> Prompt:
    raw = path.read_text(encoding="utf-8")
    if not raw.startswith("---\n"):
        raise ValueError(f"{path.name}: missing front matter")
    header, body = raw[4:].split("\n---\n", 1)
    meta = dict(line.split(":", 1) for line in header.splitlines() if ":" in line)
    meta = {k.strip(): v.strip() for k, v in meta.items()}
    return Prompt(name=meta["name"], version=meta["version"], template=body.strip(),
                  description=meta.get("description", ""))


@functools.cache
def registry() -> dict[str, Prompt]:
    prompts = {}
    for path in sorted(TEMPLATE_DIR.glob("*.md")):
        p = _parse(path)
        if p.name in prompts:
            raise ValueError(f"duplicate prompt name {p.name!r}")
        prompts[p.name] = p
    return prompts


def get_prompt(name: str) -> Prompt:
    try:
        return registry()[name]
    except KeyError:
        raise KeyError(f"no prompt named {name!r}; have {sorted(registry())}") from None
