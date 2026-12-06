# Synthetic catalog

Every course in this folder is **synthetic**. `scripts/gen_synthetic_catalog.py`
generated them deterministically (seed 42) for retrieval evaluation. None of them
is a real product, and the instructors and URLs are placeholders (`example.com`).

- 162 courses across the 9 schema categories, at beginner, intermediate or advanced level.
- Each course is written in three registers: a technical title, objectives in the
  learner's own words, and a paraphrased overview. Because of this, a paraphrased
  query does not match the title word for word, and a re-ranker that reads the
  query and the course together can do better than one that doesn't.
- To regenerate: `make catalog`. A test checks that the committed files are what the
  generator produces.

The original 12 hackathon courses are in `data/data_1/`. Load them with `CATALOG=original`.
