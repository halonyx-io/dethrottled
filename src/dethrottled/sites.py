"""Per-site routes for the sites agents use most: where to start, and
official keyless APIs that read better than the page.

Measured on live 1.8.10, 16 Nov 2026, one
representative page per site through the full ladder, every result checked by
hand; the 1.12.0 readers were measured on live 1.11.4, 20 Dec 2026. Two
things live here, and only here, so every site-specific choice is in one
reviewable table:

PINS     the step that read the site, tried first. The rest of the ladder
         still follows in its normal order if it fails, so a pin can only cost
         one attempt, never a read. Sites read by plain HTTP need no pin.
READERS  official, keyless APIs for sites whose pages are walled or slow:
         Stack Exchange (Cloudflare wall, 15 s then failure), PubMed
         (bot-check page, 5 s via the browser), GitHub repositories, files,
         issues and pull requests (3.8 to 5.9 s via the renderer, mostly
         menus), npm (Cloudflare wall), ScienceDirect (Cloudflare wall;
         Crossref metadata and abstract), ResearchGate (Cloudflare wall;
         OpenAlex metadata and abstract), Bluesky posts (8.5 s via the
         renderer), Mastodon posts on any server, Truth Social posts (the
         same API; 4.7 s via the renderer), crates.io (4.3 s, mostly menus),
         GitLab projects and files (4.5 s), Bitbucket (5.3 s), Gists (failed),
         RubyGems (4.6 s), Internet Archive items (22 s, thin; full OCR text
         for books), bioRxiv and medRxiv (8 s, mostly menus), Semantic Scholar
         (9.7 s), Open Library (22 s, thin) and Reddit threads (their public
         JSON). A reader that fails or hits its
         quota hands over to the normal ladder; the attempt is recorded as
         `api:<name>`. A reader the endpoint refuses (401, 403, 429) rests on
         that host for a while, and so does one that cannot be reached, so a
         network the endpoint blocks pays for one failed call, not one per
         read. On 20 Dec 2026 Reddit and Truth Social refused, Open Library
         refused connections and Semantic Scholar's shared keyless pool was
         busy, from two unrelated networks; they stay, for networks and days
         they answer.

Measured and left to the ladder, because plain HTTP already reads them well
in 30 to 1,700 ms: arXiv, PyPI, Wikipedia, Wikidata, Docker Hub, Hugging Face,
Hacker News, dev.to, docs.rs, pkg.go.dev, Packagist, NuGet, Codeberg, Lobsters
and PubMed Central. Not here: X (its oEmbed endpoint now answers 402 Payment
Required), Threads, Instagram, TikTok and Product Hunt (no keyless API).

Not here on purpose: anything that defeats a site's bot protection. Reuters,
Indeed, G2, WSJ, Yelp, TripAdvisor, Bloomberg, eBay, EUR-Lex and Google
(search and Scholar) stay honest, reported failures.
"""
from __future__ import annotations

import html
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlparse

from . import netfilter as requests

# The same identity as page reads, so DETHROTTLED_USER_AGENT covers the
# official APIs too (1.11.1: this was a fixed string naming the project's
# GitHub organisation, which the operator's setting never replaced).
from .fetch import USER_AGENT

PINS = {
    # TLS first: plain HTTP was challenged or silent for 3 s first.
    "cloudflare.com": "tls", "openai.com": "tls", "medium.com": "tls",
    "www.microsoft.com": "tls", "sec.gov": "tls",
    # Renderer first: plain HTTP returned an app shell or a refusal.
    "developers.cloudflare.com": "render", "docs.docker.com": "render",
    "imdb.com": "render", "commission.europa.eu": "render", "crunchbase.com": "render",
    "instagram.com": "render", "x.com": "render", "reddit.com": "render",
    "learn.microsoft.com": "render", "github.com": "render",
    "pubmed.ncbi.nlm.nih.gov": "render",
    # Real browser first: every cheaper step refused (HTTP 202) or came back empty.
    "booking.com": "headed",
}

TIMEOUT = 8


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().rstrip(".")


def _match(host: str, table: dict):
    """Most specific entry for host (exact, then parent domains)."""
    parts = host.split(".")
    for index in range(len(parts) - 1):
        candidate = ".".join(parts[index:])
        if candidate in table:
            return table[candidate]
        if index == 0 and candidate.startswith("www.") and candidate[4:] in table:
            return table[candidate[4:]]
    return None


def pinned_step(url: str) -> str | None:
    return _match(_host(url), PINS)


def _get(url, **kwargs):
    headers = {"User-Agent": USER_AGENT, **kwargs.pop("headers", {})}
    return requests.get(url, timeout=kwargs.pop("timeout", TIMEOUT), headers=headers, **kwargs)


def _text_from_html(fragment: str) -> str:
    """Keep code blocks and paragraphs readable; drop the rest of the markup."""
    fragment = fragment or ""
    fragment = re.sub(r"(?is)<pre[^>]*>(.*?)</pre>",
                      lambda m: "\n```\n" + re.sub(r"<[^>]+>", "", m.group(1)) + "\n```\n",
                      fragment)
    fragment = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</blockquote>", "\n", fragment)
    fragment = re.sub(r"(?i)<li[^>]*>", "- ", fragment)
    fragment = re.sub(r"<[^>]+>", "", fragment)
    fragment = html.unescape(fragment)
    return re.sub(r"\n{3,}", "\n\n", fragment).strip()


def _iso(epoch) -> str:
    try:
        return datetime.fromtimestamp(int(epoch), timezone.utc).date().isoformat()
    except (TypeError, ValueError, OSError):
        return ""


def _result(text, *, title, source, method, published="", partial=False, warnings=(),
            license=""):
    extraction = {"method": "api:" + method, "api_source": source}
    if partial:
        extraction.update(partial=True, partial_reason="publisher_page_unavailable")
    if license:
        extraction["license"] = license
    # structured: an API answer is complete as returned (never "thin"), keeps its
    # line breaks (code), and is not scanned as a web page for block markers.
    return {"text": text, "title": title, "extractor": "api:" + method, "structured": True,
            "content_type": "html", "extraction": extraction,
            "page_metadata": {"published": published} if published else {},
            "content_status": "partial" if partial else "complete",
            "source_partial": partial, "warnings": list(warnings)}


class Unavailable(Exception):
    """The API could not serve this; the normal ladder takes over."""


# ── Resting a refused endpoint ──────────────────────────────────────────────
# Keyed by reader and host. Holds hosts only, in memory, never paths.
REST_SECONDS = 900
_rested: dict[str, float] = {}
_rest_lock = threading.Lock()


def _resting(key: str) -> bool:
    with _rest_lock:
        return time.time() < _rested.get(key, 0.0)


def _check(key: str, response, missing: str = ""):
    """Raise Unavailable for a refusal, resting the endpoint first.

    missing names what a 404 means when the API's answer is authoritative
    (the public page is a 404 too): `<reader>_<missing>_not_found` ends the
    read in fetch.py instead of sending the browser to learn the same thing.
    """
    if missing and response.status_code == 404:
        raise Unavailable("%s_%s_not_found" % (key.split(":")[0], missing))
    if response.status_code in (401, 403, 429):
        after = response.headers.get("Retry-After", "")
        seconds = float(after) if after.isdigit() else REST_SECONDS
        with _rest_lock:
            _rested[key] = time.time() + min(seconds, 3600)
        raise Unavailable("%s_refused_http_%d" % (key.split(":")[0], response.status_code))
    if response.status_code != 200:
        raise Unavailable("%s_http_%d" % (key.split(":")[0], response.status_code))
    return response


def _json(key, url, missing="", **kwargs):
    response = _check(key, _get(url, **kwargs), missing)
    try:
        return response.json()
    except ValueError as exc:
        raise Unavailable(key.split(":")[0] + "_not_json") from exc


# ── Stack Exchange ──────────────────────────────────────────────────────────
# Keyless: 300 requests a day per IP, two per question read.
_SE_SITES = {"stackoverflow.com": "stackoverflow", "superuser.com": "superuser",
             "serverfault.com": "serverfault", "askubuntu.com": "askubuntu",
             "mathoverflow.net": "mathoverflow.net", "stackapps.com": "stackapps"}
_SE_PATH = re.compile(r"^/(?:questions|q|a)/(\d+)")
_se_backoff_until = 0.0
_se_lock = threading.Lock()


def _se_site(host):
    host = host.removeprefix("www.")
    if host in _SE_SITES:
        return _SE_SITES[host]
    if host.endswith(".stackexchange.com") and host.count(".") == 2:
        return host.split(".")[0]
    return None


def _se_call(path, site):
    global _se_backoff_until
    with _se_lock:
        if time.time() < _se_backoff_until:
            raise Unavailable("stackexchange_backoff")
    response = _get("https://api.stackexchange.com/2.3" + path,
                    params={"site": site, "filter": "withbody"})
    try:
        data = response.json()  # errors are JSON too, with error_name
    except ValueError:
        data = {}
    if response.status_code != 200 or "error_id" in data:
        raise Unavailable("stackexchange_%s" % (data.get("error_name") or response.status_code))
    with _se_lock:
        if data.get("backoff"):
            _se_backoff_until = time.time() + float(data["backoff"])
        if int(data.get("quota_remaining", 1)) <= 0:
            _se_backoff_until = time.time() + 3600
    return data


def read_stackexchange(url):
    parsed = urlparse(url)
    site, match = _se_site(_host(url)), _SE_PATH.match(parsed.path)
    if not site or not match:
        return None
    number = match.group(1)
    if int(number) > 2**31 - 1:
        # Post ids are 32-bit: the API rejects a larger one as bad_parameter
        # and the public page is a 404 (1.11, the 404 measurement's
        # questions/99999999999 spent 8 to 15 s in the browser to learn that).
        raise Unavailable("stackexchange_%s_not_found"
                          % ("answer" if parsed.path.startswith("/a/") else "question"))
    if parsed.path.startswith("/a/"):
        answer = _se_call("/answers/%s" % number, site).get("items") or []
        if not answer:
            raise Unavailable("stackexchange_answer_not_found")
        number = str(answer[0]["question_id"])
    question = (_se_call("/questions/%s" % number, site).get("items") or [None])[0]
    if not question:
        raise Unavailable("stackexchange_question_not_found")
    answers = _se_call("/questions/%s/answers" % number + "?sort=votes&order=desc&pagesize=5",
                       site).get("items") or []
    title = html.unescape(question.get("title", ""))
    owner = (question.get("owner") or {}).get("display_name", "unknown")
    parts = ["# " + title,
             "Question, score %s, asked %s by %s. Tags: %s" % (
                 question.get("score"), _iso(question.get("creation_date")), html.unescape(owner),
                 ", ".join(question.get("tags", []))),
             _text_from_html(question.get("body", ""))]
    for index, answer in enumerate(answers, 1):
        author = (answer.get("owner") or {}).get("display_name", "unknown")
        parts += ["## Answer %d%s, score %s, by %s, %s" % (
                      index, " (accepted)" if answer.get("is_accepted") else "",
                      answer.get("score"), html.unescape(author),
                      _iso(answer.get("creation_date"))),
                  _text_from_html(answer.get("body", ""))]
    total = question.get("answer_count", len(answers))
    if total > len(answers):
        parts.append("(%d of %d answers shown, highest score first.)" % (len(answers), total))
    parts.append("Source: %s. Content by its authors, licensed CC BY-SA."
                 % question.get("link", url))
    return _result("\n\n".join(parts), title=title, source="api.stackexchange.com",
                   method="stackexchange", published=_iso(question.get("creation_date")),
                   license="CC BY-SA")


# ── PubMed (NCBI E-utilities) ───────────────────────────────────────────────
# Keyless: three requests a second per IP.
_PUBMED = re.compile(r"^/(\d+)/?$")
_ncbi_lock = threading.Lock()
_ncbi_next = 0.0


def _ncbi(path, params):
    global _ncbi_next
    with _ncbi_lock:
        delay = _ncbi_next - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        _ncbi_next = time.monotonic() + 0.34
    response = _get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/" + path,
                    params={**params, "tool": "dethrottled"})
    if response.status_code != 200:
        raise Unavailable("ncbi_http_%d" % response.status_code)
    return response


def read_pubmed(url):
    if _host(url) != "pubmed.ncbi.nlm.nih.gov":
        return None
    match = _PUBMED.match(urlparse(url).path)
    if not match:
        return None
    pmid = match.group(1)
    text = _ncbi("efetch.fcgi", {"db": "pubmed", "id": pmid, "rettype": "abstract",
                                 "retmode": "text"}).text.strip()
    if len(text) < 80:
        raise Unavailable("ncbi_empty")
    summary = _ncbi("esummary.fcgi", {"db": "pubmed", "id": pmid, "retmode": "json"}).json()
    record = (summary.get("result") or {}).get(pmid) or {}
    title = record.get("title", "")
    published = ""
    for key in ("sortpubdate", "epubdate", "pubdate"):
        found = re.match(r"(\d{4})/(\d{2})/(\d{2})", record.get(key) or "")
        if found:
            published = "-".join(found.groups())
            break
    return _result(text + "\n\nSource: PubMed %s (NCBI E-utilities)." % pmid, title=title,
                   source="eutils.ncbi.nlm.nih.gov", method="pubmed", published=published)


# ── GitHub ──────────────────────────────────────────────────────────────────
# README and files from raw.githubusercontent.com (no quota); repository details
# from the keyless REST API (60 requests an hour per IP), skipped when exhausted.
_GH_RESERVED = {"about", "orgs", "settings", "marketplace", "topics", "search", "login",
                "explore", "features", "pricing", "sponsors", "collections", "trending",
                "notifications", "issues", "pulls", "enterprise", "apps", "site"}
_GH_TEXT = re.compile(r"\.(?:md|markdown|rst|txt|py|js|ts|tsx|jsx|go|rs|java|kt|c|h|cpp|hpp|cs|"
                      r"rb|php|sh|bash|zsh|yml|yaml|toml|ini|cfg|json|xml|html|css|scss|sql|"
                      r"swift|m|scala|lua|r|pl|dockerfile|gitignore|env|lock)$", re.I)
_gh_api_until = 0.0


def _github_details(owner, repo):
    global _gh_api_until
    if time.time() < _gh_api_until:
        return {}
    response = _get("https://api.github.com/repos/%s/%s" % (owner, repo),
                    headers={"Accept": "application/vnd.github+json"})
    if response.status_code in (403, 429):
        reset = response.headers.get("X-RateLimit-Reset")
        _gh_api_until = float(reset) if reset and reset.isdigit() else time.time() + 900
        return {}
    if response.status_code == 404:
        raise Unavailable("github_repo_not_found")
    return response.json() if response.status_code == 200 else {}


def read_github(url):
    if _host(url) not in {"github.com", "www.github.com"}:
        return None
    segments = [unquote(part) for part in urlparse(url).path.split("/") if part]
    if len(segments) < 2 or segments[0].lower() in _GH_RESERVED:
        return None
    owner, repo = segments[0], segments[1].removesuffix(".git")
    if len(segments) >= 5 and segments[2] == "blob" and _GH_TEXT.search(segments[-1]):
        raw = "https://raw.githubusercontent.com/%s/%s/%s" % (
            owner, repo, "/".join(quote(part) for part in segments[3:]))
        response = _get(raw)
        if response.status_code != 200 or not response.text.strip():
            raise Unavailable("github_raw_http_%d" % response.status_code)
        name = "/".join(segments[4:])
        return _result("# %s/%s: %s\n\n%s\n\nSource: %s" % (owner, repo, name, response.text, raw),
                       title="%s/%s: %s" % (owner, repo, name),
                       source="raw.githubusercontent.com", method="github")
    if len(segments) == 4 and segments[2] in ("issues", "pull") and segments[3].isdigit():
        return _github_issue(owner, repo, segments[3], url)
    if len(segments) != 2:
        return None  # trees, wikis, discussions: the page itself
    details = _github_details(owner, repo)
    readme = ""
    for name in ("README.md", "readme.md", "README.rst", "README", "Readme.md", "README.txt"):
        response = _get("https://raw.githubusercontent.com/%s/%s/HEAD/%s" % (owner, repo, name))
        if response.status_code == 200 and response.text.strip():
            readme = response.text
            break
    if not readme and not details:
        raise Unavailable("github_no_readme")
    lines = ["# %s/%s" % (owner, repo)]
    if details:
        if details.get("description"):
            lines.append(details["description"])
        facts = ["Stars %s" % details.get("stargazers_count"),
                 "forks %s" % details.get("forks_count"),
                 "language %s" % details.get("language"),
                 "licence %s" % ((details.get("license") or {}).get("spdx_id") or "none"),
                 "updated %s" % (details.get("pushed_at") or "")[:10]]
        lines.append(" · ".join(facts))
        if details.get("topics"):
            lines.append("Topics: " + ", ".join(details["topics"]))
        if details.get("homepage"):
            lines.append("Homepage: " + details["homepage"])
        if details.get("archived"):
            lines.append("This repository is archived.")
    warnings = [] if details else ["github_api_quota_exhausted; repository details omitted"]
    lines += ["", "README:", readme or "(no README found)"]
    return _result("\n".join(lines), title="%s/%s" % (owner, repo),
                   source="api.github.com" if details else "raw.githubusercontent.com",
                   method="github", published=(details.get("pushed_at") or "")[:10],
                   warnings=warnings)


def _github_api(path, missing=""):
    global _gh_api_until
    if time.time() < _gh_api_until:
        raise Unavailable("github_api_quota_exhausted")
    response = _get("https://api.github.com" + path,
                    headers={"Accept": "application/vnd.github.full+json"})
    if response.status_code in (403, 429):
        reset = response.headers.get("X-RateLimit-Reset")
        _gh_api_until = float(reset) if reset and reset.isdigit() else time.time() + 900
        raise Unavailable("github_api_quota_exhausted")
    if missing and response.status_code == 404:
        raise Unavailable("github_%s_not_found" % missing)
    if response.status_code != 200:
        raise Unavailable("github_http_%d" % response.status_code)
    return response.json()


def _github_body(item):
    return (item.get("body") or "").strip() or _text_from_html(item.get("body_html", ""))


def _github_issue(owner, repo, number, url):
    """An issue or pull request with its conversation: two calls of the 60 an hour."""
    issue = _github_api("/repos/%s/%s/issues/%s" % (owner, repo, number), missing="issue")
    kind = "Pull request" if issue.get("pull_request") else "Issue"
    total = int(issue.get("comments") or 0)
    comments = (_github_api("/repos/%s/%s/issues/%s/comments?per_page=100"
                            % (owner, repo, number)) if total else [])
    state = issue.get("state", "")
    if (issue.get("pull_request") or {}).get("merged_at"):
        state = "merged"
    labels = ", ".join(label.get("name", "") for label in issue.get("labels") or [])
    title = "%s/%s#%s: %s" % (owner, repo, number, issue.get("title", ""))
    parts = ["# " + title,
             "%s, %s, opened %s by %s%s" % (kind, state, (issue.get("created_at") or "")[:10],
                                           (issue.get("user") or {}).get("login", "unknown"),
                                           ". Labels: " + labels if labels else ""),
             _github_body(issue) or "(no description)"]
    for comment in comments:
        parts += ["## %s, %s" % ((comment.get("user") or {}).get("login", "unknown"),
                                 (comment.get("created_at") or "")[:10]),
                  _github_body(comment)]
    if total > len(comments):
        parts.append("(%d of %d comments shown, oldest first.)" % (len(comments), total))
    if issue.get("pull_request"):
        parts.append("Code review comments and the diff are on the page itself.")
    parts.append("Source: %s" % url)
    return _result("\n\n".join(parts), title=title, source="api.github.com", method="github",
                   published=(issue.get("created_at") or "")[:10])


# ── GitLab ──────────────────────────────────────────────────────────────────
# Projects and files. Issue comments need a sign-in on GitLab's API, so issues
# and merge requests stay with the page, which shows the conversation.
_GL_RESERVED = {"explore", "users", "help", "dashboard", "search", "groups", "admin", "api"}


def _gitlab_shape(url):
    segments = [part for part in urlparse(url).path.split("/") if part]
    if len(segments) < 2 or segments[0].lower() in _GL_RESERVED:
        return None
    if "-" in segments:
        cut = segments.index("-")
        rest = segments[cut + 1:]
        if len(rest) >= 3 and rest[0] == "blob" and _GH_TEXT.search(rest[-1]):
            return segments[:cut], rest[1], rest[2:]
        return None
    return segments, None, None


def read_gitlab(url):
    if _host(url) != "gitlab.com":
        return None
    shape = _gitlab_shape(url)
    if not shape:
        return None
    project, ref, path = shape
    name = "/".join(project)
    key = "gitlab:gitlab.com"
    if path:
        raw = "https://gitlab.com/%s/-/raw/%s/%s" % (name, quote(ref), "/".join(
            quote(part) for part in path))
        text = _check(key, _get(raw)).text
        if not text.strip():
            raise Unavailable("gitlab_empty_file")
        file = "/".join(path)
        return _result("# %s: %s\n\n%s\n\nSource: %s" % (name, file, text, raw),
                       title="%s: %s" % (name, file), source="gitlab.com", method="gitlab")
    details = _json(key, "https://gitlab.com/api/v4/projects/" + quote(name, safe=""),
                    missing="repo")
    readme = ""
    if details.get("readme_url"):
        raw = details["readme_url"].replace("/-/blob/", "/-/raw/", 1)
        got = _get(raw)
        if got.status_code == 200:
            readme = got.text
    lines = ["# " + details.get("path_with_namespace", name)]
    if details.get("description"):
        lines.append(details["description"])
    lines.append(" · ".join(["Stars %s" % details.get("star_count"),
                             "forks %s" % details.get("forks_count"),
                             "updated %s" % (details.get("last_activity_at") or "")[:10]]))
    if details.get("topics"):
        lines.append("Topics: " + ", ".join(details["topics"]))
    if details.get("archived"):
        lines.append("This project is archived.")
    lines += ["", "README:", readme or "(no README found)"]
    return _result("\n".join(lines), title=details.get("path_with_namespace", name),
                   source="gitlab.com/api/v4", method="gitlab",
                   published=(details.get("last_activity_at") or "")[:10])


# ── npm ─────────────────────────────────────────────────────────────────────
_NPM = re.compile(r"^/package/((?:@[^/]+/)?[^/]+)")


def read_npm(url):
    if _host(url).removeprefix("www.") != "npmjs.com":
        return None
    match = _NPM.match(urlparse(url).path)
    if not match:
        return None
    name = unquote(match.group(1))
    response = _get("https://registry.npmjs.org/%s/latest" % name.replace("/", "%2F", 1)
                    if name.startswith("@") else "https://registry.npmjs.org/%s/latest" % name)
    if response.status_code != 200:
        raise Unavailable("npm_http_%d" % response.status_code)
    meta = response.json()
    version = meta.get("version", "latest")
    readme = ""
    for file in ("README.md", "readme.md", "Readme.md", "README"):
        got = _get("https://cdn.jsdelivr.net/npm/%s@%s/%s" % (name, version, file))
        if got.status_code == 200 and got.text.strip():
            readme = got.text
            break
    repository = meta.get("repository")
    repository = repository.get("url") if isinstance(repository, dict) else repository
    lines = ["# %s %s" % (name, version), meta.get("description") or "",
             "Licence %s · %d dependencies" % (meta.get("license") or "none",
                                                 len(meta.get("dependencies") or {})),
             "Install: npm install %s" % name]
    if meta.get("homepage"):
        lines.append("Homepage: " + meta["homepage"])
    if repository:
        lines.append("Repository: " + str(repository))
    if meta.get("keywords"):
        lines.append("Keywords: " + ", ".join(meta["keywords"][:20]))
    lines += ["", "README:", readme or "(no README published)"]
    return _result("\n".join(lines), title="%s %s" % (name, version),
                   source="registry.npmjs.org", method="npm")


# ── Papers behind walls: open metadata and abstract ─────────────────────────
_PII = re.compile(r"/pii/([A-Z0-9]+)", re.I)
_RG = re.compile(r"^/publication/\d+_(.+)$")
PARTIAL_NOTE = ("publisher_page_unavailable; metadata_and_abstract_from_open_scholarly_"
                "records; read the open-access copy for full text")


def _crossref_text(item):
    title = " ".join(item.get("title") or [])
    authors = ", ".join(" ".join(filter(None, (a.get("given"), a.get("family"))))
                        for a in (item.get("author") or [])[:20])
    issued = "-".join(str(p) for p in ((item.get("issued") or {}).get("date-parts") or [[]])[0])
    abstract = _text_from_html(item.get("abstract", ""))
    lines = ["# " + title, "Authors: " + authors,
             "Published: %s in %s" % (issued, " ".join(item.get("container-title") or [])),
             "DOI: https://doi.org/" + item.get("DOI", "")]
    lines += ["", "Abstract:", abstract or "(no abstract deposited with Crossref)"]
    return title, "\n".join(lines), issued


def read_sciencedirect(url):
    if _host(url).removeprefix("www.") != "sciencedirect.com":
        return None
    match = _PII.search(urlparse(url).path)
    if not match:
        return None
    response = _get("https://api.crossref.org/works",
                    params={"filter": "alternative-id:" + match.group(1), "rows": 1}, timeout=12)
    items = ((response.json().get("message") or {}).get("items")
             if response.status_code == 200 else [])
    if not items:
        raise Unavailable("crossref_not_found")
    title, text, issued = _crossref_text(items[0])
    return _result(text + "\n\nSource: Crossref metadata for %s." % url, title=title,
                   source="api.crossref.org", method="crossref", partial=True,
                   published=issued if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", issued) else "",
                   warnings=[PARTIAL_NOTE])


def _openalex_abstract(index):
    if not index:
        return ""
    words = sorted((position, word) for word, places in index.items() for position in places)
    return " ".join(word for _, word in words)


def read_researchgate(url):
    if _host(url).removeprefix("www.") != "researchgate.net":
        return None
    match = _RG.match(urlparse(url).path)
    if not match:
        return None
    wanted = unquote(match.group(1)).replace("_", " ").strip()
    response = _get("https://api.openalex.org/works",
                    params={"filter": "title.search:" + wanted, "per-page": 5}, timeout=12)
    if response.status_code != 200:
        raise Unavailable("openalex_http_%d" % response.status_code)
    def norm(value):
        return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()
    work = next((w for w in response.json().get("results") or []
                 if norm(w.get("display_name")) == norm(wanted)), None)
    if not work:
        raise Unavailable("openalex_no_exact_title")
    authors = ", ".join((a.get("author") or {}).get("display_name", "")
                        for a in (work.get("authorships") or [])[:20])
    oa = (work.get("best_oa_location") or {}).get("landing_page_url") or ""
    lines = ["# " + work.get("display_name", ""), "Authors: " + authors,
             "Published: %s" % work.get("publication_date", ""),
             "DOI: %s" % (work.get("doi") or "none")]
    if oa:
        lines.append("Open-access copy: " + oa)
    lines += ["", "Abstract:", _openalex_abstract(work.get("abstract_inverted_index"))
              or "(no abstract in OpenAlex)"]
    return _result("\n".join(lines) + "\n\nSource: OpenAlex record for %s." % url,
                   title=work.get("display_name", ""), source="api.openalex.org",
                   method="openalex", partial=True, published=work.get("publication_date", ""),
                   warnings=[PARTIAL_NOTE])


# ── crates.io ───────────────────────────────────────────────────────────────
# Its data access policy asks for at most one request a second.
_CRATE = re.compile(r"^/crates/([A-Za-z0-9_-]+)(?:/([^/]+))?/?$")
_crates_lock = threading.Lock()
_crates_next = 0.0


def _crates(url):
    global _crates_next
    with _crates_lock:
        delay = _crates_next - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        _crates_next = time.monotonic() + 1.0
    return _json("crates:crates.io", url, missing="package")


def read_crates(url):
    if _host(url).removeprefix("www.") != "crates.io":
        return None
    match = _CRATE.match(urlparse(url).path)
    if not match:
        return None
    name, wanted = match.groups()
    data = _crates("https://crates.io/api/v1/crates/%s?include=default_version" % name)
    crate = data.get("crate") or {}
    version = wanted or crate.get("default_version") or crate.get("max_stable_version") or ""
    details = next((v for v in data.get("versions") or [] if v.get("num") == version), {})
    readme = ""
    if version:
        got = _get("https://static.crates.io/readmes/%s/%s-%s.html" % (name, name, version))
        if got.status_code == 200:
            readme = _text_from_html(got.text)
    lines = ["# %s %s" % (crate.get("name", name), version), crate.get("description") or "",
             " · ".join(filter(None, [
                 "Licence %s" % (details.get("license") or "unknown"),
                 "%s downloads" % crate.get("downloads"),
                 "updated %s" % (crate.get("updated_at") or "")[:10]])),
             "Install: cargo add %s" % name]
    for label, key in (("Documentation", "documentation"), ("Repository", "repository"),
                       ("Homepage", "homepage")):
        if crate.get(key):
            lines.append("%s: %s" % (label, crate[key]))
    if crate.get("keywords"):
        lines.append("Keywords: " + ", ".join(crate["keywords"]))
    lines += ["", "README:", readme or "(no README published)"]
    return _result("\n".join(lines), title="%s %s" % (name, version), source="crates.io/api/v1",
                   method="crates", published=(details.get("created_at") or "")[:10])


# ── Bluesky ─────────────────────────────────────────────────────────────────
# The public AppView: keyless, the same data bsky.app shows signed out.
_BSKY = re.compile(r"^/profile/([^/]+)/post/([A-Za-z0-9]+)/?$")


def _bsky_post(post):
    author = post.get("author") or {}
    record = post.get("record") or {}
    who = author.get("displayName") or author.get("handle", "")
    head = "%s (@%s), %s" % (who, author.get("handle", ""), (record.get("createdAt") or "")[:10])
    lines = [head, record.get("text", "")]
    embed = post.get("embed") or {}
    for image in embed.get("images") or (embed.get("media") or {}).get("images") or []:
        if image.get("alt"):
            lines.append("[Image: %s]" % image["alt"])
    external = embed.get("external") or (embed.get("media") or {}).get("external") or {}
    if external.get("uri"):
        lines.append("[Link: %s %s]" % (external.get("title", ""), external["uri"]))
    quoted = embed.get("record") or {}
    quoted = quoted.get("record", quoted)
    if quoted.get("value", {}).get("text"):
        lines.append("[Quoting @%s: %s]" % ((quoted.get("author") or {}).get("handle", ""),
                                           quoted["value"]["text"]))
    lines.append("%s likes, %s reposts, %s replies" % (
        post.get("likeCount", 0), post.get("repostCount", 0), post.get("replyCount", 0)))
    return "\n".join(line for line in lines if line)


def read_bluesky(url):
    if _host(url) not in {"bsky.app", "www.bsky.app"}:
        return None
    match = _BSKY.match(urlparse(url).path)
    if not match:
        return None
    actor, rkey = match.groups()
    response = _get("https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread",
                    params={"uri": "at://%s/app.bsky.feed.post/%s" % (actor, rkey),
                            "depth": 1, "parentHeight": 3})
    if response.status_code == 400:
        try:
            error = response.json().get("error")
        except ValueError:
            error = ""
        if error == "NotFound":
            raise Unavailable("bluesky_post_not_found")
    data = _check("bluesky:public.api.bsky.app", response).json()
    thread = data.get("thread") or {}
    if "post" not in thread:
        # notFoundPost is a deleted or never-existing post; blockedPost and
        # anything else may still show on the page, which then follows.
        raise Unavailable("bluesky_post_not_found" if thread.get("notFound")
                          else "bluesky_post_unavailable")
    parents, node = [], thread.get("parent")
    while node and "post" in node:
        parents.insert(0, node["post"])
        node = node.get("parent")
    post = thread["post"]
    author = post.get("author") or {}
    title = "Post by @%s" % author.get("handle", actor)
    parts = ["# " + title]
    if parents:
        parts += ["## In reply to"] + [_bsky_post(p) for p in parents] + ["## Post"]
    parts.append(_bsky_post(post))
    replies = [r["post"] for r in thread.get("replies") or [] if "post" in r]
    replies.sort(key=lambda p: p.get("likeCount", 0), reverse=True)
    if replies:
        parts.append("## Replies, most liked first")
        parts += [_bsky_post(p) for p in replies[:20]]
        if len(replies) > 20:
            parts.append("(20 of %d direct replies shown.)" % len(replies))
    parts.append("Source: %s" % url)
    return _result("\n\n".join(parts), title=title, source="public.api.bsky.app",
                   method="bluesky",
                   published=((post.get("record") or {}).get("createdAt") or "")[:10])


# ── Mastodon and Truth Social ───────────────────────────────────────────────
# Any Mastodon server answers /api/v1/statuses/<id> signed out unless its
# operator turned that off; Truth Social runs the same API.
_MASTODON = re.compile(r"^/(?:@[A-Za-z0-9_.]+(?:@[A-Za-z0-9.-]+)?(?:/posts)?"
                       r"|users/[A-Za-z0-9_.]+/statuses)/(\d{6,20})/?$")


def _toot(status):
    account = status.get("account") or {}
    head = "%s (@%s), %s" % (account.get("display_name") or account.get("username", ""),
                             account.get("acct", ""), (status.get("created_at") or "")[:10])
    lines = [head]
    if status.get("spoiler_text"):
        lines.append("[Content warning: %s]" % status["spoiler_text"])
    lines.append(_text_from_html(status.get("content", "")))
    for media in status.get("media_attachments") or []:
        if media.get("description"):
            lines.append("[%s: %s]" % (media.get("type", "media").title(), media["description"]))
    card = status.get("card") or {}
    if card.get("url"):
        lines.append("[Link: %s %s]" % (card.get("title", ""), card["url"]))
    lines.append("%s favourites, %s boosts, %s replies" % (
        status.get("favourites_count", 0), status.get("reblogs_count", 0),
        status.get("replies_count", 0)))
    return "\n".join(line for line in lines if line)


def read_mastodon(url):
    host = _host(url)
    match = _MASTODON.match(urlparse(url).path)
    if not host or not match:
        return None
    key = "mastodon:" + host
    if _resting(key):
        raise Unavailable("mastodon_resting")
    base = "https://%s/api/v1/statuses/%s" % (host, match.group(1))
    status = _json(key, base)
    if "content" not in status or "account" not in status:
        raise Unavailable("mastodon_not_a_status")
    if status.get("reblog"):
        status = status["reblog"]
    context = {}
    try:
        context = _json(key, base + "/context")
    except Unavailable:
        pass  # the post alone is still the post
    account = status.get("account") or {}
    title = "Post by @%s" % account.get("acct", "")
    parts = ["# " + title]
    ancestors = (context.get("ancestors") or [])[-3:]
    if ancestors:
        parts += ["## In reply to"] + [_toot(s) for s in ancestors] + ["## Post"]
    parts.append(_toot(status))
    replies = context.get("descendants") or []
    if replies:
        parts.append("## Replies")
        parts += [_toot(s) for s in replies[:30]]
        if len(replies) > 30:
            parts.append("(30 of %d replies shown.)" % len(replies))
    parts.append("Source: %s" % (status.get("url") or url))
    warnings = [] if context else ["replies_unavailable; the server returned the post only"]
    return _result("\n\n".join(parts), title=title, source=host + "/api/v1",
                   method="mastodon", published=(status.get("created_at") or "")[:10],
                   warnings=warnings)


# ── Reddit ──────────────────────────────────────────────────────────────────
# A thread's public JSON. Reddit refuses some networks; the page follows.
_REDDIT = re.compile(r"^(/r/[^/]+/comments/[a-z0-9]+)(?:/[^/]*)?/?$", re.I)


def _reddit_comments(children, depth, out, limit=60):
    for child in children:
        if len(out) >= limit or child.get("kind") != "t1":
            continue
        data = child.get("data") or {}
        out.append("%s%s, %s points: %s" % ("  " * depth, data.get("author", "[deleted]"),
                                            data.get("score", 0),
                                            (data.get("body") or "").strip()))
        replies = data.get("replies")
        if isinstance(replies, dict) and depth < 3:
            _reddit_comments((replies.get("data") or {}).get("children") or [], depth + 1, out,
                             limit)


def read_reddit(url):
    host = _host(url)
    if host.removeprefix("www.").removeprefix("old.") != "reddit.com":
        return None
    match = _REDDIT.match(urlparse(url).path)
    if not match:
        return None
    data = _json("reddit:reddit.com", "https://www.reddit.com%s.json" % match.group(1),
                 params={"raw_json": 1, "limit": 100, "sort": "top"})
    if not isinstance(data, list) or len(data) < 2:
        raise Unavailable("reddit_unexpected_shape")
    post = ((data[0].get("data") or {}).get("children") or [{}])[0].get("data") or {}
    if not post.get("title"):
        raise Unavailable("reddit_post_not_found")
    comments = []
    _reddit_comments((data[1].get("data") or {}).get("children") or [], 0, comments)
    title = post["title"]
    parts = ["# " + title,
             "r/%s, posted %s by u/%s, %s points, %s comments" % (
                 post.get("subreddit", ""), _iso(post.get("created_utc")),
                 post.get("author", "[deleted]"), post.get("score", 0),
                 post.get("num_comments", 0))]
    if post.get("selftext"):
        parts.append(post["selftext"])
    if post.get("url") and not post.get("is_self"):
        parts.append("Link: " + post["url"])
    if comments:
        parts += ["## Comments, top first", "\n\n".join(comments)]
        if post.get("num_comments", 0) > len(comments):
            parts.append("(%d of %s comments shown.)" % (len(comments), post["num_comments"]))
    parts.append("Source: https://www.reddit.com%s" % post.get("permalink", match.group(1)))
    return _result("\n\n".join(parts), title=title, source="reddit.com", method="reddit",
                   published=_iso(post.get("created_utc")))


# ── Gists ───────────────────────────────────────────────────────────────────
_GIST = re.compile(r"^/(?:[A-Za-z0-9-]+/)?([0-9a-f]{20,40})/?$")


def read_gist(url):
    if _host(url) != "gist.github.com":
        return None
    match = _GIST.match(urlparse(url).path)
    if not match:
        return None
    gist = _github_api("/gists/" + match.group(1), missing="item")
    owner = (gist.get("owner") or {}).get("login", "anonymous")
    title = gist.get("description") or "Gist by " + owner
    parts = ["# " + title, "Gist by %s, created %s, updated %s" % (
        owner, (gist.get("created_at") or "")[:10], (gist.get("updated_at") or "")[:10])]
    for name, file in (gist.get("files") or {}).items():
        content = file.get("content") or ""
        if file.get("truncated") and file.get("raw_url"):
            got = _get(file["raw_url"])
            if got.status_code == 200:
                content = got.text
        parts += ["## " + name, content]
    parts.append("Source: %s" % url)
    return _result("\n\n".join(parts), title=title, source="api.github.com", method="gist",
                   published=(gist.get("created_at") or "")[:10])


# ── Bitbucket ───────────────────────────────────────────────────────────────
_BB_RESERVED = {"account", "dashboard", "product", "repo", "site", "support", "blog", "socialauth"}


def _bitbucket_shape(url):
    segments = [part for part in urlparse(url).path.split("/") if part]
    return len(segments) == 2 and segments[0].lower() not in _BB_RESERVED


def read_bitbucket(url):
    if _host(url) not in {"bitbucket.org", "www.bitbucket.org"} or not _bitbucket_shape(url):
        return None
    workspace, repo = [unquote(part) for part in urlparse(url).path.split("/") if part]
    details = _json("bitbucket:bitbucket.org", "https://api.bitbucket.org/2.0/repositories/%s/%s"
                    % (quote(workspace), quote(repo)), missing="repo")
    readme = ""
    for name in ("README.md", "README.rst", "README", "readme.md", "README.txt"):
        got = _get("https://bitbucket.org/%s/%s/raw/HEAD/%s" % (quote(workspace), quote(repo),
                                                               name))
        if got.status_code == 200 and got.text.strip():
            readme = got.text
            break
    title = details.get("full_name") or "%s/%s" % (workspace, repo)
    lines = ["# " + title]
    if details.get("description"):
        lines.append(details["description"])
    facts = ["language %s" % (details.get("language") or "unknown"),
             "updated %s" % (details.get("updated_on") or "")[:10]]
    if details.get("website"):
        facts.append("website %s" % details["website"])
    lines += [" · ".join(facts), "", "README:", readme or "(no README found)"]
    return _result("\n".join(lines), title=title, source="api.bitbucket.org", method="bitbucket",
                   published=(details.get("updated_on") or "")[:10])


# ── RubyGems ────────────────────────────────────────────────────────────────
_GEM = re.compile(r"^/gems/([A-Za-z0-9_.-]+)(?:/versions/([^/]+))?/?$")


def read_rubygems(url):
    if _host(url).removeprefix("www.") != "rubygems.org":
        return None
    match = _GEM.match(urlparse(url).path)
    if not match:
        return None
    name, wanted = match.groups()
    key = "rubygems:rubygems.org"
    gem = _json(key, "https://rubygems.org/api/v1/gems/%s.json" % name, missing="package")
    if wanted and wanted != gem.get("version"):
        found = _json(key, "https://rubygems.org/api/v2/rubygems/%s/versions/%s.json"
                      % (name, wanted))
        gem = {**gem, **found, "version": wanted}
    version = gem.get("version", "")
    facts = ["Licence %s" % (", ".join(gem.get("licenses") or []) or "unknown"),
             "%s downloads" % gem.get("downloads")]
    if gem.get("authors"):
        facts.append("authors %s" % gem["authors"])
    lines = ["# %s %s" % (gem.get("name", name), version), gem.get("info") or "",
             " · ".join(facts), "Install: gem install %s" % name]
    for label, field in (("Homepage", "homepage_uri"), ("Source", "source_code_uri"),
                         ("Documentation", "documentation_uri"), ("Changelog", "changelog_uri")):
        if gem.get(field):
            lines.append("%s: %s" % (label, gem[field]))
    runtime = (gem.get("dependencies") or {}).get("runtime") or []
    if runtime:
        lines.append("Runtime dependencies: " + ", ".join(
            "%s %s" % (d.get("name"), d.get("requirements")) for d in runtime))
    return _result("\n".join(lines), title="%s %s" % (name, version),
                   source="rubygems.org/api", method="rubygems",
                   published=(gem.get("version_created_at") or gem.get("created_at") or "")[:10])


# ── Internet Archive ────────────────────────────────────────────────────────
# The metadata API, plus a text item's full OCR text when it has one.
_IA = re.compile(r"^/details/([A-Za-z0-9_.-]+)/?$")
IA_TEXT_MAX = 2_000_000


def _ia_field(value):
    if isinstance(value, list):
        return "; ".join(str(v) for v in value)
    return str(value or "")


def read_archive(url):
    if _host(url).removeprefix("www.") != "archive.org":
        return None
    match = _IA.match(urlparse(url).path)
    if not match:
        return None
    identifier = match.group(1)
    data = _json("archive:archive.org", "https://archive.org/metadata/" + identifier, timeout=15)
    meta = data.get("metadata") or {}
    if not meta:
        raise Unavailable("archive_item_not_found")  # {} is the API's "no such item"
    title = _ia_field(meta.get("title")) or identifier
    lines = ["# " + title]
    for label, field in (("Creator", "creator"), ("Date", "date"), ("Media type", "mediatype"),
                         ("Collection", "collection"), ("Subjects", "subject"),
                         ("Language", "language"), ("Licence", "licenseurl")):
        if meta.get(field):
            lines.append("%s: %s" % (label, _ia_field(meta[field])))
    if meta.get("description"):
        lines += ["", _text_from_html(_ia_field(meta["description"]))]
    files = data.get("files") or []
    # The Archive's own OCR (DjVuTXT) or a plain text the uploader gave
    # (Project Gutenberg's books, for example); never the *_meta.txt records.
    texts = [f for f in files if f.get("format") in ("DjVuTXT", "Text")
             and f.get("name", "").endswith(".txt") and int(f.get("size") or 0) <= IA_TEXT_MAX]
    texts.sort(key=lambda f: f.get("format") != "DjVuTXT")
    text_file = texts[0] if texts else None
    partial = False
    if text_file:
        got = _get("https://archive.org/download/%s/%s" % (identifier, quote(text_file["name"])),
                   timeout=20)
        if got.status_code == 200 and got.text.strip():
            lines += ["", "Full text (%s):" % ("the Archive's OCR"
                                              if text_file.get("format") == "DjVuTXT"
                                              else text_file["name"]), got.text.strip()]
        else:
            partial = True
    else:
        originals = [f for f in files if f.get("source") == "original"][:40]
        if originals:
            lines += ["", "Files:"] + ["- %s (%s)" % (f.get("name"), f.get("format", ""))
                                       for f in originals]
    date = _ia_field(meta.get("date"))
    return _result("\n".join(lines), title=title, source="archive.org/metadata",
                   method="archive", published=date[:10] if re.match(r"\d{4}-\d{2}-\d{2}", date)
                   else "", partial=partial,
                   warnings=["archive_full_text_unavailable"] if partial else ())


# ── Open Library ────────────────────────────────────────────────────────────
_OL = re.compile(r"^/(works|books|authors)/(OL\d+[WMA])(?:/[^/]*)?/?$")


def _ol_text(value):
    return value.get("value", "") if isinstance(value, dict) else str(value or "")


def read_openlibrary(url):
    if _host(url).removeprefix("www.") != "openlibrary.org":
        return None
    match = _OL.match(urlparse(url).path)
    if not match:
        return None
    kind, olid = match.groups()
    key = "openlibrary:openlibrary.org"
    record = _json(key, "https://openlibrary.org/%s/%s.json" % (kind, olid), missing="item")
    title = record.get("title") or record.get("name") or olid
    lines = ["# " + title]
    if kind == "authors":
        for label, field in (("Born", "birth_date"), ("Died", "death_date")):
            if record.get(field):
                lines.append("%s: %s" % (label, record[field]))
        if record.get("bio"):
            lines += ["", _ol_text(record["bio"])]
    else:
        names = []
        for entry in (record.get("authors") or [])[:3]:
            ref = (entry.get("author") or entry).get("key", "")
            if ref.startswith("/authors/"):
                try:
                    names.append(_json(key, "https://openlibrary.org%s.json" % ref).get("name", ""))
                except Unavailable:
                    pass
        if any(names):
            lines.append("By " + ", ".join(filter(None, names)))
        for label, field in (("First published", "first_publish_date"),
                             ("Published", "publish_date"), ("Publishers", "publishers"),
                             ("Pages", "number_of_pages"), ("ISBN-13", "isbn_13"),
                             ("ISBN-10", "isbn_10"), ("Subjects", "subjects")):
            value = record.get(field)
            if value:
                shown = ", ".join(str(v) for v in value[:25]) if isinstance(value, list) else value
                lines.append("%s: %s" % (label, shown))
        if record.get("description"):
            lines += ["", _ol_text(record["description"])]
    lines += ["", "Source: %s" % url]
    return _result("\n".join(lines), title=title, source="openlibrary.org", method="openlibrary")


# ── Semantic Scholar ────────────────────────────────────────────────────────
# The keyless pool is shared by everyone and often busy: a 429 rests it.
_S2 = re.compile(r"^/paper/(?:[^/]+/)?([0-9a-f]{40})/?$")
S2_FIELDS = ("title,abstract,authors,year,venue,publicationDate,externalIds,openAccessPdf,"
             "tldr,citationCount,referenceCount")


def read_semanticscholar(url):
    if _host(url).removeprefix("www.") != "semanticscholar.org":
        return None
    match = _S2.match(urlparse(url).path)
    if not match:
        return None
    paper = _json("semanticscholar:api.semanticscholar.org",
                  "https://api.semanticscholar.org/graph/v1/paper/" + match.group(1),
                  params={"fields": S2_FIELDS})
    title = paper.get("title") or ""
    authors = ", ".join(a.get("name", "") for a in (paper.get("authors") or [])[:20])
    ids = paper.get("externalIds") or {}
    venue = " in " + paper["venue"] if paper.get("venue") else ""
    lines = ["# " + title, "Authors: " + authors,
             "Published: %s%s" % (paper.get("publicationDate") or paper.get("year") or "", venue),
             "Citations %s · references %s" % (paper.get("citationCount"),
                                               paper.get("referenceCount"))]
    if ids.get("DOI"):
        lines.append("DOI: https://doi.org/" + ids["DOI"])
    if ids.get("ArXiv"):
        lines.append("arXiv: https://arxiv.org/abs/" + ids["ArXiv"])
    pdf = (paper.get("openAccessPdf") or {}).get("url")
    if pdf:
        lines.append("Open-access PDF: " + pdf)
    if (paper.get("tldr") or {}).get("text"):
        lines += ["", "TL;DR (Semantic Scholar's summary): " + paper["tldr"]["text"]]
    lines += ["", "Abstract:", paper.get("abstract") or "(no abstract in Semantic Scholar)"]
    return _result("\n".join(lines) + "\n\nSource: Semantic Scholar record for %s." % url,
                   title=title, source="api.semanticscholar.org", method="semanticscholar",
                   published=paper.get("publicationDate") or "")


# ── bioRxiv and medRxiv ─────────────────────────────────────────────────────
_RXIV = re.compile(r"^/content/(10\.1101/[0-9.]+)(v\d+)?")


def read_biorxiv(url):
    host = _host(url).removeprefix("www.")
    if host not in {"biorxiv.org", "medrxiv.org"}:
        return None
    match = _RXIV.match(urlparse(url).path)
    if not match:
        return None
    doi, version = match.groups()
    server = host.split(".")[0]
    data = _json("rxiv:api.biorxiv.org", "https://api.biorxiv.org/details/%s/%s" % (server, doi),
                 timeout=12)
    versions = data.get("collection") or []
    if not versions:
        raise Unavailable("rxiv_not_found")
    paper = next((v for v in versions if version and "v%s" % v.get("version") == version),
                 versions[-1])
    title = paper.get("title", "")
    lines = ["# " + title, "Authors: " + paper.get("authors", ""),
             "Posted: %s on %s, version %s, %s" % (paper.get("date", ""), server,
                                                  paper.get("version", ""),
                                                  paper.get("category", "")),
             "DOI: https://doi.org/" + doi]
    if paper.get("published") and paper["published"] != "NA":
        lines.append("Published in a journal: https://doi.org/" + paper["published"])
    lines += ["", "Abstract:", paper.get("abstract", ""),
              "", "Full text: https://www.%s.org/content/%sv%s.full" % (
                  server, doi, paper.get("version", ""))]
    return _result("\n".join(lines), title=title, source="api.biorxiv.org", method="biorxiv",
                   published=paper.get("date", ""))


# Looked up by name at call time, so the table is the single place to read.
READERS = (("stackexchange", "read_stackexchange"), ("pubmed", "read_pubmed"),
           ("github", "read_github"), ("gist", "read_gist"), ("gitlab", "read_gitlab"),
           ("bitbucket", "read_bitbucket"), ("npm", "read_npm"), ("crates", "read_crates"),
           ("rubygems", "read_rubygems"), ("crossref", "read_sciencedirect"),
           ("openalex", "read_researchgate"), ("semanticscholar", "read_semanticscholar"),
           ("biorxiv", "read_biorxiv"), ("archive", "read_archive"),
           ("openlibrary", "read_openlibrary"), ("bluesky", "read_bluesky"),
           ("mastodon", "read_mastodon"), ("reddit", "read_reddit"))

# The rest key each reader's endpoint is held under (see _check).
_REST_KEYS = {
    "gitlab": lambda url: "gitlab:gitlab.com",
    "bitbucket": lambda url: "bitbucket:bitbucket.org",
    "rubygems": lambda url: "rubygems:rubygems.org",
    "archive": lambda url: "archive:archive.org",
    "openlibrary": lambda url: "openlibrary:openlibrary.org",
    "semanticscholar": lambda url: "semanticscholar:api.semanticscholar.org",
    "biorxiv": lambda url: "rxiv:api.biorxiv.org",
    "crates": lambda url: "crates:crates.io",
    "bluesky": lambda url: "bluesky:public.api.bsky.app",
    "mastodon": lambda url: "mastodon:" + _host(url),
    "reddit": lambda url: "reddit:reddit.com",
}


def reader_for(url: str):
    """(name, callable returning (payload, reason, final_url)) or None."""
    host = _host(url)
    if not host:
        return None
    for name, function in READERS:
        def run(function=function, name=name):
            try:
                payload = globals()[function](url)
            except Unavailable as exc:
                return {}, "api_%s_unavailable:%s" % (name, exc), url
            except requests.RequestException as exc:
                # Refused or silent: this network cannot reach the endpoint
                # now. Rest it, so the next reads do not wait for it too.
                rest = _REST_KEYS.get(name)
                if rest:
                    with _rest_lock:
                        _rested[rest(url)] = time.time() + REST_SECONDS
                return {}, "api_%s_failed:%s" % (name, type(exc).__name__), url
            except (ValueError, KeyError, TypeError) as exc:
                return {}, "api_%s_failed:%s" % (name, type(exc).__name__), url
            return (payload or {}), ("" if payload else "api_%s_not_applicable" % name), url
        if _applies(name, url):
            # A resting endpoint is skipped outright, so the read is planned
            # (waymarks, known walls) as if the site had no reader.
            rest = _REST_KEYS.get(name)
            if rest and _resting(rest(url)):
                return None
            return name, run
    return None


_APPLIES = {
    "stackexchange": lambda url: bool(_se_site(_host(url)) and _SE_PATH.match(urlparse(url).path)),
    "pubmed": lambda url: (_host(url) == "pubmed.ncbi.nlm.nih.gov"
                           and bool(_PUBMED.match(urlparse(url).path))),
    "github": lambda url: _host(url) in {"github.com", "www.github.com"} and _github_shape(url),
    "gitlab": lambda url: _host(url) == "gitlab.com" and bool(_gitlab_shape(url)),
    "gist": lambda url: (_host(url) == "gist.github.com"
                         and bool(_GIST.match(urlparse(url).path))),
    "bitbucket": lambda url: (_host(url) in {"bitbucket.org", "www.bitbucket.org"}
                              and _bitbucket_shape(url)),
    "rubygems": lambda url: (_host(url).removeprefix("www.") == "rubygems.org"
                             and bool(_GEM.match(urlparse(url).path))),
    "archive": lambda url: (_host(url).removeprefix("www.") == "archive.org"
                            and bool(_IA.match(urlparse(url).path))),
    "openlibrary": lambda url: (_host(url).removeprefix("www.") == "openlibrary.org"
                                and bool(_OL.match(urlparse(url).path))),
    "semanticscholar": lambda url: (_host(url).removeprefix("www.") == "semanticscholar.org"
                                    and bool(_S2.match(urlparse(url).path))),
    "biorxiv": lambda url: (_host(url).removeprefix("www.") in {"biorxiv.org", "medrxiv.org"}
                            and bool(_RXIV.match(urlparse(url).path))),
    "crates": lambda url: (_host(url).removeprefix("www.") == "crates.io"
                           and bool(_CRATE.match(urlparse(url).path))),
    "bluesky": lambda url: (_host(url) in {"bsky.app", "www.bsky.app"}
                            and bool(_BSKY.match(urlparse(url).path))),
    "mastodon": lambda url: bool(_host(url)) and bool(_MASTODON.match(urlparse(url).path)),
    "reddit": lambda url: (_host(url).removeprefix("www.").removeprefix("old.") == "reddit.com"
                           and bool(_REDDIT.match(urlparse(url).path))),
    "npm": lambda url: (_host(url).removeprefix("www.") == "npmjs.com"
                        and bool(_NPM.match(urlparse(url).path))),
    "crossref": lambda url: (_host(url).removeprefix("www.") == "sciencedirect.com"
                             and bool(_PII.search(urlparse(url).path))),
    "openalex": lambda url: (_host(url).removeprefix("www.") == "researchgate.net"
                             and bool(_RG.match(urlparse(url).path))),
}


def _applies(name, url):
    return _APPLIES[name](url)


def _github_shape(url):
    segments = [part for part in urlparse(url).path.split("/") if part]
    if len(segments) < 2 or segments[0].lower() in _GH_RESERVED:
        return False
    if len(segments) == 4 and segments[2] in ("issues", "pull") and segments[3].isdigit():
        return True
    return len(segments) == 2 or (len(segments) >= 5 and segments[2] == "blob"
                                  and bool(_GH_TEXT.search(segments[-1])))


# Site-specific advice when a read fails: the agent's better next step.
ADVICE = (
    ("google.com", "/search", "Google refuses automated searches here; use the search tool "
                              "instead."),
    ("scholar.google.com", "/", "Google Scholar refuses automated reads; use the search tool "
                                "with profile=academic."),
)


def advice(url: str) -> str:
    host, path = _host(url).removeprefix("www."), urlparse(url).path or "/"
    for site, prefix, text in ADVICE:
        if host == site and path.startswith(prefix):
            return text
    return ""


def describe() -> dict:
    return {"pins": dict(PINS), "readers": [name for name, _ in READERS],
            "advice": [site + prefix for site, prefix, _ in ADVICE]}

