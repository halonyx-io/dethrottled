"""Private keyless search races and scoped browser operations for Dethrottled.

Owns headed Chromium, bounded admission, isolated sessions, checkpoints and
observable reading/interaction primitives used by explicit drive and the read planner.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import math
import os
import re
import secrets
import time
from collections import Counter, deque
from contextlib import asynccontextmanager, suppress
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse

from fastapi import FastAPI, HTTPException
from patchright.async_api import async_playwright
from pydantic import BaseModel, ConfigDict, Field
from recovery import assess_access, navigation_recipe

try:
    import dethrottled_adblock as adblock
    import dethrottled_adblock_browser as browser_filter
except ImportError:  # Source-checkout tests/development.
    from dethrottled import adblock
    from dethrottled import adblock_browser as browser_filter
import patchright.async_api as browser_api

browser_filter.install(browser_api)

CHROME_PATH = Path("/opt/google/chrome/chrome")
# Debian's open-source Chromium: the browser of every image that may be published
# (ARM64, or DNB_BROWSER=chromium). Patchright's own "chromium" download is
# Google's Chrome for Testing, which carries the proprietary Widevine module and
# may not be redistributed, so no image installs it (1.14.0).
CHROMIUM_PATH = Path("/usr/bin/chromium")
# WebRTC may not send UDP outside a proxy. On the native lane there is no
# proxy, so this closes the one browser path that could reach an address
# without DNS or a request the guard sees (a STUN/TURN server at a private
# address). Applied on both lanes.
NETWORK_ARGS = ["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
# The machine's language for the UI and Accept-Language (en_GB.UTF-8 -> en-GB).
_LANG = os.environ.get("DETHROTTLED_BROWSER_LANG", "").split(".")[0].replace("_", "-")
if _LANG:
    NETWORK_ARGS.append("--lang=" + _LANG)

# Chrome features turned off (comma separated). JXLImageFormat: Chrome 157
# advertises JPEG XL in Accept, and DataDome on forbes.com refused that
# combination with an en-US Accept-Language (403); with it off the page reads,
# and no other measured site changed (web-bench browser-settings-ab, round 11).
DISABLE_FEATURES = [f.strip() for f in os.environ.get(
    "DETHROTTLED_BROWSER_DISABLE_FEATURES", "JXLImageFormat").split(",") if f.strip()]
def _playwright_disabled_features():
    """Patchright's own --disable-features list, read from its pinned driver.

    Chrome keeps only one --disable-features switch, so ours must be merged into
    Patchright's rather than added beside it. None if it cannot be read: the
    extra features are then left on rather than risk dropping Patchright's.
    """
    try:
        import patchright
        bundle = (Path(patchright.__file__).parent / "driver" / "package" / "lib"
                  / "coreBundle.js").read_text(encoding="utf-8")
        start = bundle.index("disabledFeatures = [")
        block = bundle[start:bundle.index("].filter(Boolean)", start)]
        return re.findall(r'^\s*"([A-Za-z0-9]+)",?\s*$', block, re.M)
    except (ImportError, OSError, ValueError):
        return None


def feature_options():
    """Launch options merging DISABLE_FEATURES into Patchright's own list."""
    defaults = _playwright_disabled_features()
    if not DISABLE_FEATURES or not defaults:
        return {}
    original = "--disable-features=" + ",".join(defaults)
    merged = "--disable-features=" + ",".join(dict.fromkeys([*defaults, *DISABLE_FEATURES]))
    return {"ignore_default_args": [original], "args": [merged]}


# Browser identities (1.9.0). With an endpoint set, Chrome is launched by an
# unprivileged Playwright server running as that identity's UID (started by the
# worker's start script), over pipes; the worker controls it from here. The
# kernel firewall (egress_firewall) confines each UID: "public" to public
# addresses and the DNS filter, "scoped" to the CONNECT gate. Unset: launched
# locally, as before.
BROWSER_SERVERS = {"public": "DETHROTTLED_BROWSER_SERVER_PUBLIC",
                   "scoped": "DETHROTTLED_BROWSER_SERVER_SCOPED"}


async def start_browser(playwright, options, identity="public"):
    endpoint = os.environ.get(BROWSER_SERVERS[identity], "")
    if not endpoint:
        return await playwright.chromium.launch(**options)
    remote = {key: value for key, value in options.items()
              if key not in {"downloads_path", "ignore_default_args", "executable_path"}}
    if options.get("executable_path"):
        remote["executablePath"] = options["executable_path"]
    if options.get("ignore_default_args"):
        remote["ignoreDefaultArgs"] = options["ignore_default_args"]
    browser = await playwright.chromium.connect(
        endpoint, timeout=60000,
        headers={"x-playwright-launch-options": json.dumps(remote)})
    browser._dethrottled_identity = identity
    return browser


def browser_channel():
    """Google Chrome when the image has it, else None (Chromium).

    DETHROTTLED_BROWSER_CHANNEL: auto (default), chrome or chromium. Chrome
    read Google search 8 times in 8 where Chromium got 1 in 15, with the same
    accuracy and latency elsewhere (web-bench browser-settings-ab, rounds 3-4).
    Only the locally built AMD64 image has Chrome; the published ARM64 image has
    Debian's Chromium.
    """
    wanted = os.environ.get("DETHROTTLED_BROWSER_CHANNEL", "auto").strip().lower()
    if wanted not in {"auto", "chrome", "chromium"}:
        raise ValueError("DETHROTTLED_BROWSER_CHANNEL must be auto, chrome or chromium")
    if wanted == "chromium" or not CHROME_PATH.exists():
        return None
    return "chrome"

def browser_target():
    """Launch options that name the browser: Chrome's channel or Chromium's path."""
    channel = browser_channel()
    if channel:
        return {"channel": channel}
    return {"executable_path": str(CHROMIUM_PATH)} if CHROMIUM_PATH.exists() else {}


ENGINES = {
    "ddg-lite": ("https://lite.duckduckgo.com/lite/?q=", "a.result-link", ".result-snippet"),
    "ddg-html": ("https://html.duckduckgo.com/html/?q=", "a.result__a", ".result__snippet"),
    "bing": ("https://www.bing.com/search?q=", "li.b_algo h2 a", "li.b_algo .b_caption p"),
    # The last resort, when every plain-HTTP door to Bing's index has refused:
    # Google answers only a real browser (plain HTTP gets its JavaScript-only
    # page), and the headed Chrome here reads it. Rows come from _google_rows.
    "google": ("https://www.google.com/search?hl=en&q=", "#search a h3", "#search a h3"),
}
ORDER = ("ddg-lite", "ddg-html")
WIDE_ENGINES = {"ddg-lite", "ddg-html", "google"}
_GOOGLE_REFRESH = re.compile(r'content="(\d+);url=(/goto\?url=[^"]+)"')
_GOOGLE_ROWS = """() => [...document.querySelectorAll('#search a h3')].map(h => {
  const a = h.closest('a'); let box = a;
  for (let i = 0; i < 8 && box.parentElement; i++) {
    box = box.parentElement;
    if (box.matches('.MjjYud, .g, [data-hveid]')) break;
  }
  const s = box.querySelector('[data-sncf], .VwiC3b, [style*="line-clamp"]');
  const c = box.querySelector('cite');
  return {url: a.href, title: h.innerText, snippet: s ? s.innerText : '',
          cite: c ? c.innerText : ''};
})"""
SEMAPHORE = asyncio.Semaphore(3)
STATE_LOCK = asyncio.Lock()
DDG_LOCK = asyncio.Lock()
MAX_WAITING = 6
QUEUE_TIMEOUT = 8.0
ENGINE_TIMEOUT = 6.0
STAGGER = 0.5
DDG_INTERVAL = 0.5
NEXT_DDG_START = 0.0
ACTIVE = 0
WAITING = 0
STATS = Counter()
LATENCIES = deque(maxlen=200)
RECENT_FAILURES = deque(maxlen=20)
FAILURE_MARKERS = (
    "unusual traffic", "verifying you're not a bot", "verify you are human",
    "captcha", "just a moment", "access denied", "automated queries",
)


def _destination(href: str) -> str | None:
    if href.startswith("//"):
        href = "https:" + href
    parts = urlparse(href)
    if parts.hostname in {"duckduckgo.com", "www.duckduckgo.com"} and parts.path == "/l/":
        href = unquote(parse_qs(parts.query).get("uddg", [""])[0])
        parts = urlparse(href)
    if (parts.hostname or "").endswith("google.com") and parts.path == "/url":
        href = (parse_qs(parts.query).get("q") or [""])[0]
        parts = urlparse(href)
    if parts.hostname == "www.bing.com" and parts.path.startswith("/ck/"):
        token = parse_qs(parts.query).get("u", [""])[0]
        if token.startswith("a1"):
            try:
                href = base64.urlsafe_b64decode(token[2:] + "====").decode()
                parts = urlparse(href)
            except (ValueError, UnicodeDecodeError):
                return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        return None
    if host == "localhost" or host.endswith(".local"):
        return None
    try:
        if not ipaddress.ip_address(host).is_global:
            return None
    except ValueError:
        pass
    if any(host == name or host.endswith("." + name) for name in
           ("duckduckgo.com", "bing.com", "google.com")):
        return None
    return href


def _site(query: str) -> str:
    match = re.search(r"(?:^|\s)site:([\w.-]+)", query, re.I)
    return match.group(1).lower().lstrip(".") if match else ""


def _valid_for_query(url: str, query: str) -> bool:
    operators = re.findall(r"(?<![\w-])(-?)site:([\w.-]+)", query, re.I)
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    positive = [name.lower().rstrip(".") for minus, name in operators if not minus]
    negative = [name.lower().rstrip(".") for minus, name in operators if minus]
    def matches(name):
        return host == name or host.endswith("." + name)
    return bool(host) and (not positive or any(map(matches, positive))) and not any(
        map(matches, negative))


async def _pace_ddg():
    global NEXT_DDG_START
    async with DDG_LOCK:
        now = time.monotonic()
        if NEXT_DDG_START > now:
            await asyncio.sleep(NEXT_DDG_START - now)
        NEXT_DDG_START = time.monotonic() + DDG_INTERVAL


async def _extract(page, engine: str, query: str, limit: int = 10,
                   diagnostics=None) -> list[dict]:
    limit = min(limit, 10 if engine in WIDE_ENGINES else 3)
    if engine == "google":
        return await _google_rows(page, query, limit, diagnostics)
    _, selector, snippet_selector = ENGINES[engine]
    links = page.locator(selector)
    snippets = page.locator(snippet_selector)
    snippet_count = await snippets.count()
    rows, seen = [], set()
    for index in range(min(await links.count(), 100)):
        link = links.nth(index)
        title = (await link.inner_text(timeout=500)).strip()
        url = _destination(urljoin(page.url, (await link.get_attribute("href")) or ""))
        if not url or len(title) < 10 or url in seen:
            continue
        seen.add(url)
        try:
            snippet = ((await snippets.nth(index).inner_text(timeout=400)).strip()
                       if index < snippet_count else "")
        except Exception:
            snippet = ""
        if diagnostics is not None and len(snippet) >= 25:
            diagnostics["unfiltered_usable"] = diagnostics.get("unfiltered_usable", 0) + 1
        if not _valid_for_query(url, query):
            continue
        rows.append({"title": title[:300], "url": url, "snippet": snippet[:600], "engine": engine})
        if len(rows) >= limit:
            break
    return rows


async def _google_resolve(page, href: str) -> dict:
    """One opaque /goto link: read its 302 Location, never follow it.

    Since 30 Oct 2026 Google throttles destination lookups per results page:
    the first few answer 302 at once, later ones get an interstitial asking to
    wait 3, 4, 7, 12, 21 s and more (measured 18 Nov 2026; providers report up
    to 120 s). That is an explicit request to slow down, so it is not waited out.
    """
    started = time.monotonic()
    record = {"class": "error", "target": ""}
    try:
        response = await page.context.request.get(
            urljoin("https://www.google.com/", href), max_redirects=0,
            timeout=4000, fail_on_status_code=False)
        record["status"] = response.status
        if response.headers.get("location"):
            record.update({"class": "redirect", "target": response.headers["location"]})
        else:
            body = (await response.text())[:3000] if response.status == 200 else ""
            match = _GOOGLE_REFRESH.search(body)
            if match:
                record.update({"class": "throttled", "wait_s": int(match.group(1))})
            elif "/sorry/" in body or "unusual traffic" in body.lower():
                record["class"] = "challenge"
            else:
                record["class"] = "other"
    except Exception as exc:
        record["error"] = type(exc).__name__
    record["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return record


def _cite_host(cite: str) -> str:
    first = (cite or "").split("\u203a")[0].strip().split()
    host = (urlparse(first[0] if "://" in first[0] else "https://" + first[0]).hostname
            if first else "") or ""
    return host.lower().removeprefix("www.") if "." in host else ""


async def _google_rows(page, query: str, limit: int, diagnostics=None) -> list[dict]:
    """Google organic results. Extraction and destination resolution are
    separate stages, each counted in diagnostics["google"].

    Links are resolved one at a time and resolution stops at Google's first
    throttle page. Results whose destination is unknown are not dropped and
    not guessed: they go to diagnostics["unresolved"] with their title,
    snippet and breadcrumb domain, for the API to match or report.
    """
    trace = {"serp": {"url_class": "challenge" if "/sorry/" in page.url else "results"}}
    items = await page.evaluate(_GOOGLE_ROWS)
    trace["organic"] = {"identified": len(items)}
    items = items[:limit + 4]
    trace["extraction"] = {
        "considered": len(items),
        "titles": sum(len((i.get("title") or "").strip()) >= 10 for i in items),
        "snippets": sum(len((i.get("snippet") or "").strip()) >= 25 for i in items)}
    hrefs = [i.get("url") or "" for i in items]
    opaque = [urlparse(h).path == "/goto" for h in hrefs]
    trace["opaque"] = {"goto": sum(opaque),
                       "direct": sum(bool(h) and not o for h, o in zip(hrefs, opaque)),
                       "missing": sum(not h for h in hrefs)}
    started, records, stopped = time.monotonic(), [], None
    for href, is_opaque in zip(hrefs, opaque):
        if not is_opaque:
            records.append({"class": "direct", "target": href})
        elif stopped:
            records.append({"class": "not_attempted", "target": ""})
        else:
            record = await _google_resolve(page, href)
            records.append(record)
            if record["class"] in {"throttled", "challenge"}:
                stopped = record["class"]
    classes = {}
    for record in records:
        classes[record["class"]] = classes.get(record["class"], 0) + 1
    trace["resolution"] = {
        "classes": classes, "stopped_at": stopped,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "links": [{"rank": n + 1, **{k: v for k, v in r.items() if k != "target"}}
                  for n, r in enumerate(records)]}
    rows, unresolved, invalid, irrelevant, duplicate = [], [], 0, 0, 0
    for rank, (item, record) in enumerate(zip(items, records), 1):
        title = " ".join((item.get("title") or "").split())
        snippet = " ".join((item.get("snippet") or "").split())
        if len(title) < 10:
            invalid += 1
            continue
        if not record.get("target"):
            unresolved.append({"rank": rank, "title": title[:300], "snippet": snippet[:600],
                               "domain": _cite_host(item.get("cite") or ""),
                               "engine": "google", "reason": "google_goto_" + (
                                   stopped if record["class"] == "not_attempted"
                                   else record["class"])})
            continue
        url = _destination(record["target"])
        if not url:
            invalid += 1
            continue
        if any(r["url"] == url for r in rows):
            duplicate += 1
            continue
        if diagnostics is not None and len(snippet) >= 25:
            diagnostics["unfiltered_usable"] = diagnostics.get("unfiltered_usable", 0) + 1
        if not _valid_for_query(url, query):
            irrelevant += 1
            continue
        rows.append({"title": title[:300], "url": url, "snippet": snippet[:600],
                     "engine": "google", "rank": rank,
                     "destination": "redirect" if record["class"] == "redirect" else "direct"})
    trace.update(validation={"rejected": invalid}, relevance={"rejected": irrelevant},
                 dedupe={"dropped": duplicate}, delivered=len(rows[:limit]),
                 unresolved=len(unresolved))
    if diagnostics is not None:
        diagnostics["google"] = trace
        diagnostics["unresolved"] = unresolved
    return rows[:limit]


def _usable(rows: list[dict]) -> bool:
    # Narrow queries legitimately return fewer than three choices. Only rows
    # with substantive snippets count; empty/challenge pages remain failures.
    return any(len(r.get("snippet", "").strip()) >= 25 for r in rows)


def _retry_after(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            return 0
    return max(0, min(86400, seconds)) if math.isfinite(seconds) else 0


async def _engine(context, engine: str, query: str, delay: float, limit: int = 10) -> dict:
    limit = min(10 if engine in WIDE_ENGINES else 3, max(3, limit))
    if delay:
        await asyncio.sleep(delay)
    if engine.startswith("ddg"):
        await _pace_ddg()
    page = await context.new_page()
    started = time.monotonic()
    prefix, selector, _ = ENGINES[engine]
    attempt = {"engine": engine, "status": None, "reason": None, "results": [], "pages": 0}
    seen = set()

    def navigation_response(response):
        # Chromium may reject navigation after receiving an HTTP refusal.
        # Preserve that response instead of reducing it to a transport error.
        if response.request.is_navigation_request() and response.frame == page.main_frame:
            attempt["status"] = response.status
            if response.status in {202, 429, 503}:
                attempt["retry_after_seconds"] = _retry_after(response.headers.get("retry-after"))

    page.on("response", navigation_response)
    try:
        response = await page.goto(prefix + quote_plus(query), wait_until="domcontentloaded",
                                   timeout=int(ENGINE_TIMEOUT * 1000))
        deadline = started + ENGINE_TIMEOUT
        while time.monotonic() < deadline:
            attempt["status"] = response.status if response else None
            if response and attempt["status"] in {202, 429, 503}:
                attempt["retry_after_seconds"] = _retry_after(response.headers.get("retry-after"))
            if attempt["status"] != 200:
                attempt["reason"] = "http_" + str(attempt["status"])
                break
            if "/sorry/" in page.url or "/captcha" in page.url:
                attempt["reason"] = "challenge_page"
                break
            found = await page.locator(selector).count()
            # Google streams its results in; reading at the first heading
            # returned two of ten. DDG's static pages are complete at once.
            if found >= 1 and (engine != "google" or found >= 6
                               or time.monotonic() - started > 2.5):
                rows = await asyncio.wait_for(
                    _extract(page, engine, query, limit, diagnostics=attempt),
                    timeout=5.0 if engine == "google" else 2.0)
                added = [row for row in rows if row["url"] not in seen]
                seen.update(row["url"] for row in added)
                attempt["results"].extend(added)
                attempt["results"] = attempt["results"][:limit]
                attempt["pages"] += 1
                # Google is read once: re-reading would re-spend its per-page
                # destination budget. Unresolved rows travel in the attempt.
                if _usable(attempt["results"]) or engine == "google":
                    return attempt
                if not rows and attempt.get("unfiltered_usable"):
                    attempt["reason"] = "no_matching_candidates"
                    return attempt
            if time.monotonic() - started > 0.7:
                try:
                    body = (await page.locator("body").inner_text(timeout=500))[:1200].lower()
                except Exception:
                    body = ""
                if any(marker in body for marker in FAILURE_MARKERS):
                    attempt["reason"] = "challenge_page"
                    return attempt
            await asyncio.sleep(0.2)
        attempt["reason"] = attempt["reason"] or "engine_budget_exhausted"
    except asyncio.CancelledError:
        attempt["reason"] = "cancelled"
        raise
    except Exception as exc:
        attempt["reason"] = ("http_" + str(attempt["status"])
                             if attempt["status"] in {202, 429, 503}
                             else type(exc).__name__ + ": " + str(exc)[:100])
    finally:
        attempt["elapsed_s"] = round(time.monotonic() - started, 3)
        try:
            await asyncio.wait_for(page.close(), timeout=2.0)
        except Exception:
            pass
    return attempt


SEARCH_PROFILE = os.getenv("DETHROTTLED_SEARCH_PROFILE", "").strip()


def _profile_path():
    if not SEARCH_PROFILE or SEARCH_PROFILE.lower() in {"0", "false", "no", "off"}:
        return None
    if SEARCH_PROFILE.lower() in {"1", "true", "yes", "on"}:
        return Path("/state/search-profile.json")
    return Path(SEARCH_PROFILE)


def _load_search_profile():
    path = _profile_path()
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _save_search_profile(state) -> None:
    path = _profile_path()
    if path is None or not isinstance(state, dict):
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        pass


async def _race(browser, query: str, limit: int = 10, engines=None) -> dict:
    limit = max(1, min(limit, 10))
    started = time.monotonic()
    profile = _load_search_profile()
    try:
        context = await browser.new_context(
            _dethrottled_lane="native", **({"storage_state": profile} if profile else {})
        )
    except Exception:
        context = await browser.new_context(_dethrottled_lane="native")
    pending = {asyncio.create_task(_engine(context, engine, query, i * STAGGER, limit)): engine
               for i, engine in enumerate(engines or ORDER)}
    attempts, winner, backoff = [], None, False
    try:
        while pending and time.monotonic() - started < ENGINE_TIMEOUT + 2:
            remaining = max(0.1, ENGINE_TIMEOUT + 2 - (time.monotonic() - started))
            done, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED,
                                         timeout=remaining)
            if not done:
                break
            for task in done:
                engine = pending.pop(task)
                try:
                    attempt = task.result()
                except Exception as exc:
                    attempt = {"engine":engine,"status":None,
                               "reason":type(exc).__name__,"results":[]}
                attempts.append({k:v for k,v in attempt.items() if k != "results"} |
                                {"count":len(attempt["results"])})
                if _usable(attempt["results"]):
                    if winner is None or not winner["results"]:
                        winner = attempt
                elif attempt.get("reason") == "no_matching_candidates" and winner is None:
                    winner = attempt
            backoff = any(a.get("retry_after_seconds", 0) > 0 for a in attempts)
            if winner or backoff:
                break
    finally:
        cancelled = list(pending.values())
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        attempts.extend({"engine": engine, "status": None,
                         "reason": "cancelled_by_winner" if winner else "retry_after" if backoff
                         else "race_timeout",
                         "count": 0} for engine in cancelled)
        if _profile_path() is not None:
            try:
                _save_search_profile(await context.storage_state())
            except Exception:
                pass
        await context.close()
    return {"ok":winner is not None,
            "constraint_outcome": winner.get("reason") if winner else None,
            "engine":winner["engine"] if winner else None,
            "results": winner["results"][:limit] if winner else [],
            "requested_limit": limit, "broad_search": False,
            "attempts":attempts,
            "service_s":round(time.monotonic()-started,3)}


async def _watch_browser(app):
    while True:
        await asyncio.sleep(3)
        browsers = [app.state.browser]
        for extra in ("crawl_browser", "scoped_browser"):
            other = getattr(app.state, extra, None)
            if other is not None:
                browsers.append(other)
        if not all(browser.is_connected() for browser in browsers):
            os._exit(1)  # Compose restart policy restores the worker.


@asynccontextmanager
async def lifespan(app):
    adblock.FILTER.start()
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as playwright:
        graphics = os.environ.get("DETHROTTLED_BROWSER_GRAPHICS", "default")
        if graphics not in {"default", "mesa", "auto"}:
            raise ValueError("DETHROTTLED_BROWSER_GRAPHICS must be default, mesa or auto")
        graphics_args = (["--use-gl=angle", "--use-angle=gl", "--ignore-gpu-blocklist"]
                         if graphics in {"mesa", "auto"} else [])
        hardware_candidate = graphics == "auto" and bool(list(Path('/dev/dri').glob('renderD*')))
        if hardware_candidate:
            graphics_args[1] = "--use-angle=gl-egl"
            graphics_args += ["--enable-gpu-rasterization", "--enable-zero-copy"]
        channel = browser_channel()

        def launch_options(args):
            # Always headed. Headless Chrome read 0 of 10 bot-protected pages
            # that headed Chrome read 4 of, to save ~8% CPU (web-bench
            # browser-settings-ab, round 5); 1.9.0 removed the option.
            features = feature_options()
            options = {"headless": False, "downloads_path": str(DOWNLOAD_DIR),
                       "args": [*args, *NETWORK_ARGS, *features.get("args", [])]}
            if features:
                options["ignore_default_args"] = features["ignore_default_args"]
            options.update(browser_target())
            return options

        launch_fallback = False
        try:
            app.state.browser = await start_browser(playwright, launch_options(graphics_args))
        except Exception:
            if not hardware_candidate:
                raise
            launch_fallback = True
            graphics_args[1] = '--use-angle=gl'
            app.state.browser = await start_browser(playwright, launch_options(graphics_args))
        # Render and drive have different costs. Drive keeps the Mesa graphics
        # browser for interaction and challenge recovery. Render gets its own
        # headed browser with default graphics: half the CPU per page (0.98 s
        # against 1.92 s p50) with the same latency and the same hostile-site
        # reads (web-bench browser-settings-ab, round 6). Started on demand and
        # closed when idle (dnb_service). Standalone search workers skip it.
        app.state.crawl_browser = None
        app.state.crawl_factory = None
        # Scoped work (private targets, host allowlists) runs in its own
        # browser and identity when a scoped server is configured; it is
        # started on first use (dnb_service.scoped_browser).
        app.state.scoped_browser = None
        app.state.scoped_factory = (
            (lambda: start_browser(playwright, launch_options(graphics_args), "scoped"))
            if os.environ.get(BROWSER_SERVERS["scoped"]) else None)
        if os.getenv("DETHROTTLED_CRAWL_SEPARATE", "0") == "1":
            async def launch_crawl():
                return await start_browser(playwright, launch_options([]))

            app.state.crawl_factory = launch_crawl
            app.state.crawl_browser = await launch_crawl()
            # Same as a relaunch after an idle close (dnb_service), so the
            # first renders after start-up also report browser reuse.
            app.state.crawl_browser_started = time.monotonic()

        async def probe_graphics():
            context = await app.state.browser.new_context()
            try:
                page = await context.new_page()
                return await page.evaluate("""() => {
                  let c=document.createElement('canvas');c.width=2;c.height=2;
                  let g=c.getContext('webgl');if(!g)return {webgl:false};
                  let e=g.getExtension('WEBGL_debug_renderer_info');
                  let renderer=e?g.getParameter(e.UNMASKED_RENDERER_WEBGL):
                    g.getParameter(g.RENDERER);
                  g.clearColor(.25,.5,.75,1);g.clear(g.COLOR_BUFFER_BIT);
                  let pixel=new Uint8Array(4);g.readPixels(0,0,1,1,g.RGBA,g.UNSIGNED_BYTE,pixel);
                  return {webgl:true,renderer,pixel:Array.from(pixel)};
                }""")
            finally:
                await context.close()

        async def probe_features():
            try:
                session = await app.state.browser.new_browser_cdp_session()
                info = await session.send("SystemInfo.getInfo")
                features = info.get("gpu", {}).get("featureStatus", {})
                keys = ("2d_canvas", "gpu_compositing", "rasterization",
                        "webgl", "video_decode")
                return {key: features.get(key) for key in keys}
            except Exception:
                return {}
        try:
            info = await probe_graphics()
        except Exception:
            info = {'webgl': False}
        def software(renderer):
            return any(s in renderer.lower() for s in ('llvmpipe', 'swiftshader', 'software'))
        if hardware_candidate and (not info.get('webgl') or
                                   info.get('pixel') != [64, 128, 191, 255] or
                                   software(info.get('renderer', ''))):
            await app.state.browser.close()
            graphics_args = ['--use-gl=angle', '--use-angle=gl', '--ignore-gpu-blocklist']
            app.state.browser = await start_browser(playwright, launch_options(graphics_args))
            info = await probe_graphics()
            info['fallback_reason'] = 'hardware_not_verified'
        if launch_fallback:
            info['fallback_reason'] = 'hardware_launch_failed'
        info['hardware_verified'] = bool(info.get('webgl') and
            info.get('pixel') == [64, 128, 191, 255] and
            not software(info.get('renderer', 'software')))
        info['requested_mode'] = graphics
        info['effective_headless'] = False
        info['channel'] = channel or 'chromium'
        info['network_lane'] = 'native' if browser_filter.native_lane() else 'gate'
        info['feature_status'] = await probe_features()
        app.state.graphics = info
        watcher = asyncio.create_task(_watch_browser(app))
        session_reaper = asyncio.create_task(_reap_drive_sessions())
        try:
            yield
        finally:
            adblock.FILTER.stop()
            watcher.cancel()
            session_reaper.cancel()
            await asyncio.gather(watcher, session_reaper, return_exceptions=True)
            await _close_all_drive_sessions()
            await app.state.browser.close()
            if getattr(app.state, "crawl_browser", None):
                await app.state.crawl_browser.close()


app = FastAPI(title="Dethrottled browser search worker", lifespan=lifespan)


class SearchRequest(BaseModel):
    query: str = Field(min_length=2, max_length=4096)
    limit: int = Field(default=10, ge=1, le=10)
    # Default: the DDG race. ["google"] is the caller's last resort.
    engines: list[Literal["ddg-lite", "ddg-html", "google"]] | None = Field(
        default=None, max_length=3)


# ---------------------------------------------------------------------------
# /drive - scripted control of the same warm, headed browser
#
# The search worker discovers URLs. This drives the browser that already lives
# here: navigate, click, fill, wait, read, screenshot. It exists so a caller
# that has to *interact* with a page can ask over HTTP instead of reaching
# around the container to launch Playwright itself -- which means the display,
# the browser build, and the headed/stealth configuration stay in one place
# instead of being rediscovered (and mis-set) by every caller.
#
# Deliberately NOT a general remote-control surface. A closed set of actions, a
# hard step ceiling, a wall-clock deadline, its own concurrency gate, and every
# step's outcome reported. A step that fails says why and stops the run; it
# never silently continues and never reports success it did not observe.
# ---------------------------------------------------------------------------
DRIVE_SEMAPHORE = asyncio.Semaphore(2)
DRIVE_QUEUE_TIMEOUT = 10.0
MAX_STEPS = 40
MAX_DRIVE_SESSIONS = int(os.environ.get("DETHROTTLED_DRIVE_MAX_SESSIONS", "8"))
DRIVE_SESSION_TTL = int(os.environ.get("DETHROTTLED_DRIVE_SESSION_TTL", "1800"))
# Automatic read sessions ("auto-reader-…") are opened by the API's browser
# reads, one per site. Each keeps its page open, still running the site's
# JavaScript, and a shop or app page holds 0.5-0.6 GB. Measured on 14 Nov:
# six such pages idle for up to 30 minutes put the browser worker at 94% of
# its 4 GiB limit, and the renderer then refused reads for every site. A
# successful read saves a checkpoint (cookies and storage) before it returns,
# so closing the idle page loses nothing the next read of that site needs.
# Named /drive sessions keep the full TTL: their live page is the caller's state.
READ_SESSION_PREFIX = "auto-reader-"
# Five minutes, not less: read recovery hands its live page to the caller as
# read_plan.browser_session, and an agent can easily think for a minute or two
# before continuing it. Reads that finish normally park their page at once.
READ_SESSION_IDLE = int(os.environ.get("DETHROTTLED_READ_SESSION_IDLE_SECONDS", "300"))
DRIVE_SESSIONS: dict[str, dict] = {}
DRIVE_SESSIONS_LOCK = asyncio.Lock()

# Actions this worker will perform, and nothing else.
DOWNLOAD_DIR = Path("/tmp/dethrottled-downloads")
DOWNLOAD_LIMIT = 32 * 1024 * 1024
DOWNLOAD_LOCK = asyncio.Lock()

SETTLE_MAX_ADDED_CHARS = int(os.getenv("DNB_SCROLL_MAX_ADDED_CHARS", "50000"))
# Readiness: "networkidle" (500 ms with no requests) arrives late or never on
# pages with analytics, polling or sockets -- measured 2.4-3.1 s on five of
# eight application pages -- while their visible text had stopped changing
# 1-2 s earlier. Settling ends at whichever comes first: network idle, or
# SETTLE_MIN_TEXT characters of visible text unchanged for SETTLE_STABLE_SECONDS.
# Text below the floor (a loading shell) keeps waiting for the network.
SETTLE_POLL_SECONDS = 0.2
SETTLE_STABLE_SECONDS = float(os.getenv("DNB_SETTLE_STABLE_SECONDS", "0.6"))
SETTLE_MIN_TEXT = int(os.getenv("DNB_SETTLE_MIN_TEXT", "500"))
# A scroll round that adds height but less text than this (lazy images) ends scrolling.
SCROLL_MIN_TEXT_GROWTH = int(os.getenv("DNB_SCROLL_MIN_TEXT_GROWTH", "100"))
_TEXT_LENGTH = "() => ((document.body && document.body.innerText) || '').length"


async def settle_quiet(scope, budget_seconds: float) -> str:
    """Wait, bounded, until the page's content has arrived.

    Returns how the wait ended: `network_idle`, `text_stable`, `budget` or
    `skipped`. Never raises: a page that cannot be probed is captured as is.
    """
    if budget_seconds <= 0:
        return "skipped"
    end = time.monotonic() + budget_seconds
    idle = asyncio.ensure_future(
        scope.wait_for_load_state("networkidle", timeout=budget_seconds * 1000))
    idle.add_done_callback(lambda f: f.cancelled() or f.exception())
    last, since, outcome = None, time.monotonic(), "budget"
    try:
        while (remaining := end - time.monotonic()) > 0:
            await asyncio.wait({idle}, timeout=min(SETTLE_POLL_SECONDS, remaining))
            if idle.done():
                if not idle.cancelled() and idle.exception() is None:
                    outcome = "network_idle"
                break
            try:
                length = await scope.evaluate(_TEXT_LENGTH)
            except Exception:
                break
            now = time.monotonic()
            if length != last:
                last, since = length, now
            elif length >= SETTLE_MIN_TEXT and now - since >= SETTLE_STABLE_SECONDS:
                outcome = "text_stable"
                break
    finally:
        if not idle.done():
            idle.cancel()
    return outcome


def scroll_grew(before: dict, after: dict) -> bool:
    """A scroll round loaded more content: taller and with more text."""
    return (after.get("height", 0) > before.get("height", 0)
            and after.get("text", 0) - before.get("text", 0) >= SCROLL_MIN_TEXT_GROWTH)
DRIVE_ACTIONS = (
    "goto", "click", "fill", "type", "press", "select", "check", "uncheck", "hover",
    "wait", "wait_for", "text", "html", "attr", "count", "snapshot", "url", "title",
    "download", "network", "checkpoint", "tabs", "switch_tab", "history",
    "read_state", "scroll", "expand_details", "settle",
)
SCREENSHOT_MODES = ("never", "failure", "canary", "always")
INTERACTIVE_SELECTOR = (
    "a,button,input,textarea,select,[role],[contenteditable=true],[tabindex]"
)


class DriveActionFailure(RuntimeError):
    """A concise failure reason plus machine-readable browser diagnostics."""

    def __init__(self, reason: str, diagnostics: dict):
        super().__init__(reason)
        self.diagnostics = diagnostics


class DriveStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(min_length=1, max_length=20)
    frame: str = Field(default="", max_length=1000,
                       description="CSS selector for an allowed iframe")
    selector: str = Field(default="", max_length=1000)
    value: str = Field(default="", max_length=4000)
    url: str = Field(default="", max_length=2048)
    ms: int = Field(default=1000, ge=0, le=30000)
    delay_ms: int = Field(default=0, ge=0, le=1000)
    name: str = Field(default="", max_length=200)
    index: int = Field(default=0, ge=0, le=500)
    limit: int = Field(default=10, ge=1, le=10)
    max_chars: int | None = Field(default=None, ge=1, le=1000000)


class DriveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Optional first navigation; steps may also carry their own goto.
    url: str = Field(default="", max_length=2048)
    steps: list[DriveStep] = Field(default_factory=list, max_length=MAX_STEPS)
    # Whole-run budget. Individual actions also have their own ceiling; this is
    # the backstop so one slow selector cannot hold a browser forever.
    timeout_ms: int = Field(default=45000, ge=1000, le=180000)
    # Internal readers can inspect a committed document while slow scripts load.
    navigation_wait: Literal["commit", "domcontentloaded"] = "domcontentloaded"
    # A named session retains cookies, local storage and its current page.
    # Empty means an ephemeral context that is closed after this request.
    session: str = Field(default="", max_length=64, pattern=r"^[A-Za-z0-9._-]*$")
    operation_id: str = Field(default="", max_length=100, pattern=r"^[A-Za-z0-9._-]*$")
    close_session: bool = False
    # Close the live page after this request but keep the saved checkpoint; the
    # next call to the session restores cookies and storage from it. Used by
    # automatic reads, which need the site's cookies again but not its tab.
    park_session: bool = False
    allowed_hosts: list[str] = Field(default_factory=list, max_length=32)
    public_only: bool = False
    canaries: list[str] = Field(default_factory=list, max_length=20)
    include_events: bool = True
    # bool remains accepted for clients written against v1: true=always,
    # false=never. New callers should use the explicit modes.
    screenshot: bool | Literal["never", "failure", "canary", "always"] = "failure"
    screenshot_full_page: bool = False


def _screenshot_mode(value) -> str:
    if value is True:
        return "always"
    if value is False:
        return "never"
    return value


def _host_allowed(url: str, allowed_hosts: list[str]) -> bool:
    if not allowed_hosts:
        return True
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in ("http", "https") or not host:
        return False
    for raw in allowed_hosts:
        pattern = raw.lower().strip().rstrip(".")
        if pattern.startswith("*."):
            root = pattern[2:]
            if host == root or host.endswith("." + root):
                return True
        elif host == pattern:
            return True
    return False


EVENT_CHANNELS = ("dialogs", "console", "page_errors", "request_failures", "http_errors")
# Where a canary showing up means script ran with it, not that the page echoed it.
EXECUTION_CHANNELS = ("dialogs", "console", "page_errors")


def _new_event_store() -> dict[str, deque]:
    store = {name: deque(maxlen=100) for name in EVENT_CHANNELS}
    # The <title> each main-document response carried, so a canary in the live title
    # can be told apart: sent by the server (reflection) or set by script. Internal:
    # never returned as an event or searched as a channel.
    store["_server_titles"] = deque(maxlen=20)
    store["_title_reads"] = deque(maxlen=20)
    return store


_TITLE = re.compile(r"<title[^>]*>(.*?)</title\s*>", re.I | re.S)


def _normal_title(value: str) -> str:
    return " ".join(value.split())


def _server_title(html_text: str) -> str:
    import html as html_lib
    found = _TITLE.search(html_text[:400000])
    return _normal_title(html_lib.unescape(found[1])) if found else ""


def _without_fragment(url: str) -> str:
    return url.split("#", 1)[0]


def _install_event_capture(page, events: dict[str, deque]) -> None:
    async def dismiss(dialog):
        events["dialogs"].append({"type": dialog.type, "message": dialog.message[:1000]})
        try:
            await dialog.dismiss()
        except Exception:
            pass

    page.on("dialog", lambda dialog: asyncio.create_task(dismiss(dialog)))
    page.on("console", lambda msg: events["console"].append({
        "type": msg.type, "text": msg.text[:2000]}))
    page.on("pageerror", lambda exc: events["page_errors"].append(str(exc)[:2000]))
    page.on("requestfailed", lambda req: events["request_failures"].append({
        "url": req.url[:2048], "method": req.method, "reason": str(req.failure)[:500]}))
    page.on("response", lambda response: events["http_errors"].append({
        "url": response.url[:2048], "status": response.status})
        if response.status >= 400 else None)

    async def read_title(response):
        try:
            text = await response.text()
        except Exception:
            return  # no body (a redirect, or the page moved on): origin stays unknown
        events["_server_titles"].append({"url": _without_fragment(response.url),
                                         "title": _server_title(text)})

    def document_response(response):
        request = response.request
        if not main_document(request):
            return
        page._dethrottled_document_response = response
        if "_title_reads" in events:
            events["_title_reads"].append(asyncio.create_task(read_title(response)))

    def main_document(request):
        # Popup requests can arrive before Playwright exposes their frame.
        with suppress(Exception):
            return request.resource_type == "document" and request.frame == page.main_frame
        return False

    def document_request(request):
        if main_document(request):
            page._dethrottled_document_response = None

    page.on("request", document_request)
    page.on("response", document_response)


async def _install_scope_route(page, allowed_hosts: list[str], public_only=False) -> None:
    if not allowed_hosts:
        return

    async def scoped(route, request):
        if request.is_navigation_request() and request.frame == page.main_frame:
            if not _host_allowed(request.url, allowed_hosts):
                await route.abort("blockedbyclient")
                return
        if public_only:
            await route.fallback()
        else:
            await route.fallback()

    await page.route("**/*", scoped)


async def _public_network_target(url: str) -> bool:
    import socket
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in {"http", "https"} or not host or parsed.username:
        return False
    try:
        addresses = await asyncio.to_thread(socket.getaddrinfo, host, parsed.port or (
            443 if parsed.scheme == "https" else 80), 0, socket.SOCK_STREAM)
        return bool(addresses) and all(ipaddress.ip_address(row[4][0]).is_global
                                       for row in addresses)
    except (OSError, ValueError):
        return False


def _top_level_navigation(request):
    if not request.is_navigation_request():
        return False
    try:
        return request.frame == request.frame.page.main_frame
    except Exception:
        # A navigation with no inspectable frame must not weaken origin scope.
        return True


def _response_access(access, status, headers):
    if headers.get("x-dethrottled-blocked") == "adblock":
        access.update(status="blocked", reason="adblock_blocked")
    elif headers.get("cf-mitigated", "").strip().lower() == "challenge":
        access.update(status="challenge", reason="navigation_challenge_header")
    elif status >= 400:
        access.update(status="http_error", reason=f"navigation_http_{status}")
    return access


async def _inspect_access(page, response=None):
    try:
        snapshot = await asyncio.wait_for(page.evaluate("""() => {
          const navigation = performance.getEntriesByType('navigation')[0];
          return {text:(document.body?.innerText || '').slice(0,5000), title:document.title,
                  url:navigation?.name || location.href, status:navigation?.responseStatus || 0};
        }"""), timeout=1)
        access = assess_access(snapshot["text"], snapshot["title"], page.url)
    except Exception:
        access = {"status": "unknown", "reason": "assessment_unavailable",
                  "answer_verified": False, "source_complete": False}
        snapshot = {"url": page.url, "status": 0}
    if response is not None:
        return _response_access(access, response.status, response.headers)
    # Chromium reports the current document's status, even after a reload at
    # the same URL. Use browser-side headers only when they match that document.
    latest = getattr(page, "_dethrottled_document_response", None)
    headers = {}
    if (latest is not None and latest.status == snapshot["status"]
            and _without_fragment(latest.url) == _without_fragment(snapshot["url"])):
        headers = latest.headers
    return _response_access(access, snapshot["status"], headers)


async def _prepare_navigation(context, url):
    if os.getenv('DETHROTTLED_BROWSER_RECOVERY', 'auto') == 'off':
        return None
    recipe = navigation_recipe(url)
    if not recipe:
        return None
    existing = await context.cookies(url)
    added = not any(c['name'] == recipe['cookie']['name'] for c in existing)
    if added:
        await context.add_cookies([recipe['cookie']])
    return dict(name=recipe['name'], cookie_added=added,
                existing_preference_preserved=not added, settle_ms=recipe['settle_ms'])


async def _navigate(state, body, url, timeout, deadline):
    page = state["page"]
    allowed = state["allowed_hosts"]
    adblock.check(url, "browser")
    if allowed and not _host_allowed(url, allowed):
        raise ValueError("navigation outside allowed_hosts")
    state['navigation_policy_blocked'] = False
    recovery = await _prepare_navigation(state['context'], url)
    state['navigation_recovery'] = recovery
    at = time.monotonic()
    failures = []
    def failed(request):
        if request.is_navigation_request() and adblock.FILTER.match(request.url):
            failures.append(adblock.FILTER.match(request.url))
    page.on('requestfailed', failed)
    try:
        response = await page.goto(url, wait_until=body.navigation_wait, timeout=timeout)
    except adblock.AdblockBlocked:
        state['navigation_policy_blocked'] = True
        raise
    except Exception:
        if failures:
            state['navigation_policy_blocked'] = True
            raise adblock.AdblockBlocked(failures[-1]) from None
        raise
    finally:
        page.remove_listener('requestfailed', failed)
    if recovery:
        remaining_ms = min(recovery['settle_ms'], max(1, int(
            (deadline - time.monotonic()) * 1000)))
        try:
            await page.wait_for_function("""isThread => {
              const text=document.body?.innerText || '';
              const post=document.querySelector('shreddit-post');
              if (text.length <= 600 || !post) return false;
              if (isThread) return !!document.querySelector('shreddit-comment') ||
                /be the first to comment|no comments yet/i.test(text);
              return !!post.getAttribute('post-title');
            }""", arg='/comments/' in urlparse(url).path, timeout=remaining_ms)
            recovery['settled'] = True
        except Exception as exc:
            recovery.update(settled=False, settle_outcome=type(exc).__name__)
        recovery['elapsed_ms'] = round((time.monotonic() - at) * 1000, 2)
        state['navigation_recovery'] = recovery
    access = await _inspect_access(page, response)
    if response and response.headers.get('x-dethrottled-blocked') == 'adblock':
        state['navigation_policy_blocked'] = True
        raise adblock.AdblockBlocked(urlparse(page.url).hostname or 'browser_navigation')
    return {"access": access, **({'recovery': recovery} if recovery else {}),
            "url": page.url, "status": response.status if response else None,
            "wait_until": body.navigation_wait,
            "challenge_headers": ({"cf-mitigated": response.headers["cf-mitigated"]}
                                  if response and "cf-mitigated" in response.headers else {})}


def _indexeddb_state(storage):
    return {origin["origin"]: sorted(origin["indexedDB"], key=lambda db: db["name"])
            for origin in storage.get("origins", []) if origin.get("indexedDB")}


async def _restored_context(browser, storage_state):
    """Verify IndexedDB before handing a restored context to page scripts."""
    expected = _indexeddb_state(storage_state or {})
    for attempt in range(3):
        context = await browser.new_context(accept_downloads=True,
            **({"storage_state": storage_state} if storage_state else {}))
        if not expected:
            return context, 0
        try:
            actual = _indexeddb_state(await context.storage_state(indexed_db=True))
        except BaseException:
            await context.close()
            raise
        if all(actual.get(origin) == databases for origin, databases in expected.items()):
            return context, attempt + 1
        await context.close()
    raise ValueError("checkpoint_indexeddb_restore_incomplete; original_checkpoint_preserved")


async def _make_drive_state(browser, allowed_hosts: list[str], public_only=False,
                            storage_state=None, session_storage=None) -> dict:
    context, restore_attempts = await _restored_context(browser, storage_state)
    if session_storage:
        await context.add_init_script("""(() => {
          const saved = %s;
          const values = saved[location.origin];
          if (values && !sessionStorage.getItem(saved.__restoreMarker)) {
            for (const [key, value] of Object.entries(values)) sessionStorage.setItem(key, value);
            sessionStorage.setItem(saved.__restoreMarker, '1');
          }
        })();""" % json.dumps({**session_storage,
                             "__restoreMarker": "__dth_" + secrets.token_hex(12)}))
    if public_only or allowed_hosts:
        async def public_route(route, request):
            if _top_level_navigation(request) and not _host_allowed(request.url, allowed_hosts):
                await route.abort("blockedbyclient")
            elif not public_only or await _public_network_target(request.url):
                await route.fallback()
            else:
                await route.abort("blockedbyclient")
        await context.route("**/*", public_route)
    page = await context.new_page()
    page.set_default_timeout(8000)
    events = _new_event_store()
    _install_event_capture(page, events)
    await _install_scope_route(page, allowed_hosts, public_only=public_only)
    responses = deque(maxlen=50)
    def capture_response(response):
        if response.request.resource_type in {"xhr", "fetch"}:
            responses.append({"response_id": secrets.token_hex(12), "response": response})
    page.on("response", capture_response)
    def capture_page(new_page):
        new_page.set_default_timeout(8000)
        _install_event_capture(new_page, events)
        new_page.on("response", capture_response)
    context.on("page", capture_page)
    return {"context": context, "page": page, "events": events, "responses": responses,
            "allowed_hosts": list(allowed_hosts), "public_only": public_only,
            "indexeddb_restore_attempts": restore_attempts,
            "lock": asyncio.Lock(), "history": deque(maxlen=200),
            "last_used": time.monotonic()}


async def _close_drive_state(state: dict) -> None:
    try:
        await asyncio.wait_for(state["context"].close(), timeout=5)
    except Exception:
        pass


async def _drop_drive_session(session_id: str, expected: dict | None = None) -> bool:
    async with DRIVE_SESSIONS_LOCK:
        state = DRIVE_SESSIONS.get(session_id)
        if state is None or (expected is not None and state is not expected):
            return False
        DRIVE_SESSIONS.pop(session_id, None)
    await _close_drive_state(state)
    return True


async def _close_all_drive_sessions() -> None:
    async with DRIVE_SESSIONS_LOCK:
        states = list(DRIVE_SESSIONS.values())
        DRIVE_SESSIONS.clear()
    await asyncio.gather(*(_close_drive_state(s) for s in states), return_exceptions=True)


def _session_idle_limit(session_id: str) -> float:
    if session_id.startswith(READ_SESSION_PREFIX) and READ_SESSION_IDLE > 0:
        return min(READ_SESSION_IDLE, DRIVE_SESSION_TTL)
    return DRIVE_SESSION_TTL


async def _close_idle_sessions(select) -> int:
    """Close every unlocked session for which select(session_id, idle_seconds)."""
    now = time.monotonic()
    async with DRIVE_SESSIONS_LOCK:
        closing = [(sid, state) for sid, state in DRIVE_SESSIONS.items()
                   if not state["lock"].locked() and select(sid, now - state["last_used"])]
        for sid, _ in closing:
            DRIVE_SESSIONS.pop(sid, None)
    await asyncio.gather(*(_close_drive_state(s) for _, s in closing),
                         return_exceptions=True)
    return len(closing)


async def reclaim_idle_read_sessions(min_idle: float = 5.0) -> int:
    """Close idle automatic read sessions now, to relieve memory pressure.

    Only automatic read sessions qualify: their checkpoint holds what the next
    read needs. Named sessions are never closed early.
    """
    return await _close_idle_sessions(
        lambda sid, idle: sid.startswith(READ_SESSION_PREFIX) and idle >= min_idle)


async def _reap_drive_sessions() -> None:
    interval = min(60, max(10, DRIVE_SESSION_TTL // 4))
    if READ_SESSION_IDLE > 0:
        interval = min(interval, max(5, READ_SESSION_IDLE // 6))
    while True:
        await asyncio.sleep(interval)
        await _close_idle_sessions(lambda sid, idle: idle > _session_idle_limit(sid))


async def _get_drive_state(browser, body: DriveRequest) -> tuple[dict, bool]:
    if not body.session:
        return await _make_drive_state(browser, body.allowed_hosts,
                                       **({"public_only": True} if body.public_only else {})), True
    evicted = None
    async with DRIVE_SESSIONS_LOCK:
        existing = DRIVE_SESSIONS.get(body.session)
        if existing is not None:
            if body.public_only and not existing.get("public_only"):
                raise HTTPException(409, "public target policy cannot change within a session")
            if body.allowed_hosts and body.allowed_hosts != existing["allowed_hosts"]:
                raise HTTPException(409, "allowed_hosts cannot change within a session")
            existing["last_used"] = time.monotonic()
            return existing, False
        has_navigation = bool(body.url) or any(
            step.action.lower() == "goto" and bool(step.url) for step in body.steps
        )
        checkpoint = _load_checkpoint(body.session)
        if checkpoint:
            if ((body.allowed_hosts and checkpoint["allowed_hosts"] != body.allowed_hosts)
                    or checkpoint["public_only"] != body.public_only):
                raise HTTPException(409, "checkpoint scope must match original session")
            body.allowed_hosts = checkpoint["allowed_hosts"]
            has_navigation = True
        if not has_navigation:
            # A missing, expired, or evicted session must not masquerade as a
            # successful call against a new about:blank context. The caller
            # has lost state and needs to navigate/login again.
            raise HTTPException(
                409,
                "drive session not found; navigate first to create it, then reuse "
                "the returned session.id",
            )
        if len(DRIVE_SESSIONS) >= MAX_DRIVE_SESSIONS:
            # Generated sessions are a convenience and must not permanently
            # consume the finite pool if a caller forgets to close one. Never
            # evict an explicitly named workflow; only the least-recently-used
            # auto session is disposable.
            candidates = [
                (sid, item) for sid, item in DRIVE_SESSIONS.items()
                if sid.startswith("auto-") and not item["lock"].locked()
            ]
            if not candidates:
                raise HTTPException(429, "drive session limit reached")
            evicted_id, evicted = min(
                candidates, key=lambda pair: pair[1]["last_used"]
            )
            DRIVE_SESSIONS.pop(evicted_id, None)
        state = await _make_drive_state(browser, body.allowed_hosts,
                                       **({"public_only": True} if body.public_only else {}),
                                       **({"storage_state": checkpoint["storage"],
                                           "session_storage": checkpoint.get("session_storage") }
                                          if checkpoint else {}))
        if checkpoint:
            state["history"] = deque(checkpoint.get("history", []), maxlen=200)
            state["sequence"] = checkpoint.get("sequence", 0)
            state["restored"] = True
            if not body.url:
                target = checkpoint["url"]
                if not _host_allowed(target, body.allowed_hosts):
                    await _close_drive_state(state)
                    raise HTTPException(409, "checkpoint navigation scope mismatch")
                try:
                    await _navigate(
                        state, body.model_copy(update={"navigation_wait": "domcontentloaded"}),
                        target, 15000, time.monotonic() + 15)
                except BaseException:
                    await _close_drive_state(state)
                    raise
        DRIVE_SESSIONS[body.session] = state
    if evicted is not None:
        await _close_drive_state(evicted)
    return state, False


def _events_since_start(events: dict[str, deque]) -> dict[str, list]:
    return {name: list(items) for name, items in events.items() if not name.startswith("_")}


async def _locator_diagnostics(page, locator) -> dict:
    """Explain why an already-resolved locator may not be actionable."""
    try:
        count = await locator.count()
    except Exception as exc:
        return {
            "count": None,
            "timeout_stage": "locator_resolution",
            "diagnostic_error": type(exc).__name__ + ": " + str(exc)[:240],
        }
    diagnostics = {
        "count": count,
        "timeout_stage": "actionability" if count else "locator_resolution",
    }
    if not count:
        diagnostics["actionability"] = "detached"
        return diagnostics
    try:
        first = await locator.evaluate("""el => {
          const rect = el.getBoundingClientRect();
          const style = getComputedStyle(el);
          const inViewport = rect.bottom > 0 && rect.right > 0
            && rect.top < innerHeight && rect.left < innerWidth;
          const cx = Math.max(0, Math.min(innerWidth - 1, rect.left + rect.width / 2));
          const cy = Math.max(0, Math.min(innerHeight - 1, rect.top + rect.height / 2));
          const hit = inViewport ? document.elementFromPoint(cx, cy) : null;
          const describe = node => {
            if (!node) return null;
            let value = node.tagName.toLowerCase();
            if (node.id) value += '#' + node.id;
            if (node.classList.length) value += '.' + [...node.classList].slice(0, 3).join('.');
            const label = node.getAttribute('aria-label');
            return label ? value + '[aria-label="' + label.slice(0, 80) + '"]' : value;
          };
          return {
            attached: el.isConnected,
            visible: style.display !== 'none' && style.visibility !== 'hidden'
              && Number(style.opacity) > 0 && rect.width > 0 && rect.height > 0,
            enabled: !(el.disabled || el.getAttribute('aria-disabled') === 'true'),
            pointer_events: style.pointerEvents,
            box: {x: rect.x, y: rect.y, width: rect.width, height: rect.height},
            viewport: {width: innerWidth, height: innerHeight},
            in_viewport: inViewport,
            receives_events: !!hit && (hit === el || el.contains(hit)),
            hit_target: describe(hit)
          };
        }""", timeout=1000)
        diagnostics.update(first)
        await asyncio.sleep(0.1)
        second_box = await locator.evaluate("""el => {
          const r = el.getBoundingClientRect();
          return {x: r.x, y: r.y, width: r.width, height: r.height};
        }""", timeout=1000)
        diagnostics["movement_px"] = round(max(
            abs(first["box"][key] - second_box[key])
            for key in ("x", "y", "width", "height")
        ), 2)
        diagnostics["stable"] = diagnostics["movement_px"] <= 1
    except Exception as exc:
        diagnostics["diagnostic_error"] = type(exc).__name__ + ": " + str(exc)[:240]
    return diagnostics


async def _act_allowing_navigation(page, act, load_ms: int):
    """Run a click or key press that may start a page load.

    Playwright counts the wait for a navigation the action started inside the
    action's own timeout (one second by default). A login form whose next page took
    longer was reported as `click_actionability_timeout:detached` although the click
    landed and the user was signed in. A main-frame navigation that started after
    the action began, or Playwright's own "click action done", means the action
    landed: wait for the new page instead of failing the step.

    "The new page" means the navigation has committed, not just that a document is
    loaded: until commit, the old page is still the loaded document, and a load-state
    wait alone returns at once (1.13.3 did that, so the next step ran against a page
    still on its way and timed out). A redirect is followed to its final request; a
    navigation that ends without committing (a download, a 204, a failure) ends the
    wait too.
    """
    state = {"request": None}
    settled = asyncio.Event()

    def on_request(request):
        try:
            if request.is_navigation_request() and request.frame == page.main_frame:
                state["request"] = request  # the latest: a redirect replaces its origin
        except Exception:
            pass

    def on_navigated(frame):
        if frame == page.main_frame:
            settled.set()

    def on_done(request):
        try:
            if request is state["request"] and request.redirected_to is None:
                settled.set()
        except Exception:
            pass

    listeners = (("request", on_request), ("framenavigated", on_navigated),
                 ("requestfinished", on_done), ("requestfailed", on_done))
    for event, handler in listeners:
        page.on(event, handler)
    try:
        await act()
        return True
    except Exception as exc:
        landed = state["request"] is not None or "click action done" in str(exc)
        if type(exc).__name__ != "TimeoutError" or not landed:
            raise
        try:
            await asyncio.wait_for(settled.wait(), load_ms / 1000)
            await page.wait_for_load_state("domcontentloaded", timeout=load_ms)
        except Exception:
            pass  # the next step, or the final page state, shows what loaded
        return True
    finally:
        for event, handler in listeners:
            page.remove_listener(event, handler)


def _actionability_reason(diagnostics: dict, browser_error: str = "") -> str:
    message = browser_error.lower()
    for fragment, reason in (
        ("intercepts pointer events", "covered"),
        ("not stable", "unstable"),
        ("outside of the viewport", "out_of_viewport"),
        ("not visible", "hidden"),
        ("not enabled", "disabled"),
        ("not attached", "detached"),
    ):
        if fragment in message:
            return reason
    if diagnostics.get("count") is None:
        return "selector_error"
    if not diagnostics.get("count") or diagnostics.get("attached") is False:
        return "detached"
    if diagnostics.get("visible") is False:
        return "hidden"
    if diagnostics.get("enabled") is False:
        return "disabled"
    if diagnostics.get("pointer_events") == "none":
        return "not_receiving_events"
    if diagnostics.get("in_viewport") is False:
        return "out_of_viewport"
    if diagnostics.get("receives_events") is False:
        return "covered"
    if diagnostics.get("stable") is False:
        return "unstable"
    return "unknown"


async def _snapshot(page, selector: str, limit: int) -> list[dict]:
    locator = page.locator(selector or INTERACTIVE_SELECTOR)
    return await locator.evaluate_all("""(roots, options) => {
      const seen = new Set();
      const elements = [];
      const add = el => {
        if (!seen.has(el)) { seen.add(el); elements.push(el); }
      };
      for (const root of roots) {
        add(root);
        if (options.expand) root.querySelectorAll(options.interactive).forEach(add);
      }
      const visible = elements.filter(el => {
        const rect = el.getBoundingClientRect();
        const style = getComputedStyle(el);
        return el.isConnected && style.display !== 'none'
          && style.visibility !== 'hidden' && Number(style.opacity) > 0
          && rect.width > 0 && rect.height > 0;
      });
      const roleOf = el => el.getAttribute('role') || (
        {button:'button',a:'link',textarea:'textbox',select:'combobox'}[
          el.tagName.toLowerCase()] || '');
      const nameOf = el => (el.getAttribute('aria-label') || el.innerText || el.value || '').trim();
      return visible.slice(0, options.limit).map((el) => {
      const text = (
        el.innerText || el.value || el.getAttribute('aria-label') || ''
      ).trim().slice(0, 240);
      const esc = (s) => String(s || '').replace(/\\\\/g, '\\\\\\\\').replace(/"/g, '\\\\"');
      let hint = el.id ? '#' + CSS.escape(el.id) : '';
      if (!hint && el.getAttribute('data-testid')) {
        hint = '[data-testid="' + esc(el.getAttribute('data-testid')) + '"]';
      }
      if (!hint && el.getAttribute('name')) {
        hint = el.tagName.toLowerCase()
          + '[name="' + esc(el.getAttribute('name')) + '"]';
      }
      if (!hint && text && ['BUTTON','A'].includes(el.tagName)) {
        const role = el.getAttribute('role') || (el.tagName === 'BUTTON' ? 'button' : 'link');
        hint = 'role=' + role + '[name=' + JSON.stringify(
          el.getAttribute('aria-label') || text) + ']';
      }
      const matching = hint.startsWith('role=')
        ? visible.filter(other => roleOf(other) === roleOf(el) && nameOf(other) === nameOf(el))
        : (hint ? Array.from(document.querySelectorAll(hint)) : []);
      return {
        tag: el.tagName.toLowerCase(), role: roleOf(el),
        selector_count: matching.length, selector_index: matching.indexOf(el),
        ambiguous: matching.length > 1,
        type: el.getAttribute('type') || '',
        text, name: el.getAttribute('name') || '', id: el.id || '',
        aria_label: el.getAttribute('aria-label') || '',
        placeholder: el.getAttribute('placeholder') || '',
        href: (el.href || '').slice(0, 1000), testid: el.getAttribute('data-testid') || '',
        visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length),
        disabled: !!el.disabled, selector: hint
      };
    });
    }""", {"limit": limit, "expand": bool(selector),
             "interactive": INTERACTIVE_SELECTOR})


def _title_origin(title: str, url: str, server_titles) -> str:
    """script: the live title differs from the one the server sent for this document;
    server: it is the server's; unknown: no server copy was readable."""
    sent = [entry["title"] for entry in server_titles
            if entry["url"] == _without_fragment(url)]
    if not sent:
        return "unknown"
    return "server" if _normal_title(title) == sent[-1] else "script"


async def _canary_matches(page, events: dict[str, deque], canaries: list[str]) -> list[dict]:
    """Where each canary showed up, and whether that is reflection (the page, its URL or
    a server-sent title echoing it) or a sign that script ran with it (a dialog, the
    console, a page error, or a title script changed). A signal, not proof: the site's
    own scripts can log or retitle with input too."""
    if not canaries:
        return []
    pending = [task for task in events.get("_title_reads", ()) if not task.done()]
    if pending:
        await asyncio.wait(pending, timeout=1.5)
    title = await page.title()
    url = page.url
    try:
        body_text = (await page.locator("body").inner_text(timeout=1000))[:16000]
    except Exception:
        body_text = ""
    event_text = {name: str(list(events[name])) for name in EVENT_CHANNELS if name in events}
    found = []
    for canary in canaries:
        reflection, execution = [], []
        title_origin = None
        if canary in title:
            title_origin = _title_origin(title, url, events.get("_server_titles", ()))
            (execution if title_origin == "script" else reflection).append("title")
        if canary in url:
            reflection.append("url")
        if canary in body_text:
            reflection.append("visible_text")
        for name, text in event_text.items():
            if canary in text:
                (execution if name in EXECUTION_CHANNELS else reflection).append(name)
        channels = [c for c in ("title", "url", "visible_text", *EVENT_CHANNELS)
                    if c in reflection or c in execution]
        if channels:
            match = {"canary": canary, "channels": channels,
                     "reflection_channels": reflection, "execution_channels": execution,
                     "execution_signal": bool(execution)}
            if title_origin:
                match["title_origin"] = title_origin
            found.append(match)
    return found


@app.get("/health")
async def health():
    if not app.state.browser.is_connected():
        raise HTTPException(503, "browser disconnected")
    return {"ok":True,"active":ACTIVE,"waiting":WAITING,
            "graphics": getattr(app.state, "graphics", {}), "adblock": adblock.FILTER.status()}


@app.get("/metrics")
async def metrics():
    return {"active":ACTIVE,"waiting":WAITING,"max_active":3,
            "max_waiting":MAX_WAITING,"counts":dict(STATS),
            "recent_latency_s":list(LATENCIES), "recent_failures":list(RECENT_FAILURES)}


@app.post("/pace")
async def pace():
    """Share upstream pacing with the API's cheap static discovery adapter."""
    await _pace_ddg()
    return {"ok": True}


@app.post("/search")
async def search(body: SearchRequest):
    global ACTIVE, WAITING
    query = body.query.strip()
    if len(query) < 2:
        raise HTTPException(422, "empty query")
    queued = time.monotonic()
    async with STATE_LOCK:
        if WAITING >= MAX_WAITING:
            STATS["queue_rejected"] += 1
            raise HTTPException(429, "browser search queue full")
        WAITING += 1
    try:
        await asyncio.wait_for(SEMAPHORE.acquire(), timeout=QUEUE_TIMEOUT)
    except TimeoutError:
        STATS["queue_timeout"] += 1
        raise HTTPException(429, "browser search queue timeout") from None
    finally:
        async with STATE_LOCK:
            WAITING -= 1
    async with STATE_LOCK:
        ACTIVE += 1
    try:
        result = await _race(app.state.browser, query, body.limit, body.engines)
        result["queue_s"] = round(time.monotonic() - queued - result["service_s"], 3)
        STATS["requests"] += 1
        if result["ok"]:
            STATS["success"] += 1
            STATS["winner_"+result["engine"]] += 1
        else:
            STATS["no_usable_engine"] += 1
        for attempt in result["attempts"]:
            if attempt.get("reason"):
                STATS["failure_"+str(attempt["reason"]).split(":",1)[0]] += 1
        LATENCIES.append(result["service_s"])
        if not result["ok"]:
            # Bounded diagnostics, deliberately excluding queries and page text.
            failures = [{"engine": a.get("engine"), "status": a.get("status"),
                         "reason": (a.get("reason") or "").split(":", 1)[0][:80],
                         "count": a.get("count", 0)} for a in result["attempts"]]
            RECENT_FAILURES.append({"observed_at": time.time(),
                                    "service_s": result["service_s"],
                                    "queue_s": result["queue_s"], "attempts": failures})
            raise HTTPException(503, detail={"reason":"no_usable_engine",
                                             "attempts":result["attempts"],
                                             "service_s":result["service_s"],
                                             "queue_s":result["queue_s"]})
        return result
    finally:
        async with STATE_LOCK:
            ACTIVE -= 1
        SEMAPHORE.release()


async def _checkpoint_snapshot(context, page, allowed_hosts):
    """Retry read-only capture when navigation detaches a frame; never repeat actions."""
    for attempt in range(3):
        try:
            url = page.url
            storage = await context.storage_state(indexed_db=True)
            sessions = {}
            for frame in page.frames:
                if not _host_allowed(frame.url, allowed_hosts):
                    continue
                snapshot = await frame.evaluate("""() => ({origin:location.origin,
                    values:Object.fromEntries(Object.entries(sessionStorage))})""")
                if _host_allowed(snapshot['origin'], allowed_hosts):
                    sessions[snapshot['origin']] = snapshot['values']
            if page.url != url:
                raise ValueError('checkpoint_navigation_changed')
            return {'url': url, 'storage': storage, 'session_storage': sessions}
        except Exception as exc:
            transient = any(message in str(exc).lower() for message in (
                'frame was detached', 'execution context was destroyed',
                'checkpoint_navigation_changed'))
            if not transient or attempt == 2:
                raise
            await asyncio.sleep(.1)


async def _download_file(download):
    """Local file of a finished download.

    A browser launched by an identity server (1.9.0) keeps downloads in that
    server's artifacts folder under DOWNLOAD_DIR (shared by group, so the
    size limit above still sees them grow); save_as copies the result here.
    """
    try:
        return await download.path()
    except Exception as exc:
        message = str(exc).lower()
        # Wording varies by Playwright version: "remote" or "connect()"/"save_as".
        if not any(word in message for word in ("remote", "connect()", "save_as")):
            raise
    local = DOWNLOAD_DIR / ("dl-" + secrets.token_hex(8))
    await download.save_as(local)
    return local


async def _download(page, target, timeout):
    async with DOWNLOAD_LOCK:
        async with page.expect_download(timeout=timeout) as event:
            await target.click(timeout=timeout)
        download = await event.value
        pending = asyncio.create_task(_download_file(download))
        try:
            while not pending.done():
                size = sum(path.stat().st_size for path in DOWNLOAD_DIR.rglob("*")
                           if path.is_file())
                if size > DOWNLOAD_LIMIT:
                    raise ValueError("download_too_large")
                await asyncio.wait({pending}, timeout=0.05)
            path = await pending
            if path.stat().st_size > DOWNLOAD_LIMIT:
                raise ValueError("download_too_large")
            blob = await asyncio.to_thread(path.read_bytes)
            if path.parent == DOWNLOAD_DIR and path.name.startswith("dl-"):
                path.unlink(missing_ok=True)  # our copy of a server-side download
            return {"filename": download.suggested_filename, "source_url": download.url,
                    "download_b64": base64.b64encode(blob).decode(), "size_bytes": len(blob)}
        finally:
            if not pending.done():
                await download.cancel()
                pending.cancel()
            with suppress(Exception):
                await download.delete()


async def _ready_tab(context, index, allowed_hosts, timeout_ms):
    """Wait for a new popup to navigate, but never accept an out-of-scope URL."""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        tabs = context.pages
        if index < len(tabs) and tabs[index].url not in {"", "about:blank"}:
            if not _host_allowed(tabs[index].url, allowed_hosts):
                raise ValueError("tab_missing_or_outside_allowed_hosts")
            return tabs[index]
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("tab_missing_or_outside_allowed_hosts")
        await asyncio.sleep(min(0.025, remaining))


async def _drive_screenshot(page, full_page, access_status, deadline):
    if access_status == "challenge":
        # Challenge documents can commit before the visible interstitial paints.
        # Reserve time for the capture even when the page stays blank.
        paint_budget = min(2.0, (deadline - time.monotonic()) / 2)
        if paint_budget > 0:
            with suppress(Exception):
                await asyncio.wait_for(page.wait_for_function(
                    """() => performance.getEntriesByName(
                      'first-contentful-paint', 'paint').length > 0""",
                    polling=50, timeout=max(1, int(paint_budget * 1000)),
                ), timeout=paint_budget)
    return await asyncio.wait_for(
        page.screenshot(full_page=full_page), timeout=max(0, deadline - time.monotonic()))


async def _drive(state: dict, body: DriveRequest) -> dict:
    """Run a bounded sequence against an ephemeral or named persistent page.

    Every step is wrapped: its outcome is recorded whether it succeeds or
    throws, and the run stops at the first failure rather than pushing on with
    a page that is no longer in the state the caller assumed.
    """
    started = time.monotonic()
    deadline = started + body.timeout_ms / 1000.0
    results: list[dict] = []
    page = state["page"]
    events = state["events"]
    for items in events.values():
        items.clear()
    state["navigation_policy_blocked"] = False

    scope = page

    def locator(step):
        return scope.locator(step.selector).nth(step.index)

    async def _run(action: str, coro_factory) -> dict:
        step = {"action": action, "ok": False, "reason": None,
                "elapsed_ms": 0, "data": None}
        t = time.monotonic()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            step["reason"] = "run_deadline_exceeded"
            step["elapsed_ms"] = 0
            return step
        try:
            step["data"] = await asyncio.wait_for(coro_factory(), timeout=remaining)
            step["ok"] = True
        except asyncio.TimeoutError:
            step["reason"] = "run_deadline_exceeded"
        except asyncio.CancelledError:
            step["reason"] = "cancelled"
            raise
        except DriveActionFailure as exc:
            step["reason"] = str(exc)
            step["diagnostics"] = exc.diagnostics
        except Exception as exc:
            step["reason"] = type(exc).__name__ + ": " + str(exc)[:160]
        step["elapsed_ms"] = int((time.monotonic() - t) * 1000)
        return step

    async def navigate(url: str, timeout: int):
        return await _navigate(state, body, url, timeout, deadline)

    async def diagnosed_failure(action: str, target, exc: Exception, stage: str):
        diagnostics = await _locator_diagnostics(page, target)
        if diagnostics.get("count"):
            diagnostics["timeout_stage"] = stage
        browser_error = str(exc)
        diagnostics["browser_error"] = browser_error[-1200:]
        reason = _actionability_reason(diagnostics, browser_error)
        if type(exc).__name__ == "TimeoutError":
            prefix = "%s_actionability_timeout" % action
        else:
            prefix = "%s_failed" % action
        raise DriveActionFailure(prefix + ":" + reason, diagnostics) from exc

    if body.url:
        results.append(await _run("goto", lambda: navigate(
            body.url, min(30000, body.timeout_ms))))

    for s in body.steps:
        if results and not results[-1]["ok"]:
            break
        action = s.action.lower()
        scope = page
        if s.frame:
            async def resolve_frame(s=s):
                element = await page.locator(s.frame).element_handle(timeout=s.ms or 8000)
                frame = await element.content_frame() if element else None
                if not frame or not _host_allowed(frame.url, state["allowed_hosts"]):
                    raise ValueError("frame_missing_or_outside_allowed_hosts")
                return frame
            frame_result = await _run("frame", resolve_frame)
            if not frame_result["ok"]:
                frame_result["data"] = None
                results.append(frame_result)
                break
            scope = frame_result["data"]
        read_metadata = {}
        if action == "goto":
            async def call(s=s, scope=scope):
                # `ms` on a goto step is a NAVIGATION TIMEOUT, but its field
                # default is 1000ms - a value that makes sense for click and
                # wait, not for loading a page. Honouring the default meant any
                # goto that did not set ms explicitly died after one second:
                # "Page.goto: Timeout 1000ms exceeded" on example.com.
                # Only honour ms when the caller actually sent it; otherwise use
                # the request's own timeout_ms, which callers already set.
                budget = (min(30000, s.ms) if "ms" in s.model_fields_set
                          else min(30000, body.timeout_ms))
                return await navigate(s.url, budget)
        elif action == "click":
            async def call(s=s, scope=scope):
                target = locator(s)
                try:
                    # A popup can leave this headed tab in the background. Activate it
                    # before waiting for stable animation frames during actionability.
                    await page.bring_to_front()
                    await _act_allowing_navigation(
                        page, lambda: target.click(timeout=s.ms or 8000),
                        min(30000, body.timeout_ms))
                except Exception as exc:
                    await diagnosed_failure("click", target, exc, "actionability")
                return True
        elif action == "download":
            async def call(s=s, scope=scope):
                return await _download(page, locator(s), s.ms or 20000)
        elif action == "fill":
            async def call(s=s, scope=scope):
                target = locator(s)
                await target.fill(s.value, timeout=s.ms or 8000)
                await target.dispatch_event("change")
                return True
        elif action == "type":
            async def call(s=s, scope=scope):
                await locator(s).press_sequentially(s.value, delay=s.delay_ms,
                                                    timeout=s.ms or 8000)
                return True
        elif action == "press":
            async def call(s=s, scope=scope):
                target = locator(s) if s.selector else scope.locator("body")
                return await _act_allowing_navigation(
                    page, lambda: target.press(s.value or "Enter", timeout=s.ms or 8000),
                    min(30000, body.timeout_ms))
        elif action == "select":
            async def call(s=s, scope=scope):
                return await locator(s).select_option(s.value, timeout=s.ms or 8000)
        elif action == "check":
            async def call(s=s, scope=scope):
                await locator(s).check(timeout=s.ms or 8000)
                return True
        elif action == "uncheck":
            async def call(s=s, scope=scope):
                await locator(s).uncheck(timeout=s.ms or 8000)
                return True
        elif action == "hover":
            async def call(s=s, scope=scope):
                await locator(s).hover(timeout=s.ms or 8000)
                return True
        elif action == "wait":
            async def call(s=s, scope=scope):
                await asyncio.sleep(min(s.ms, 30000) / 1000.0)
                return True
        elif action == "read_state":
            async def call(scope=scope):
                return await scope.evaluate("""() => {
                  const visible = e => !!(e && e.getClientRects().length);
                  let main = ['main','article','[role="main"]'].find(s =>
                    document.querySelectorAll(s).length === 1 &&
                      visible(document.querySelector(s)));
                  const root = document.scrollingElement;
                  return {ready_state:document.readyState, main_selector:main || 'body',
                    expandable_details:[...document.querySelectorAll(
                      'details:not([open]) > summary')]
                      .filter(visible).length,
                    loading:!!document.querySelector('[aria-busy="true"]'),
                    scroll_remaining:root ? Math.max(0, root.scrollHeight-innerHeight-scrollY) : 0};
                }""")
        elif action == "settle":
            async def call(scope=scope, s=s):
                # Bounded readiness for application pages: wait until the
                # page's requests go quiet or its text stops changing (at most
                # `ms`, see settle_quiet), then scroll to the end until a round
                # adds no text (at most `limit` rounds). A Bluesky profile arrives
                # after first paint; an infinite list loads one batch per scroll.
                # Budgeted against the run deadline: settling must never turn
                # a readable page into run_deadline_exceeded. Keep 2 s for the
                # steps that follow (the capture itself).
                started = time.monotonic()
                quiet = min(max(1, s.ms), (deadline - started - 2) * 1000)
                settled = await settle_quiet(scope, quiet / 1000)
                rounds = 0
                probe = """() => {
                  const body = (document.body && document.body.innerText) || '';
                  const articles = document.querySelectorAll('article');
                  const main = articles.length === 1 ? (articles[0].innerText || '').length : 0;
                  return {height: document.documentElement.scrollHeight, text: body.length,
                          article_share: body.length ? main / body.length : 0};
                }"""
                start = await scope.evaluate(probe)
                before = start
                # A single dominant <article> is a document, not a feed; and an
                # endless feed stops after SETTLE_MAX_ADDED_CHARS of new text.
                for _ in range(s.limit if start.get("article_share", 0) < 0.6 else 0):
                    if time.monotonic() + 0.6 + 2 > deadline:
                        break
                    await scope.evaluate(
                        "window.scrollTo(0, document.documentElement.scrollHeight)")
                    await asyncio.sleep(0.6)
                    after = await scope.evaluate(probe)
                    rounds += 1
                    if not scroll_grew(before, after):
                        break
                    if after.get("text", 0) - start.get("text", 0) >= SETTLE_MAX_ADDED_CHARS:
                        break
                    before = after
                return {"scroll_rounds": rounds, "settled": settled,
                        "elapsed_ms": round((time.monotonic() - started) * 1000)}
        elif action == "scroll":
            async def call(scope=scope, s=s):
                if s.value not in {"", "down", "up"}:
                    raise ValueError("scroll value must be down or up")
                amount = -650 if s.value == "up" else 650
                return await scope.evaluate("""dy => {
                    scrollBy(0,dy); return {scroll_y:scrollY};
                }""", amount)
        elif action == "expand_details":
            async def call(scope=scope, s=s):
                expanded = 0
                for summary in await scope.locator('details:not([open]) > summary').all():
                    if expanded >= min(s.limit, 2):
                        break
                    if (await summary.is_visible() and not await summary.locator(
                            'a,button,input,select,textarea').count()):
                        await summary.click(timeout=min(s.ms or 1500, 3000))
                        expanded += 1
                return {"expanded": expanded}
        elif action == "wait_for":
            async def call(s=s, scope=scope):
                state_name = s.value or "visible"
                if state_name not in ("attached", "detached", "visible", "hidden"):
                    raise ValueError(
                        "wait_for value must be attached, detached, visible, or hidden"
                    )
                await scope.wait_for_selector(s.selector, state=state_name,
                                             timeout=s.ms or 8000)
                return True
        elif action == "text":
            async def call(s=s, scope=scope, read_metadata=read_metadata):
                target = locator(s) if s.selector else scope.locator("body")
                text = await target.inner_text(timeout=s.ms or 8000)
                cap = s.max_chars or 16000
                read_metadata.update(content_chars=len(text), truncated=len(text) > cap)
                return text[:cap]
        elif action == "html":
            async def call(s=s, scope=scope, read_metadata=read_metadata):
                target = locator(s) if s.selector else scope.locator("html")
                try:
                    text = await target.evaluate("el => el.outerHTML")
                    cap = s.max_chars or 20000
                    read_metadata.update(content_chars=len(text), truncated=len(text) > cap)
                    read_metadata["document_ready_state"] = await page.evaluate(
                        "document.readyState")
                    # The HTTP status of the document actually read. After a
                    # challenge the vendor reloads the page itself, so the
                    # goto status is the challenge's, not the page's (1.10.0:
                    # a Stack Overflow 404 behind Cloudflare read as ok).
                    read_metadata["document_status"] = await page.evaluate(
                        "(performance.getEntriesByType('navigation')[0] || {})"
                        ".responseStatus || 0")
                    return text[:cap]
                except Exception as exc:
                    await diagnosed_failure("html", target, exc, "dom_read")
        elif action == "attr":
            async def call(s=s, scope=scope):
                if not s.name:
                    raise ValueError("attr requires name")
                return await locator(s).get_attribute(s.name, timeout=s.ms or 8000)
        elif action == "count":
            async def call(s=s, scope=scope):
                return await scope.locator(s.selector).count()
        elif action == "snapshot":
            async def call(s=s, scope=scope):
                try:
                    cap = 3 if (urlparse(page.url).hostname or "").endswith("bing.com") else 10
                    return await _snapshot(scope, s.selector, min(s.limit, cap))
                except Exception as exc:
                    target = (
                        scope.locator(s.selector).first
                        if s.selector else scope.locator("body")
                    )
                    await diagnosed_failure("snapshot", target, exc, "dom_snapshot")
        elif action == "checkpoint":
            async def call():
                if not body.session:
                    raise ValueError("checkpoint_requires_named_session")
                _save_checkpoint(body.session, {
                    **await _checkpoint_snapshot(state['context'], page, state['allowed_hosts']),
                    "allowed_hosts": state["allowed_hosts"],
                    "public_only": state.get("public_only", False),
                    "history": list(state.get("history", [])),
                    "sequence": state.get("sequence", 0),
                    "expires": time.time() + 86400})
                return {"saved": True, "retention_seconds": 86400,
                        "includes": ["cookies", "local_storage", "session_storage", "indexed_db"],
                        "excludes": ["live_dom", "other_tabs"]}
        elif action == "network":
            async def call(s=s, scope=scope):
                responses = [r for r in state.get("responses", [])
                             if _host_allowed(r["response"].url, state["allowed_hosts"])
                             and (not s.value or s.value in r["response"].url)]
                listing = [{"index": i, "response_id": entry["response_id"],
                            "url": entry["response"].url, "status": entry["response"].status,
                            "content_type": entry["response"].headers.get("content-type", "")}
                           for i, entry in enumerate(responses)]
                if s.name != "body":
                    return {"responses": listing[-s.limit:], "captured": len(responses)}
                index = s.index
                if s.selector:
                    index = next((i for i, r in enumerate(responses)
                                  if r["response_id"] == s.selector), -1)
                if index < 0 or index >= len(responses):
                    raise ValueError("network_response_missing; list responses first")
                response = responses[index]["response"]
                size = response.headers.get("content-length", "")
                if size.isdigit() and int(size) > 2_000_000:
                    raise ValueError("network_body_over_2MB")
                raw_body = await response.body()
                if len(raw_body) > 2_000_000:
                    raise ValueError("network_body_over_2MB")
                media_type = response.headers.get("content-type", "").lower()
                if not any(t in media_type for t in ("json", "text/", "xml", "javascript")):
                    raise ValueError("network_body_not_text; use download for binary files")
                text = raw_body.decode("utf-8", errors="replace")
                cap = s.max_chars or 16000
                return {**listing[index], "content": text[:cap],
                        "truncated": len(text) > cap, "content_chars": len(text)}
        elif action == "tabs":
            async def call():
                return {"tabs": [{"index": i, "url": tab.url, "active": tab == page,
                                  "allowed": _host_allowed(tab.url, state["allowed_hosts"])}
                                 for i, tab in enumerate(state["context"].pages)]}
        elif action == "switch_tab":
            async def call(s=s):
                nonlocal page, scope
                page = await _ready_tab(state["context"], s.index, state["allowed_hosts"],
                                        s.ms or 8000)
                await page.bring_to_front()
                scope = page
                state["page"] = page
                return {"index": s.index, "url": page.url}
        elif action == "history":
            async def call(s=s, scope=scope):
                return {"steps": list(state.get("history", []))[-s.limit:],
                        "retention": "last_200_steps; checkpoint_saves_history",
                        "replays_actions": False}
        elif action == "url":
            async def call():
                return page.url
        elif action == "title":
            call = page.title
        else:
            results.append({"action": action, "ok": False, "reason": "unknown_action",
                            "elapsed_ms": 0, "data": None})
            break
        results.append(await _run(action, call))
        results[-1].update(read_metadata)
        # No values, headers, response bodies or selectors in the audit trail.
        state.setdefault("history", deque(maxlen=200)).append({
            "sequence": state.get("sequence", 0) + 1, "action": action,
            "ok": results[-1]["ok"], "elapsed_ms": results[-1]["elapsed_ms"],
            "timestamp": time.time(), "frame": bool(s.frame)})
        state["sequence"] = state.get("sequence", 0) + 1
        if results[-1]["ok"] and state["allowed_hosts"]:
            if page.url != "about:blank" and not _host_allowed(page.url, state["allowed_hosts"]):
                results[-1].update(ok=False, reason="navigation_outside_allowed_hosts")

    access = await _inspect_access(page)
    if state.get('navigation_policy_blocked'):
        access.update(status='blocked', reason='adblock_blocked')
    matches = await _canary_matches(page, events, body.canaries)
    ok = bool(results) and all(r["ok"] for r in results)
    out = {
        "ok": ok,
        "access": access,
        "navigation_recovery": state.get("navigation_recovery"),
        "steps": results,
        "final": {"url": page.url, "title": await page.title()},
        "session": {"id": body.session or None, "persistent": bool(body.session),
                    "closed": False, "ttl_seconds": DRIVE_SESSION_TTL if body.session else 0,
                    "allowed_hosts": state["allowed_hosts"],
                    "restored_from_checkpoint": state.get("restored", False),
                    "indexeddb_restore_attempts": state.get("indexeddb_restore_attempts", 0)},
        "canary_matches": matches,
        "service_s": round(time.monotonic() - started, 3),
    }
    context = state["context"]
    context_blocks = getattr(context, '_dethrottled_adblock_events', ())
    out["adblock"] = {**adblock.FILTER.status(), "blocked": [
        {k:v for k,v in event.items() if k != 'at'}
        for event in context_blocks
        if event['at'] >= started]}
    if body.include_events:
        out["events"] = _events_since_start(events)
        gate = getattr(context, "_dnb_drive_gate", None)
        out["events"]["network_policy_blocks"] = [
            {"domain": event["domain"], "reason": event["reason"]}
            for event in (gate.events if gate is not None else context_blocks)
            if event["at"] >= started and event.get("kind") == "navigation_policy"
        ]
    mode = _screenshot_mode(body.screenshot)
    failed_access = access["status"] in {"challenge", "http_error", "blocked"}
    capture = (mode == "always" or (mode == "failure" and (not ok or failed_access))
               or (mode == "canary" and matches))
    if capture:
        try:
            png = await _drive_screenshot(page, body.screenshot_full_page,
                                          access["status"], deadline)
            out["screenshot_b64"] = base64.b64encode(png).decode()
        except Exception as exc:
            out["screenshot_error"] = type(exc).__name__ + ": " + str(exc)[:120]
    state["last_used"] = time.monotonic()
    return out


STATE_DIR = Path(os.getenv("DETHROTTLED_BROWSER_STATE_DIR", "/tmp/dethrottled-browser-state"))
OPERATION_TTL = 86400


def _checkpoint_path(session):
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    return STATE_DIR / (hashlib.sha256(session.encode()).hexdigest() + ".json")


def _save_checkpoint(session, value):
    path = _checkpoint_path(session)
    for old in STATE_DIR.glob("*.json"):
        try:
            if json.loads(old.read_text()).get("expires", 0) <= time.time():
                old.unlink(missing_ok=True)
        except (OSError, ValueError):
            continue
    if not path.exists() and len(list(STATE_DIR.glob("*.json"))) >= 128:
        raise ValueError("checkpoint_capacity_reached; close unused sessions")
    encoded = json.dumps(value)
    if len(encoded) > 2_000_000:
        raise ValueError("checkpoint_too_large")
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(encoded)
    temporary.replace(path)


def _load_checkpoint(session):
    path = _checkpoint_path(session)
    try:
        value = json.loads(path.read_text())
        if value["expires"] > time.time():
            return value
        path.unlink(missing_ok=True)
    except (OSError, ValueError, KeyError):
        pass
    return None


def _operation_db():
    import sqlite3
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(STATE_DIR / "operations.sqlite")
    db.execute("CREATE TABLE IF NOT EXISTS operations (key TEXT PRIMARY KEY, value TEXT)")
    return db


def _persist_operation(key, value):
    from contextlib import closing
    with closing(_operation_db()) as db, db:
        db.execute("INSERT OR REPLACE INTO operations VALUES (?,?)",
                   (json.dumps(key), json.dumps(value)))
        db.execute("DELETE FROM operations WHERE CAST(json_extract(value, '$.created') "
                   "AS REAL) < ?", (time.time() - OPERATION_TTL,))


def _load_operations():
    db = _operation_db()
    try:
        records = {}
        for key, raw in db.execute("SELECT key,value FROM operations"):
            value = json.loads(raw)
            if value["created"] < time.time() - OPERATION_TTL:
                db.execute("DELETE FROM operations WHERE key=?", (key,))
                continue
            if value["state"] == "running":
                value["state"] = "outcome_unknown"
            records[tuple(json.loads(key))] = value
        db.commit()
        return records
    finally:
        db.close()


DRIVE_OPERATIONS = _load_operations()


def _operation_fingerprint(body, *, normalize=True):
    payload = body.model_dump(exclude={"operation_id"})
    if normalize:
        if payload.get("navigation_wait") == "domcontentloaded":
            payload.pop("navigation_wait", None)
        # Adding an optional selector must not invalidate pre-upgrade retry IDs.
        for step in payload.get("steps", []):
            if not step.get("frame"):
                step.pop("frame", None)
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _operation_lookup(body):
    if not body.operation_id:
        return None
    key = (body.session, body.operation_id)
    fingerprint = _operation_fingerprint(body)
    previous = DRIVE_OPERATIONS.get(key)
    if previous is None:
        return None
    if previous["fingerprint"] not in {fingerprint, _operation_fingerprint(body, normalize=False)}:
        raise HTTPException(409, "operation_id_payload_conflict")
    if previous["state"] != "completed":
        raise HTTPException(409, "operation_" + previous["state"] + "_inspect_session")
    return {**previous["result"], "operation_replayed": True}


@app.post("/drive")
async def drive(body: DriveRequest):
    if body.operation_id and not body.session:
        raise HTTPException(422, "operation_id requires an explicit named session")
    replay = _operation_lookup(body)
    if replay is not None:
        return replay
    if not body.url and not body.steps and not (body.session and body.close_session):
        raise HTTPException(422, "nothing to do: supply url and/or steps")
    if any(not h or len(h) > 253 or "/" in h or ":" in h for h in body.allowed_hosts):
        raise HTTPException(422, "allowed_hosts entries must be hostnames or *.hostnames")
    if any(not c or len(c) > 200 for c in body.canaries):
        raise HTTPException(422, "canaries must contain 1-200 characters")
    unknown = sorted({s.action.lower() for s in body.steps
                      if s.action.lower() not in DRIVE_ACTIONS})
    if unknown:
        # Refuse before a browser is borrowed. A typo'd action is a caller
        # error, and the honest place to say so is here, not after spinning up
        # a page and reporting a failure deep in the sequence.
        raise HTTPException(422, "unknown action(s): %s; supported: %s"
                            % (", ".join(unknown), ", ".join(DRIVE_ACTIONS)))
    try:
        await asyncio.wait_for(DRIVE_SEMAPHORE.acquire(), timeout=DRIVE_QUEUE_TIMEOUT)
    except TimeoutError:
        STATS["drive_queue_timeout"] += 1
        raise HTTPException(429, "drive queue timeout") from None
    try:
        if body.session and body.close_session and not body.url and not body.steps:
            closed = await _drop_drive_session(body.session)
            _checkpoint_path(body.session).unlink(missing_ok=True)
            return {"ok": True, "steps": [], "session": {"id": body.session,
                    "persistent": True, "closed": closed}, "canary_matches": [],
                    "service_s": 0.0}
        state, ephemeral = await _get_drive_state(app.state.browser, body)
        try:
            async with state["lock"]:
                replay = _operation_lookup(body)
                if replay is not None:
                    return replay
                if body.operation_id:
                    cutoff = time.time() - OPERATION_TTL
                    for key, operation in list(DRIVE_OPERATIONS.items()):
                        if operation["created"] < cutoff and operation["state"] != "running":
                            DRIVE_OPERATIONS.pop(key, None)
                    if len(DRIVE_OPERATIONS) >= 256:
                        raise HTTPException(429, "operation_journal_full")
                    key = (body.session, body.operation_id)
                    fingerprint = _operation_fingerprint(body)
                    DRIVE_OPERATIONS[key] = {"fingerprint": fingerprint, "state": "running",
                                             "created": time.time()}
                    _persist_operation(key, DRIVE_OPERATIONS[key])
                try:
                    result = await _drive(state, body)
                except BaseException:
                    if body.operation_id:
                        DRIVE_OPERATIONS[key]["state"] = "outcome_unknown"
                        _persist_operation(key, DRIVE_OPERATIONS[key])
                    raise
                if body.close_session and body.session:
                    await _drop_drive_session(body.session, expected=state)
                    result["session"]["closed"] = True
                    _checkpoint_path(body.session).unlink(missing_ok=True)
                elif body.park_session and body.session:
                    result["session"]["parked"] = await _drop_drive_session(
                        body.session, expected=state)
                if body.operation_id:
                    result.update(operation_id=body.operation_id, operation_replayed=False)
                    if len(json.dumps(result)) > 1_000_000:
                        DRIVE_OPERATIONS[key].update(state="completed_evidence_unavailable")
                    else:
                        DRIVE_OPERATIONS[key].update(state="completed", result=result)
                    _persist_operation(key, DRIVE_OPERATIONS[key])
        finally:
            if ephemeral:
                await _close_drive_state(state)
        STATS["drive_requests"] += 1
        if result.get("ok"):
            STATS["drive_success"] += 1
        return result
    finally:
        DRIVE_SEMAPHORE.release()
