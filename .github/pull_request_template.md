## Summary

<!-- The smallest view that shows the change: a short paragraph, plus pseudocode, a call tree or a `diff` if it helps. -->

## Evidence

<!-- A before and an after. For a fix: the failing test or footer line, then the passing one. Paste `python test_xq.py` and its last lines. -->

## Merge Danger

- **Door**: one-way or two-way? One-way means a revert needs more than a plain revert, for example a changed footer format or exit code that agents already parse.
- **Blast radius**: what breaks if this is wrong, and who sees it? For example, a status that flips from `not_found` to `failed` for agents that read the footer.
