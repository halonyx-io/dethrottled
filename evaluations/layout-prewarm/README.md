# Layout worker pre-warming

Does starting the next docling child as soon as a conversion ends, loaded and
waiting, make layout conversions faster without giving up one child per
document, and what does the waiting child cost?

`measure.py` runs two throwaway layout workers side by side, the previous image
and a candidate, with the stack's limits and on copies of a model volume, and
alternates jobs between them. It then shows a spare expiring. It never touches a
running stack.

```sh
python evaluations/layout-prewarm/measure.py OLD_IMAGE NEW_IMAGE MODELS_VOLUME results.json [ROUNDS]
```

| Run | Report |
|---|---|
| 18 Dec 2026, 1.11.1 against the pre-warmed worker | [results/2026-12-18/REPORT.md](results/2026-12-18/REPORT.md) |
