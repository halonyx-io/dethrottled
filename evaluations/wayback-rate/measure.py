"""Internet Archive CDX lookups at the capped rate, one at a time.

    python measure.py [src-dir] [results.json]

1.10.0 got the test host refused after ~100 lookups four at a time. This checks the
rate the code now enforces (RATE_PER_MINUTE, default 20/min): sequential
lookups spaced 60/rate seconds apart, recording status, time and whether a
first capture came back. Any refusal stops the run.
"""
import json
import sys
import time
from urllib.parse import quote

sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else "src")
from dethrottled import netfilter as requests
from dethrottled import wayback

URLS = [
    "https://www.bbc.com/news/articles/c0kgpxv4zz9o",
    "https://www.theguardian.com/environment/2025/jan/10/global-temperatures-2024",
    "https://arstechnica.com/science/2024/11/",
    "https://www.nature.com/articles/d41586-024-03849-w",
    "https://www.reuters.com/technology/",
    "https://docs.python.org/3/whatsnew/3.13.html",
    "https://peps.python.org/pep-0703/",
    "https://go.dev/blog/go1.22",
    "https://blog.rust-lang.org/2024/11/28/Rust-1.83.0.html",
    "https://kubernetes.io/blog/2024/12/11/kubernetes-v1-32-release/",
    "https://www.postgresql.org/about/news/postgresql-17-released-2936/",
    "https://lwn.net/Articles/990000/",
    "https://en.wikipedia.org/wiki/Solar_power_in_Denmark",
    "https://en.wikipedia.org/wiki/Ipoh",
    "https://www.who.int/news-room/fact-sheets/detail/malaria",
    "https://www.nasa.gov/missions/artemis/",
    "https://www.iea.org/reports/renewables-2024",
    "https://ourworldindata.org/energy",
    "https://www.economist.com/leaders/2024/11/07/",
    "https://www.npr.org/sections/technology/",
    "https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/Sunset",
    "https://www.rfc-editor.org/rfc/rfc8594",
    "https://www.rfc-editor.org/rfc/rfc9745",
    "https://github.com/python/cpython/releases",
    "https://pypi.org/project/requests/",
    "https://www.debian.org/News/2025/",
    "https://ubuntu.com/blog/ubuntu-24-10-oracular-oriole",
    "https://www.thestar.com.my/news/nation",
    "https://www.malaymail.com/news/malaysia",
    "https://www.channelnewsasia.com/asia",
    "https://techcrunch.com/2024/12/01/",
    "https://www.theverge.com/2024/11/20/",
    "https://www.wired.com/story/",
    "https://stackoverflow.blog/2024/12/",
    "https://www.anandtech.com/show/21000",
    "https://www.phoronix.com/news/Linux-6.12-Released",
    "https://www.sciencedaily.com/news/",
    "https://halonyx.io/",
    "https://example.com/zz-never-captured-7f3k2",
    "https://news.ycombinator.com/item?id=42000000",
]

spacing = 60.0 / wayback.RATE_PER_MINUTE
rows = []
for url in URLS:
    started = time.monotonic()
    row = {"url": url}
    try:
        response = requests.get(wayback.CDX.format(url=quote(url, safe="")),
                                timeout=wayback.TIMEOUT_SECONDS,
                                headers={"User-Agent": "dethrottled (date lookup)"})
        row["status"] = response.status_code
        data = response.json() if response.status_code == 200 else []
        row["first_capture"] = data[1][0][:8] if isinstance(data, list) and len(data) > 1 else ""
    except Exception as exc:  # a refusal is the result, not a crash
        row["error"] = type(exc).__name__ + ": " + str(exc)[:120]
    row["s"] = round(time.monotonic() - started, 2)
    rows.append(row)
    print(json.dumps(row), flush=True)
    if (row.get("error") and "Connection" in row["error"]) or row.get("status") in {429, 503}:
        break
    time.sleep(max(0.0, spacing - (time.monotonic() - started)))
json.dump({"rate_per_minute": wayback.RATE_PER_MINUTE, "rows": rows},
          open(sys.argv[2] if len(sys.argv) > 2 else "results.json", "w"), indent=1)
