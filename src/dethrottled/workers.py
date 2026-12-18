"""Cached, bounded readiness and metrics probes; public input cannot choose URLs."""

import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import netfilter as requests

_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="worker-health")
_LOCK = threading.Lock()
_CACHED = {}
_ENDPOINTS = {}
_DISCOVERY_LOCK = threading.Lock()
_WORKERS = {
    "layout": ("DETHROTTLED_LAYOUT_WORKER_URL", "docling-worker", 19891),
    "speech": ("DETHROTTLED_MEDIA_WORKER_URL", "media-worker", 19889),
    "formats": ("DETHROTTLED_FORMAT_WORKER_URL", "format-worker", 19892),
}


def endpoint(name):
    """Discover only fixed Compose service names, never a caller-supplied target.

    Explicit URLs win; `off` disables a worker even if its service is running.
    Source installs perform no discovery unless the operator enables it.
    Cache DNS misses briefly so newly started profiles become usable automatically.
    """
    variable, host, port = _WORKERS[name]
    explicit = os.getenv(variable, "").strip()
    if explicit:
        return "" if explicit.lower() == "off" else explicit.rstrip("/")
    if os.getenv("DETHROTTLED_AUTO_WORKERS", "0") != "1":
        return ""
    with _DISCOVERY_LOCK:
        now = time.monotonic()
        cached = _ENDPOINTS.get(name)
        if cached and now - cached[0] < 10:
            return cached[1]
        try:
            socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            value = f"http://{host}:{port}"
        except OSError:
            value = ""
        _ENDPOINTS[name] = (now, value)
        return value



def _object_response(response):
    try:
        value = response.json()
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


# What /v2/status passes on from each worker. A worker reports more (a child's
# pid, internal paths), so this is a list, not a copy; tests/test_release_audit.py
# fails when a worker reports a field that is neither here nor PRIVATE_METRICS,
# so a new counter cannot be dropped silently again (1.11.2 dropped the layout
# worker's warm-window counters this way).
WORKER_METRICS = frozenset({
    "active", "active_seconds", "completed", "failed", "timed_out", "cancelled",
    "rejected", "deadline_seconds", "max_input_bytes",
    # The layout worker's warm window (1.11.2).
    "warm_starts", "cold_starts", "spares_expired", "warm_seconds", "spare",
})
PRIVATE_METRICS = frozenset({"child_pid"})
# The browser worker's /health "graphics" block, likewise.
BROWSER_GRAPHICS = frozenset({
    "webgl", "hardware_verified", "renderer", "requested_mode", "fallback_reason",
})


def status():
    urls = {
        "browser": (os.getenv("DETHROTTLED_BROWSER_SEARCH_URL"), "/health"),
        "renderer": (os.getenv("DETHROTTLED_RENDER_URL"), "/health"),
        "layout": (endpoint("layout"), "/ready"),
        "speech": (endpoint("speech"), "/ready"),
        "formats": (endpoint("formats"), "/ready"),
    }
    key = tuple(urls.items())
    with _LOCK:
        cached = _CACHED.get(key)
        if cached and time.monotonic() - cached[0] < 10:
            return cached[1]

    def check(item):
        name, (base, path) = item
        if not base:
            return name, {"status": "not_configured"}
        started = time.monotonic()
        try:
            response = requests.get(base.rstrip("/") + path, timeout=2, allow_redirects=False)
            result = {
                "status": "ready" if response.status_code == 200 else "unready",
                "http_status": response.status_code,
            }
            if response.status_code == 503:
                detail = (_object_response(response) or {}).get("detail")
                if isinstance(detail, str) and detail.startswith((
                        "speech_model_not_cached;", "layout_models_not_cached;")):
                    result.update(reason="model_not_cached", initialization="first_use_download")
            if name == "browser" and response.status_code == 200:
                health = _object_response(response)
                if health is None:
                    result.update(status="unready", reason="invalid_health_response")
                else:
                    # The Compose service is "dnb"; /v2/status calls it the
                    # browser worker. Name both, with its network lane, so the
                    # three names meet in one place (Bert, 1.11.1).
                    result["service"] = "dnb"
                    graphics = health.get("graphics")
                    if isinstance(graphics, dict):
                        if graphics.get("network_lane") in {"native", "gate"}:
                            result["network_lane"] = graphics["network_lane"]
                        result["graphics"] = {k: v for k, v in graphics.items()
                                              if k in BROWSER_GRAPHICS}
            if path == "/ready" and response.status_code == 200:
                # Metrics are optional and can fail independently of readiness.
                try:
                    response = requests.get(
                        base.rstrip("/") + "/metrics", timeout=2, allow_redirects=False
                    )
                except requests.RequestException:
                    pass
                else:
                    metrics = _object_response(response) if response.status_code == 200 else None
                    if metrics is not None:
                        result["metrics"] = {k: v for k, v in metrics.items()
                                             if k in WORKER_METRICS}
        except (requests.RequestException, ValueError):
            result = {"status": "unreachable"}
        result["probe_ms"] = int((time.monotonic() - started) * 1000)
        return name, result

    result = dict(_POOL.map(check, urls.items()))
    with _LOCK:
        _CACHED[key] = (time.monotonic(), result)
    return result
