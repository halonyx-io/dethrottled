"""Content fidelity and bounded page diagnostics, independent of transport."""

from __future__ import annotations

import codecs
import hashlib
import json
import re
import urllib.parse
from urllib.parse import urljoin, urlsplit


def assess_content(text: str, html: str = "", *, structured: bool = False) -> dict:
    """Report suspect UI text without rewriting evidence or claiming semantic quality.

    Offsets refer to the full retained extraction, before focus or response clipping.
    Ordinary mentions and quoted examples are insufficient: require a leading error
    instruction or a small, explicitly marked UI container in the source HTML.
    """
    spans = []
    patterns = (
        ("application_error", r"something went wrong[.!]?\s+"
         r"(?:wait a moment and try again|please try again(?: later)?)[.!]?"),
        ("access_wall", r"access (?:to this page has been )?denied(?:[.!]|$)"),
        ("verification", r"verification required[.!]?\s+"
         r"please wait while we verify your request[.!]*"),
        ("temporary_failure", r"a temporary problem occurred[.!]\s+refresh this page[.!]?"),
        ("localized_retry", r"une erreur est survenue[.!]\s+veuillez réessayer[.!]?"),
        ("interaction_wall", r"click (?:the )?button below to (?:continue|verify)[.!]?"),
    )

    def add(start, end, kind, signal):
        if any(start < s["end"] and end > s["start"] for s in spans):
            return
        if len(spans) < 16:
            spans.append(dict(start=start, end=end, quote=text[start:end], kind=kind,
                              signal=signal, offset_in="full_extraction"))

    quoted_messages = []
    if html and not structured:
        try:
            from selectolax.lexbor import LexborHTMLParser
            quoted_messages = [" ".join(n.text(separator=" ", strip=True).split()).casefold()
                               for n in LexborHTMLParser(html).css("pre,code,blockquote")[:64]]
        except (ImportError, ValueError, TypeError):
            pass
    if not structured:
        for kind, pattern in patterns:
            match = re.match(r"\s*(" + pattern + r")(?=\s|$)", text, re.I)
            if match and not any(" ".join(match[1].split()).casefold() in q
                                 for q in quoted_messages):
                add(match.start(1), match.end(1), kind, "leading_error_instruction")
        if html:
            try:
                from selectolax.lexbor import LexborHTMLParser
                tree = LexborHTMLParser(html)
                for node in tree.css('[role="alert"], [role="status"], [aria-live], '
                                     '.error, .error-message, .alert, #error, #px-captcha')[:64]:
                    parent, quoted = node, False
                    while parent is not None:
                        if parent.tag in {"pre", "code", "blockquote", "script", "template"}:
                            quoted = True
                            break
                        parent = parent.parent
                    message = node.text(separator=" ", strip=True)
                    if quoted or not message or len(message) > 500:
                        continue
                    if not any(re.fullmatch(pattern, message, re.I) for _, pattern in patterns):
                        continue
                    expression = r"\s+".join(re.escape(w) for w in message.split())
                    for match in re.finditer(expression, text, re.I):
                        add(match.start(), match.end(), "error_banner", "source_ui_container")
            except (ImportError, ValueError, TypeError):
                pass
    spans.sort(key=lambda s: s["start"])
    suspected = sum(s["end"] - s["start"] for s in spans)
    return dict(revision=1, text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                # What the numbers below cover. Structured documents (PDF,
                # Office, data) are not checked for website UI pollution, so
                # their zero inspected_chars means "not checked", not "clean".
                assessment_scope=("structured_document_not_assessed" if structured
                                  else "html_text"),
                pollution=("not_assessed" if structured else
                "suspected" if spans else "none_detected"),
                completeness="unknown", usable_content="unverified",
                inspected_chars=0 if structured else len(text),
                suspected_chars=suspected, unflagged_chars=len(text) - suspected,
                spans=spans)


def failed_row(url: str, exc: BaseException) -> dict:
    """A failed read that stopped on an internal error, shaped like any failed
    read (failure_kind, an explaining warning, the diagnostic fields), so a
    caller never meets a bare row. 1.9.9 did this for /fetch only."""
    name = type(exc).__name__
    return {"url": url, "content": "", "content_type": None, "quality": "failed",
            "failure_reason": "internal_error:" + name, "failure_kind": "internal_error",
            "warnings": ["internal_error: the read stopped on an internal error (%s), not "
                         "on anything the site did. Retry it; if it repeats, report it."
                         % name],
            "acquisition": {}, "acquisition_attempts": [], "browser_recovery": None,
            "render_browser": None, "page_type": "unreadable", "date_source": "none",
            "content_assessment": {"assessment_scope": "no_content",
                                   "usable_content": "none"}}


_LOGIN_PATH = re.compile(r"/(?:uas/|accounts/|auth/|account/|users?/)?"
                         r"(?:log[-_]?in|sign[-_]?in|login\.php)/?$", re.I)
_RETURN_PARAMS = {"next", "session_redirect", "return_to", "returnto", "returnurl", "return",
                  "redirect", "redirect_uri", "redirect_url", "continue", "from", "dest",
                  "destination"}
_PAYWALL_PHRASES = ("available to subscribers", "free trial to read", "subscribe to unlock",
                    "unlock this article", "subscribe to continue reading",
                    "subscribe to read the full", "this article is for subscribers",
                    "for subscribers only", "subscriber-only content")
# "This article is available only to subscribers." (Orlando Sentinel, rendered,
# 2026-12-20) and its usual variants.
_SUBSCRIBER_WALL = re.compile(
    r"\b(?:article|story|content|page) is (?:only )?(?:available|accessible) (?:only )?"
    r"(?:to|for) (?:paid |digital )?subscribers\b|\bsubscribe (?:now )?to keep reading\b",
    re.I)
_LD_JSON = re.compile(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", re.I | re.S)
# A publisher's own schema.org paywall flag with fewer words read than this is a
# teaser: the Orlando Sentinel and Denver Post served 128-167 words of subscriber
# articles this way (2026-12-20), while a complete 251-word AP story on another
# not-free site must pass.
TEASER_WORDS = 200


def declared_not_free(html: str) -> int | None:
    """The schema.org isAccessibleForFree=false flag publishers set on paywalled
    articles (Google's paywalled-content markup). Returns the declared wordCount
    (0 when absent), or None when the page does not declare itself not free."""
    if not html or "isAccessibleForFree" not in html:
        return None
    found = None
    for block in _LD_JSON.findall(html):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                if str(item.get("isAccessibleForFree", "")).strip().casefold() == "false":
                    try:
                        words = int(item.get("wordCount") or 0)
                    except (TypeError, ValueError):
                        words = 0
                    found = max(found or 0, words)
                stack.extend(v for v in item.values() if isinstance(v, (list, dict)))
    return found


def is_teaser(text: str, html: str) -> bool:
    """A page that declares itself not free, of which only a short part was read.
    A metered page that served its whole text passes: compare with the declared
    word count when there is one, otherwise with TEASER_WORDS."""
    declared = declared_not_free(html)
    if declared is None:
        return False
    words = len((text or "").split())
    return words < declared * 0.5 if declared else words < TEASER_WORDS


def _redirected_to_login(url: str) -> bool:
    """A read that ended on a login path carrying a return-to address: the page
    asked for was replaced by a sign-in form (LinkedIn's /uas/login?session_redirect=)."""
    if not url:
        return False
    parts = urllib.parse.urlsplit(url)
    if not _LOGIN_PATH.search(parts.path):
        return False
    params = {k.casefold() for k in urllib.parse.parse_qs(parts.query)}
    return bool(params & _RETURN_PARAMS)


def gate_kind(title: str, text: str, html: str = "", url: str = "") -> str:
    """Name an explicit login, paywall, access-denied or maintenance gate.

    A gate is different from an error banner: the page may contain paragraphs
    of real prose, but the requested content is still behind a wall. Require
    both a gate-like title and a visible gate signal so an ordinary article
    that merely links to a sign-in page is not downgraded. A read redirected to
    a login path with a return-to address is a login gate whatever the title.
    """
    title = " ".join((title or "").split()).casefold()
    if not title and html:
        match = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
        title = " ".join(match[1].split()).casefold() if match else ""
    visible = " ".join((text or "").split()).casefold()
    if _redirected_to_login(url):
        return "login"
    if (title.startswith(("sign in", "log in", "login"))
            and len(title) <= 60
            and any(marker in visible for marker in
                    ("password", "signed in", "sign in", "log in"))):
        return "login"
    if (("subscribe to continue" in title
         or any(phrase in visible for phrase in _PAYWALL_PHRASES)
         or _SUBSCRIBER_WALL.search(visible))
            and "subscrib" in visible):
        return "paywall"
    if is_teaser(text, html):
        return "paywall"
    if "access denied" in title or "403 forbidden" in title:
        return "access_denied"
    if (("service temporarily unavailable" in title or "maintenance" in title)
            and ("maintenance" in visible or "temporarily unavailable" in visible)):
        return "maintenance"
    return ""


_CJK_RANGES = (
    (0x3000, 0x303F), (0x3040, 0x30FF), (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF), (0xAC00, 0xD7A3), (0xF900, 0xFAFF), (0xFF00, 0xFFEF),
)


def estimate_tokens(text: str) -> int:
    """Approximate LLM tokens: CJK one per character, Latin about four per token."""
    if not text:
        return 0
    cjk = sum(1 for char in text if any(lo <= ord(char) <= hi for lo, hi in _CJK_RANGES))
    latin = len(text) - cjk
    return cjk + (max(1, latin // 4) if latin else 0)


def smart_truncate(text: str, max_chars: int) -> tuple[str, bool]:
    """Cut at a paragraph, sentence or word boundary within the character cap."""
    if max_chars <= 0:
        return "", bool(text)
    if len(text) <= max_chars:
        return text, False
    marker = " …"
    if max_chars <= len(marker):
        return text[:max_chars], True
    budget = max_chars - len(marker)
    head = text[:budget]
    floor = int(budget * 0.70)
    best = -1
    for separator in ("\n\n", "\n", ". ", "! ", "? ", "; ", ", ", " "):
        index = head.rfind(separator)
        if index >= floor and index + len(separator) > best:
            best = index + len(separator)
    if best <= 0:
        return head.rstrip() + marker, True
    return head[:best].rstrip() + marker, True


def annotate_content(row: dict, html: str = "", *, structured: bool = False) -> dict:
    """Attach diagnostics to canonical text; retain all existing evidence and warnings."""
    assessment = assess_content(row.get("text", ""), html, structured=structured)
    if row.get("extraction", {}).get("completeness", {}).get("status") == "suspected_incomplete":
        assessment["completeness"] = "suspected_incomplete"
    gate = "" if structured else gate_kind(row.get("title", ""), row.get("text", ""), html,
                                           row.get("final_url") or row.get("url") or "")
    if gate:
        assessment["gate"] = gate
        if row.get("quality") not in {"suspect", "failed"}:
            row["quality"] = "thin"
        # The page's structure can look whole while it is a wall; "complete"
        # beside gate_page:paywall told an agent two things.
        row["content_status"] = "gated"
        row["warnings"] = list(dict.fromkeys([*row.get("warnings", []),
            f"gate_page:{gate}; content_limited; inspect_source"]))
    row["content_assessment"] = assessment
    if assessment["pollution"] == "suspected":
        row["quality"] = "suspect"
        row["warnings"] = list(dict.fromkeys([*row.get("warnings", []),
            "suspected_error_banner; text_preserved; inspect_content_assessment_spans"]))
    return row


def decode_html(data: bytes, content_type: str = "") -> str:
    """Honor explicit declarations, not Requests' implicit Latin-1 default."""
    candidates = []
    for bom, encoding in ((codecs.BOM_UTF8, "utf-8-sig"),
                          (codecs.BOM_UTF16_LE, "utf-16"),
                          (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(bom):
            candidates.append(encoding)
    declared = re.search(r"charset\s*=\s*['\"]?([\w.-]+)", content_type, re.I)
    if declared:
        candidates.append(declared[1])
    meta = re.search(rb"<meta\b[^>]*charset\s*=\s*['\"]?([\w.-]+)",
                     data[:8192], re.I)
    if meta:
        candidates.append(meta[1].decode("ascii", errors="ignore"))
    candidates.append("utf-8")
    for encoding in candidates:
        try:
            return data.decode(encoding)
        except (UnicodeError, LookupError):
            continue
    try:
        from charset_normalizer import from_bytes
        best = from_bytes(data).best()
        if best is not None:
            return str(best)
    except ImportError:
        pass
    return data.decode("windows-1252", errors="replace")


def page_details(html: str, url: str) -> dict:
    """Expose assets and extraction limitations without fetching linked targets."""
    try:
        from selectolax.lexbor import LexborHTMLParser
        tree = LexborHTMLParser(html)
        alternatives = []
        for node in tree.css('link[rel="alternate"],link[rel="amphtml"]'):
            target = urljoin(url, node.attributes.get("href", ""))
            kind = node.attributes.get("type", "").split(";")[0].strip().lower()
            if (urlsplit(target).scheme in {"http", "https"} and target != url
                    and node.attributes.get("hreflang", "") in {"", "x-default"}
                    and (kind in {"text/markdown", "application/json", "application/rss+xml",
                                  "application/atom+xml"} or
                         node.attributes.get("rel") == "amphtml")):
                alternatives.append({"url": target, "type": kind,
                                     "relationship": node.attributes.get("rel")})
        canonical_node = tree.css_first('link[rel="canonical"]')
        canonical = (urljoin(url, canonical_node.attributes.get("href", ""))
                     if canonical_node else url)
        assets, seen = [], set()
        for tag, attribute in (("img", "src"), ("iframe", "src"), ("a", "href")):
            for node in tree.css(tag):
                target = urljoin(url, node.attributes.get(attribute, ""))
                if urlsplit(target).scheme not in {"http", "https"} or target in seen:
                    continue
                label = node.attributes.get("alt", "") or " ".join(node.text().split())[:200]
                if tag == "a" and not re.search(r"\.(pdf|xlsx?|docx?|png|jpe?g)(?:$|\?)",
                                                target, re.I):
                    continue
                if re.search(r"logo|favicon|tracking|banner|sprite|icon", target + label, re.I):
                    continue
                seen.add(target)
                assets.append({"url": target, "kind": {"img": "image", "iframe": "frame",
                                                        "a": "document"}[tag],
                               "label": label[:200]})
                if len(assets) >= 24:
                    break
        body = tree.body
        all_text = body.text(separator=" ", strip=True) if body else ""
        anchors = sum(len(n.text(strip=True)) for n in tree.css("a"))
        for node in tree.css("script,style,nav,header,footer,aside,form,noscript,svg"):
            node.decompose()
        explicit = tree.css_first("main,article,[role=main]")
        main = explicit or tree.body
        text = main.text(separator=" ", strip=True) if main else ""
        image_table = any(re.search(r"schedule|timetable|chart|infographic", a["url"] +
                                   a["label"], re.I) for a in assets if a["kind"] == "image")
        density = anchors / max(len(all_text), 1)
        if explicit is not None and text:
            # Judge the page's own main content, not its sidebar: MDN's status
            # pages wrap an 814-character article in thousands of navigation
            # links, and were rendered as "navigation only" (2.8 s, same
            # article back). An index page keeps its links inside <main> and
            # is still navigation (evaluations/speed-2026-12).
            density = (sum(len(n.text(strip=True)) for n in explicit.css("a"))
                       / max(len(text), 1))
        status = "complete"
        warnings = []
        if image_table and (len(text) < 1500 or density > 0.4):
            status = "image_content"
            warnings.append("Important information may be in images; "
                            "inspect assets before answering.")
        elif density > 0.65 and len(text) < 1500:
            status = "navigation_only"
            warnings.append("Extracted content may be navigation rather than "
                            "the requested information.")
        elif len(text) < 350:
            status = "short"
        return {"assets": assets[:24], "content_status": status, "warnings": warnings,
                "source_alternatives": alternatives[:8], "source_canonical": canonical}
    except (ImportError, ValueError, TypeError):
        return {"assets": [], "content_status": "unknown", "warnings": []}


def short_text(html: str) -> str:
    """A small valid document is not an empty article or a JavaScript shell."""
    try:
        from selectolax.lexbor import LexborHTMLParser
        tree = LexborHTMLParser(html)
        for node in tree.css("script,style,nav,header,footer,aside,form,noscript,svg"):
            node.decompose()
        return tree.body.text(separator=" ", strip=True) if tree.body else ""
    except (ImportError, ValueError):
        return ""


def constrained(query: str, row: dict) -> bool:
    """Apply site operators after every merge, including corpus/fallback sources."""
    host = (urlsplit(row.get("url", "")).hostname or "").lower().rstrip(".")
    sites = re.findall(r"(?<![\w-])(-?)site:([\w.-]+)", query, re.I)
    positive = [site.lower().rstrip(".") for minus, site in sites if not minus]
    negative = [site.lower().rstrip(".") for minus, site in sites if minus]

    def matches(site):
        return host == site or host.endswith("." + site)

    return bool(host) and (not positive or any(matches(s) for s in positive)) and not any(
        matches(s) for s in negative)


def passage_excerpt(text: str, question: str, budget: int) -> tuple[str, list[dict]]:
    """Rank complete windows before clipping; never clip away their query matches."""
    import math
    from collections import Counter

    from .research import _STOP, _WORDS, evidence_windows, word_window
    if len(text) <= budget:
        return text, evidence_windows(text, question)
    terms = {w.casefold() for w in _WORDS.findall(question)
             if len(w) > 2 and w.casefold() not in _STOP}
    # Room for the marks that say text was left out before and after.
    edges = len(LEAD) + len(TRAIL) if budget > 4 * (len(LEAD) + len(TRAIL)) else 0
    width = min(1000, budget - edges)
    candidates = []
    for at in range(0, len(text), max(100, width // 2)):
        start, end = word_window(text, at, at + width)
        raw = text[start:end]
        excerpt = raw.strip()
        matched = terms & {w.casefold() for w in _WORDS.findall(excerpt)}
        if matched:
            offset = start + len(raw) - len(raw.lstrip())
            counts = Counter(w.casefold() for w in _WORDS.findall(excerpt))
            candidates.append((offset, excerpt, matched, counts))
    if not candidates:
        return text[:budget], []
    frequency = Counter(term for _, _, matched, _ in candidates for term in matched)
    candidate_count = len(candidates)

    def score(candidate):
        return sum(math.log(1 + candidate_count / (1 + frequency[term]))
                   * (1 + math.log(1 + candidate[3][term]))
                   for term in candidate[2])
    candidates.sort(key=lambda c: (-score(c), c[0]))
    # Relevance decides WHICH windows are kept; they are returned in document
    # order, with each gap marked, so a reader quoting in sequence does not
    # misquote. Until 1.10 they were joined best-first, and a focused PDF read
    # began mid-page 3, then page 4, then page 1 (Nyx, 1.9.9). `rank` keeps the
    # best-first order in `evidence`.
    evidence, used = [], 0
    for offset, excerpt, matched, _ in candidates:
        if any(abs(offset - e["offset"]) < width for e in evidence):
            continue
        if used + len(excerpt) + (len(GAP) if evidence else 0) + edges > budget:
            continue
        used += len(excerpt) + (len(GAP) if evidence else 0)
        evidence.append({"offset": offset, "excerpt": excerpt, "rank": len(evidence) + 1,
                         "matched_terms": sorted(matched), "offset_in": "full_extraction"})
        if len(evidence) >= 4:
            break
    evidence.sort(key=lambda e: e["offset"])
    parts = []
    for index, item in enumerate(evidence):
        if index:
            previous = evidence[index - 1]
            between = text[previous["offset"] + len(previous["excerpt"]):item["offset"]]
            parts.append("\n\n" if not between.strip() else GAP)
        parts.append(item["excerpt"])
    if edges and evidence:
        # Say so when text was left out before the first window or after the last.
        if text[:evidence[0]["offset"]].strip():
            parts.insert(0, LEAD)
        last = evidence[-1]
        if text[last["offset"] + len(last["excerpt"]):].strip():
            parts.append(TRAIL)
    return "".join(parts), evidence


# Marks text left out between two focus windows, and before the first or after
# the last.
GAP = "\n\n[…]\n\n"
LEAD = "[…]\n\n"
TRAIL = "\n\n[…]"


# Routine metadata in a concise row collapses to its outcome; anything that marks
# a problem stays whole. A ten-source research bundle carried 47 KB of it, and
# Claude Code moves a tool result over about 45,000 characters out of the
# model's view (measured 2026-12-20).
_ROUTINE_ACQUISITION = {"extraction_limit", "ocr_mode", "ocr_allowed", "document_mode",
                        "format_worker_configured", "render_delay", "wait_for"}


def _lean(row: dict) -> None:
    ok = row.get("quality") == "ok"
    plan = row.get("read_plan")
    if isinstance(plan, dict) and not plan.get("decisions") and not plan.get("browser_session"):
        row["read_plan"] = {k: plan[k] for k in ("stop_reason", "final_gap") if plan.get(k)}
    workflow = row.get("workflow")
    # Only a plain success collapses: a wall or refusal explains itself in
    # `instruction`, often with no follow-up to offer.
    if (isinstance(workflow, dict) and not workflow.get("next_actions")
            and workflow.get("state") == "evidence_available"):
        row["workflow"] = {k: workflow[k] for k in ("state", "source_complete")
                           if workflow.get(k) is not None}
    assessment = row.get("content_assessment")
    if (isinstance(assessment, dict) and assessment.get("pollution") != "suspected"
            and not assessment.get("gate") and not assessment.get("spans")):
        row["content_assessment"] = {k: assessment[k] for k in (
            "pollution", "completeness", "usable_content") if k in assessment}
    acquisition = row.get("acquisition")
    if isinstance(acquisition, dict):
        row["acquisition"] = {k: v for k, v in acquisition.items()
                              if v not in (None, "", [], {}) and k not in _ROUTINE_ACQUISITION
                              and not (k in {"page_start", "row_start"} and v == 1)}
    attempts = row.get("acquisition_attempts")
    if ok and isinstance(attempts, list) and len(attempts) <= 1:
        row.pop("acquisition_attempts")
    for key in ("corpus_indexing", "page_metadata"):
        row.pop(key, None)
    if row.get("content"):
        row.pop("snippet", None)
    if (row.get("origin_response") or {}).get("status") == 200:
        row.pop("origin_response")
    for key in ("source_alternatives", "date_votes", "browser_recovery", "source_sha256"):
        if key in row and row[key] in (None, [], {}):
            row.pop(key)
    # Addresses that only repeat `url` (each research source carried four).
    for key in ("source_canonical", "final_url", "requested_url"):
        if key in row and row[key] == row.get("url"):
            row.pop(key)


def compact_row(row: dict) -> dict:
    """Opt-in removal of duplicate representations, retaining evidence text once."""
    row = dict(row)
    extraction = row.get("extraction")
    if isinstance(extraction, dict):
        extraction = dict(extraction)
        omitted = 0
        pages = extraction.get("pages")
        if isinstance(pages, list):
            # Native PDF blocks repeat the full document, regardless of max_chars.
            # Keep canonical metadata intact for detailed reads and retained evidence.
            compact_pages = []
            for page in pages:
                if isinstance(page, dict):
                    page = dict(page)
                    if isinstance(page.get("text_layer_blocks"), list):
                        blocks = page.pop("text_layer_blocks")
                        page["text_layer_block_count"] = len(blocks)
                        omitted += len(blocks)
                    # The same on every page: said once for the document.
                    if "layout_coordinate_space" in page:
                        extraction["layout_coordinate_space"] = page.pop(
                            "layout_coordinate_space")
                    if "layout_may_be_incomplete" in page:
                        extraction["layout_may_be_incomplete"] = bool(
                            extraction.get("layout_may_be_incomplete")
                            or page.pop("layout_may_be_incomplete"))
                    if page.get("cid_garbage") is False:
                        page.pop("cid_garbage")
                compact_pages.append(page)
            extraction["pages"] = compact_pages
        segments = extraction.get("segments")
        kept_segments = None
        if isinstance(segments, list) and segments:
            # Timed captions: keep the cues of the text this response returns,
            # so a quote keeps its timestamp. 1.13.0 sent every cue of a long
            # video (176 KB) beside a 3,000-character excerpt.
            returned = " ".join((row.get("content") or "").split())
            kept, cursor = [], 0
            for segment in segments:
                cue = " ".join(str(segment.get("text") or "").split()) if isinstance(
                    segment, dict) else ""
                at = returned.find(cue, cursor) if cue else -1
                # In order, and a short cue ("this") only right after the last
                # one: a word recurring later is not that cue.
                if at >= 0 and (at - cursor <= 300 or len(cue) >= 20):
                    # Text and start are what a quote cites; end_seconds stays
                    # in detailed (a long video's default read was 44.6 KB).
                    kept.append({"text": segment.get("text"),
                                 "start_seconds": segment.get("start_seconds")})
                    cursor = at + len(cue)
            kept_segments = len(segments) - len(kept)
            extraction["segments"] = kept
            extraction.setdefault("total_segments", len(segments))
        table_counts = {}
        tables = extraction.get("native_pdf_tables")
        if isinstance(tables, list):
            extraction["native_pdf_table_count"] = len(tables)
            extraction.pop("native_pdf_tables")
            if tables:
                table_counts["native_pdf_tables"] = len(tables)
        if omitted or table_counts or kept_segments:
            presentation = dict(extraction.get("presentation") or {})
            if omitted:
                presentation["omitted_text_layer_blocks"] = omitted
            if kept_segments:
                presentation["omitted_segments"] = kept_segments
            if table_counts:
                presentation["omitted_table_metadata"] = table_counts
            presentation["detail_available_with"] = {"response_format": "detailed"}
            presentation["source_extraction_unchanged"] = True
            extraction["presentation"] = presentation
        row["extraction"] = extraction
    assets = row.get("assets")
    if isinstance(assets, list) and assets:
        # Page assets are mostly avatars and icons (34 on one research source);
        # keep them only where the content is in images, and count the rest.
        keep = 5 if row.get("content_status") == "image_content" else 0
        if len(assets) > keep:
            row["assets"] = assets[:keep]
            row["assets_total"] = len(assets)
    _lean(row)
    if row.get("html") == row.get("content"):
        row.pop("html", None)
    if row.get("evidence"):
        evidence = []
        for item in row["evidence"]:
            item = dict(item)
            excerpt = item.get("excerpt", "")
            start = row.get("content", "").find(excerpt) if excerpt else -1
            if start >= 0:
                item.pop("excerpt", None)
                item.update(content_start=start, content_end=start + len(excerpt))
            evidence.append(item)
        row["evidence"] = evidence
    return row


def present_row(row: dict, response_format: str) -> dict:
    """Warn on large detailed text without serializing/copying the full payload."""
    row = dict(row)
    row["tokens_estimated"] = estimate_tokens(row.get("content", ""))
    if response_format == "concise":
        return compact_row(row)
    # Character count is a lower bound on JSON bytes, not a payload-size claim.
    # Count the known large representations; metadata can also contribute bytes.
    size = len(row.get("content") or "") + len(row.get("html") or "")
    for segment in (row.get("extraction") or {}).get("segments") or []:
        if isinstance(segment, dict):
            size += len(segment.get("text") or "") + 60
        if size >= 131072:
            break
    for page in (row.get("extraction") or {}).get("pages", []):
        if isinstance(page, dict):
            size += sum(len(block.get("text") or "")
                        for block in page.get("text_layer_blocks", [])
                        if isinstance(block, dict))
        if size >= 131072:
            break
    if size < 131072:
        return row
    warning = ("large_detailed_response; use response_format=concise to omit duplicate "
               "representations; use max_chars to reduce the text excerpt")
    return dict(row, warnings=list(dict.fromkeys([*row.get("warnings", []), warning])))
