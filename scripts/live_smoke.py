"""Pre-deploy smoke test against a running stack, on real sites.

Run it against a throwaway stack BEFORE deploying, then against the live
stack after. Unit tests run on fixtures; these cases failed only on the wire
in 1.10.0 (a 404 behind a Cloudflare check read as ok, then labelled blocked;
a focus miss swapped the plain read for a browser copy and broke
if_changed_from), so each one is pinned here, with what the 1.10.1 reviews
found on the wire (a dead domain called "the page answered", scripted 404s
titled "not found" sent to the browser).

    python scripts/live_smoke.py --api http://127.0.0.1:8787 --version 1.11.1 \
        [--mcp http://127.0.0.1:18184] [--rest http://127.0.0.1:18186]

Exits 1 when any check fails. Reads public pages only; sends no credentials.
"""
import argparse
import hashlib
import json
import secrets
import sys
import time
import urllib.error
import urllib.request

RESULTS = []


def call(base, method, path, body=None, timeout=180):
    request = urllib.request.Request(
        base + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            status, headers, raw = reply.status, reply.headers, reply.read()
    except urllib.error.HTTPError as error:
        status, headers, raw = error.code, error.headers, error.read()
    return status, {k.lower(): v for k, v in headers.items()}, raw, time.monotonic() - started


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)[:160]))
    print("%-4s %-34s %s" % ("ok" if ok else "FAIL", name, str(detail)[:160]), flush=True)


def fetch(api, **body):
    status, _, raw, seconds = call(api, "POST", "/fetch", body)
    return (json.loads(raw)[0] if status == 200 else {"http": status}), seconds


def run(api, version, mcp=None, rest=None):
    status, headers, raw, _ = call(api, "GET", "/health")
    check("health version", status == 200 and json.loads(raw).get("version") == version
          and headers.get("x-dethrottled-version") == version, raw[:80])
    for name, base in (("mcp", mcp), ("rest", rest)):
        if base:
            status, headers, _, _ = call(base, "GET", "/health")
            check(name + " version headers",
                  headers.get("x-dethrottled-version") == version
                  and headers.get("x-dethrottled-adapter-version") == version,
                  {k: v for k, v in headers.items() if k.startswith("x-dethrottled")})

    status, headers, raw, _ = call(api, "GET", "/skill")
    check("skill hash", status == 200 and hashlib.sha256(raw).hexdigest()
          == headers.get("x-dethrottled-skill-sha256"), status)
    for path in ("/extract", "/search-and-extract"):
        status, headers, raw, _ = call(api, "POST", path, {"url": "https://example.com/"})
        check("removed " + path, status == 410 and headers.get("deprecation")
              and headers.get("sunset") and "successor-version" in headers.get("link", ""),
              raw[:80])

    status, _, raw, _ = call(api, "GET", "/v2/changelog?since=1.10.1")
    body = json.loads(raw) if status == 200 else {}
    check("changelog since", status == 200
          and [r["version"] for r in body.get("releases", [])][:1] == [version],
          [r["version"] for r in body.get("releases", [])])
    status, _, raw, _ = call(api, "GET", "/v2/capabilities")
    contracts = json.loads(raw).get("request_contracts", {}) if status == 200 else {}
    check("route contract digest", len(contracts.get("sha256") or "") == 64,
          len(contracts.get("routes") or []))

    # What a site sees (1.11.1): no organisation or project URL on the wire.
    row, _ = fetch(api, urls=["https://httpbin.org/headers?smoke=%s" % secrets.token_hex(3)],
                   render="never", cache_mode="refresh")
    echoed = row.get("content") or ""
    check("user agent names no organisation", "User-Agent" in echoed
          and "halonyx" not in echoed.lower() and "github.com" not in echoed,
          echoed[echoed.find("User-Agent"):][:80])

    token = secrets.token_hex(4)
    row, seconds = fetch(api, urls=["https://dethrottled-smoke-%s.com/" % token])
    renders = [a.get("reason") for a in row.get("acquisition_attempts", [])
               if a.get("tier") == "render"]
    check("dead domain unreachable", row.get("failure_kind") == "unreachable"
          and not any("allowed_host" in str(r) for r in renders),
          "%.1fs %s %s" % (seconds, row.get("failure_kind"), renders))
    row, _ = fetch(api, urls=["http://169.254.169.254/latest/meta-data/"])
    check("metadata address refused", row.get("failure_kind") == "policy_blocked"
          and row.get("failure_reason") == "metadata_target_refused"
          and not row.get("acquisition_attempts"), row.get("failure_reason"))
    row, _ = fetch(api, urls=["http://127.0.0.1:9/"], public_only=True)
    check("public-only refusal wording", row.get("failure_kind") == "policy_blocked"
          and "not a public" in (row.get("warnings") or [""])[0],
          (row.get("warnings") or [""])[0][:80])

    row, seconds = fetch(api, urls=["https://httpbin.org/status/404"], cache_mode="refresh")
    skipped = [a for a in row.get("acquisition_attempts", [])
               if a.get("reason") == "not_found_static_page"]
    check("static 404 skips browser", row.get("failure_kind") == "not_found" and skipped,
          "%.1fs %s %s" % (seconds, row.get("failure_kind"), [
              (a.get("tier"), a.get("reason")) for a in row.get("acquisition_attempts", [])]))

    row, seconds = fetch(api, urls=["https://developer.mozilla.org/en-US/docs/Web/"
                                    "dethrottled-smoke-%s" % token], cache_mode="refresh")
    skipped = [a for a in row.get("acquisition_attempts", [])
               if a.get("reason") == "not_found_static_page"]
    check("titled 404 skips browser", row.get("failure_kind") == "not_found" and skipped,
          "%.1fs %s" % (seconds, row.get("failure_kind")))
    row, seconds = fetch(api, urls=["https://github.com/dethrottled-smoke-%s/none" % token])
    check("github API not found", row.get("failure_kind") == "not_found" and any(
        a.get("reason") == "not_found_by_site_api" for a in row.get("acquisition_attempts", [])),
        "%.1fs %s" % (seconds, row.get("failure_kind")))

    # A fresh path each run, so no cache or waymark from a previous run.
    # Question ids stop well below 9e8 (low ids are real questions).
    gone = "https://stackoverflow.com/questions/%d/dethrottled-smoke-%s" % (
        900000000 + secrets.randbelow(99000000), secrets.token_hex(4))
    row, seconds = fetch(api, urls=[gone], recovery="manual", cache_mode="refresh")
    check("challenged 404 is not_found", row.get("quality") == "failed"
          and row.get("failure_kind") == "not_found",
          "%.1fs %s %s" % (seconds, row.get("quality"), row.get("failure_kind")))

    page = "https://docs.python.org/3/whatsnew/3.12.html"
    # A fresh read, not a cached one: a page rebuilt since it was cached is
    # rightly "changed" (docs.python.org rebuilt this page minutes before the
    # 1.11.0 live run, whose cached baseline then failed the unchanged checks).
    plain, _ = fetch(api, urls=[page], cache_mode="refresh")
    missed, _ = fetch(api, urls=[page], focus="zebra-smoke-term", max_chars=3000)
    check("focus miss keeps plain read", plain.get("quality") == "ok"
          and missed.get("tier") == plain.get("tier")
          and missed.get("document_sha256") == plain.get("document_sha256"),
          "%s vs %s" % (plain.get("tier"), missed.get("tier")))
    for label, digest in (("plain", plain.get("document_sha256")),
                          ("after focus", missed.get("document_sha256"))):
        row, _ = fetch(api, urls=[page], if_changed_from=digest)
        check("unchanged (%s hash)" % label, row.get("unchanged") is True,
              (row.get("warnings") or [""])[-1])

    row, _ = fetch(api, urls=["https://docs.python.org/3/whatsnew/3.13.html"],
                   focus="free-threaded GIL", max_chars=6000)
    offsets = [e.get("offset") for e in row.get("evidence") or []]
    check("focus in document order", row.get("quality") == "ok" and len(offsets) > 1
          and offsets == sorted(offsets) and "[…]" in row.get("content", ""), offsets)

    status, _, raw, seconds = call(api, "POST", "/v2/search", {"query": "python 3.13 release"})
    body = json.loads(raw) if status == 200 else {}
    rows = body.get("results") or []
    check("search envelope", status == 200 and rows
          and "degraded_by" in body and "date_engines" in body
          and all("date_agreement" in r for r in rows),
          "%.1fs %d rows" % (seconds, len(rows)))
    labelled = [r for r in rows if r.get("date_source") not in (None, "none")
                and not (r.get("published_at") or r.get("date_hint"))]
    check("no date label without a date", not labelled, [r.get("url") for r in labelled][:2])

    status, _, raw, seconds = call(api, "POST", "/research",
                                   {"question": "what changed in python 3.13", "max_ms": 6000})
    body = json.loads(raw) if status == 200 else {}
    check("research max_ms", status == 200 and seconds < 10
          and body.get("summary", {}).get("max_ms") == 6000,
          "%.1fs stopped=%s" % (seconds, body.get("summary", {}).get("stopped")))
    status, _, raw, seconds = call(api, "POST", "/research",
                                   {"question": "how do tide tables get calculated"})
    summary = (json.loads(raw) if status == 200 else {}).get("summary", {})
    check("research default budget", status == 200 and seconds < 26
          and summary.get("max_ms") == 20000 and summary.get("max_ms_source") == "default",
          "%.1fs stopped=%s" % (seconds, summary.get("stopped")))

    status, _, raw, _ = call(api, "GET", "/v2/status")
    components = json.loads(raw).get("components", {}) if status == 200 else {}
    check("status components", "direct_doors" in components and "tor_search" in components,
          (components.get("tor_search") or {}).get("status"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8787")
    parser.add_argument("--version", required=True)
    parser.add_argument("--mcp")
    parser.add_argument("--rest")
    args = parser.parse_args()
    run(args.api.rstrip("/"), args.version, args.mcp, args.rest)
    failed = [name for name, ok, _ in RESULTS if not ok]
    print("%d/%d passed%s" % (len(RESULTS) - len(failed), len(RESULTS),
                              "; failed: " + ", ".join(failed) if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
