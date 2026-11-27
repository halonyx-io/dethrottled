# 404 title rule: measured 27 Nov 2026

**Question.** The 1.10 rule ends a 404/410 read after the plain and TLS reads
unless the error page looks like a JavaScript app shell. Script-heavy 404 pages
that say "Page not found" in their title (MDN, kubernetes.io, react.dev) still
went to the renderer for the same 404 (Bert's 1.10.1 review: "plain 404s still
burn 9.2 s"). 1.11 adds: an error page whose `<title>` or first `<h1>` says it is
a not-found page is static. Does that lose any page, and what does it save?

**Protocol.** `evaluations/not-found-rule/measure.py ... title`, run inside the
live 1.10.1 API container (real renderer and headed browser, cache off,
`DETHROTTLED_WAYMARKS=0` so the run taught the live server nothing) with the
1.11 source. Each URL read with the 1.10 rule (`old`) and with the title rule
added (`new`), one after the other. The same 13 URLs as on 26 Nov, except
Walmart's listing 18608023851, which was a 404 on 26 Nov and live again on 27
Nov (Bert found it: a live site, not a fixture). Dead Walmart ids now redirect
to a bot check, so react.dev's Next.js 404 stands in. Raw results:
`results.json`.

**Result.**

| | 1.10 rule | with title rule |
|---|---|---|
| Same outcome | 13 of 13 | |
| URLs that ran the browser | 5 | 2 |
| react.dev | 1.6 s | 0.2 s |
| developer.mozilla.org | 4.7 s | 1.8 s |
| kubernetes.io | 2.7 s | 0.1 s |

The two that still ran the browser are right to: Stack Overflow, where the
plain and TLS reads met a Cloudflare check rather than a 404 (the headed
browser got the 404), and the GitHub Pages single-page-app example, whose 404
page is titled after the app ("Single Page Apps for GitHub Pages") and is the
case the shell test exists for.

**Not comparable.** Per-URL times for pages both rules end early (python.org,
Wikipedia, BBC) are slower in the second read only because the same host is
read twice in a row and requests to one host are spaced at least 1.5 s apart.

**Also found.** Stack Overflow's API answers `bad_parameter`, not "not found",
for an id over 2^31-1 (`questions/99999999999`), so that read went through the
whole ladder (8 to 15 s) to learn the page is a 404. 1.11 treats an id that
large as not found without asking. GitHub's repository API saying a repository
does not exist now ends the read the same way Stack Exchange's does (it already
did here: both runs above skip every tier).

**Limits.** As on 26 Nov: no 404 in the set turns into content in a browser.
The rule is switchable (`DETHROTTLED_404_TITLE_RULE=0`).

**Found by the 1.11 smoke test, after this measurement.** On the throwaway
1.11.0 stack, `httpbin.org/status/404` twice took 10 to 12 s: plain HTTP got the
static 404, but the TLS read timed out, so the rule (which wanted both to see
the 404) did not apply and the browser was asked. A TLS read that gets no answer
contradicts nothing, so 1.11 lets the plain read's static 404 stand then. The
same check found that a TLS 404 could "win" the race against a slow plain read,
which marked the plain read silent and also kept the rule from applying. Both
are covered by tests; the smoke test (`scripts/live_smoke.py`) re-reads
httpbin's 404 on every run.
