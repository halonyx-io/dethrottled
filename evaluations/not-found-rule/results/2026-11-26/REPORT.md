# 404 shell rule: measured 26 Nov 2026

**Question.** In 1.10, a 404/410 from both the plain and the TLS read ends the
read there unless the error page looks like a JavaScript app shell (scripts and
under 200 characters of text). Does that lose any page the old ladder (every 404
on to the renderer) read, and how much time does it save?

**Protocol.** `evaluations/not-found-rule/measure.py`, run inside the live API
container (real renderer and headed browser, cache off) with the 1.10 source,
each URL read with the rule off (`old`) and on (`new`), one after the other.
13 URLs: 12 known-dead pages on common sites and one app-route 404 (the GitHub
Pages single-page-app redirect trick, `rafgraph.github.io/spa-github-pages/example`).
Raw results: `results.json`.

**Result.**

| | Old ladder | 404 shell rule |
|---|---|---|
| Same outcome | 13 of 13 | |
| Median per URL, all 13 | 2.4 s | 1.2 s |
| Renderer skipped | 0 | 7 (static "not found" pages) |
| Median on those 7 | 2.0 s | 0.3 s |

The six where the renderer still ran (Stack Overflow, GitHub, Walmart, MDN,
kubernetes.io, the app-route page) have 404 pages the rule reads as possible
app shells, so they keep the old path; none was read by it either.

**Limits.** The set holds no 404 that a browser actually turns into content:
the app-route example came back 404 from the renderer too. So the measurement
shows no loss and a clear saving, not that the rule is safe for every
single-page app. The rule is switchable (`DETHROTTLED_404_SHELL_RULE=0`).

**Found on the way.** Stack Overflow's dead question first came back as an `ok`
read: the headed browser got HTTP 404 but its "Page not found" page was taken as
content. Fixed in 1.10 (a headed 404/410 is a failed read); the numbers above are
from the fixed code.
