"""Evaluating what the PM Assistant writes, not only what it retrieves.

- `dataset`: the generation questions, bound to the frozen retrieval dataset.
- `runner`:  asks every question and records what came back.
- `checks`:  objective scores computed from a run file.
- `review`:  human review sheets and their labels.
- `report`:  combines the three, with counts beside every rate.

See docs/generation-evaluation.md.
"""
