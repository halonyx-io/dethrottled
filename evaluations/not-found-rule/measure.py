"""The 404 shell rule against the old ladder, URL by URL (see results/*/REPORT.md).

    python measure.py [src-dir] [results.json] [title]

With `title` (1.11), "old" is the 1.10 rule and "new" adds the not-found
title rule (NOT_FOUND_TITLE_RULE); without it, "old" is no rule at all.
"""
import json
import sys
import time

sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else "src")
from dethrottled import fetch as f

urls = [
 ("dead", "https://httpbin.org/status/404"), ("dead", "https://httpbin.org/status/410"),
 ("dead", "https://www.python.org/this-page-does-not-exist-zz"),
 ("dead", "https://docs.python.org/3/library/nonexistent-module-zz.html"),
 ("dead", "https://en.wikipedia.org/wiki/Zzzz_this_article_does_not_exist_123"),
 ("dead", "https://stackoverflow.com/questions/99999999999/zz"),
 ("dead", "https://github.com/halonyx-nonexistent-zz/repo-zz"),
 ("dead", "https://www.bbc.com/news/zzz-not-a-real-article-123"),
 # Walmart's listing 18608023851 was a 404 on 26 Nov and live again on 27 Nov
 # (Bert's 1.10.1 review): a live site, not a fixture. Dead Walmart ids now
 # redirect to a bot check (and npm's to Cloudflare's), so react.dev, a Next.js
 # app whose 404 is titled "Not Found", stands in.
 ("dead", "https://react.dev/zz-not-real"),
 ("dead", "https://developer.mozilla.org/en-US/docs/Web/zz-not-real"),
 ("dead", "https://www.theguardian.com/world/zzz-not-real"),
 ("dead", "https://kubernetes.io/docs/zz-not-real/"),
 ("app", "https://rafgraph.github.io/spa-github-pages/example"),
]
out = []
for kind, url in urls:
    row = {"kind": kind, "url": url}
    title = len(sys.argv) > 3 and sys.argv[3] == "title"
    for label, rule in (("old", False), ("new", True)):
        if title:
            f.NOT_FOUND_RULE, f.NOT_FOUND_TITLE_RULE = True, rule
        else:
            f.NOT_FOUND_RULE, f.NOT_FOUND_TITLE_RULE = rule, False
        t = time.monotonic()
        r = f.fetch_and_extract(url, max_chars=2000, cache=None)
        row[label] = {"ok": bool(r.get("ok")), "s": round(time.monotonic() - t, 1),
                      "chars": len(r.get("text") or ""), "tiers": [
                          (a["tier"], a.get("outcome"), str(a.get("reason"))[:40])
                          for a in r.get("acquisition_attempts", [])]}
    out.append(row)
    print(json.dumps(row), flush=True)
json.dump(out, open(sys.argv[2] if len(sys.argv) > 2 else "results.json", "w"), indent=1)
