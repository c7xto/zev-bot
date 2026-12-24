# Held-out router cases

`heldout.jsonl` holds router cases that were written **without looking at the router rules**, `bench/cases/` or
the learned patterns. They give an honest accuracy number. The `bench/cases/` figure is partly fitted, because the
rules were written from that set's misses.

```
python -m bench.run --heldout                 # offline; report bench/reports/<date>-heldout.*
python -m bench.run --heldout --live --live-max 60 --live-workers 1
```

Rules:
- Never tune on these cases. Do not add a router rule, a learned pattern or a synonym because a held-out case
  missed, and never run `bench.learn` on them. `bench.learn` only reads `bench/cases/`.
- When a held-out miss shows a real bug, write a **new** case for `bench/cases/` in your own words and fix against
  that one. The held-out case stays as it is.
- Once the set has been looked at often enough that it guides decisions, freeze it as `heldout-<date>.jsonl` and
  write a fresh set.
- The privacy rules are the same as for `bench/cases`: synthetic text, no names, no phone numbers, and no runs of
  6 or more digits.
