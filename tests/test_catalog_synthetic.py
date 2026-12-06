"""The synthetic catalog is the evaluation's ground truth, so it is checked
like source: schema-valid, the size the README claims, and reproducible."""
import json
import pathlib
import subprocess
import sys

import jsonschema

DIR = pathlib.Path("data/synthetic")


def _load():
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(DIR.glob("*.json"))]


def test_catalog_size_and_coverage():
    courses = _load()
    assert 140 <= len(courses) <= 170
    assert len({c["category"] for c in courses}) == 9


def test_every_course_validates_against_the_schema():
    schema = json.loads(pathlib.Path("data/course.schema.json").read_text(encoding="utf-8"))
    for c in _load():
        jsonschema.validate(c, schema)


def test_every_course_is_labelled_synthetic():
    assert all("SYNTHETIC" in c["_comment_synthetic"] for c in _load())


def test_generator_is_deterministic(tmp_path):
    before = {p.name: p.read_bytes() for p in DIR.glob("*.json")}
    subprocess.run([sys.executable, "scripts/gen_synthetic_catalog.py"], check=True,
                   capture_output=True)
    after = {p.name: p.read_bytes() for p in DIR.glob("*.json")}
    assert before == after
