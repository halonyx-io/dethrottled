"""Explicit requests sessions and bounded GET redirects for acquisition clients."""

import os
from urllib.parse import urljoin, urlsplit

import requests as _requests

from . import adblock

RequestException = _requests.RequestException


class Session(_requests.Session):
    def send(self, request, **kwargs):
        target = urlsplit(request.url)
        if (target.scheme, target.netloc) != getattr(self, "_rpc_origin", None):
            adblock.check(request.url, "http")
        return super().send(request, **kwargs)


def request(method, url, **kwargs):
    with Session() as session:
        target = urlsplit(url)
        for variable in (
            "BROWSER_SEARCH",
            "SEARXNG",
            "RENDER",
            "CRAWL4AI",
            "FORMAT_WORKER",
            "LAYOUT_WORKER",
            "MEDIA_WORKER",
        ):
            configured = os.getenv("DETHROTTLED_" + variable + "_URL", "")
            endpoint = urlsplit(configured)
            if endpoint.netloc and (target.scheme, target.netloc) == (
                endpoint.scheme,
                endpoint.netloc,
            ):
                session._rpc_origin = target.scheme, target.netloc
                break
        return session.request(method, url, **kwargs)


def get(url, **kwargs):
    kwargs.setdefault("allow_redirects", True)
    return request("GET", url, **kwargs)


def post(url, **kwargs):
    return request("POST", url, **kwargs)


def get_using(getter, url, *, hop_check=None, **kwargs):
    """curl_cffi owns TLS; this layer checks before every redirect hop.

    `hop_check(url)` runs before each hop too, and raises to refuse it.
    """
    if not adblock.enabled() and hop_check is None:
        return getter(url, **kwargs)
    follow = kwargs.pop("allow_redirects", True)
    for _ in range(21):
        if hop_check is not None:
            hop_check(url)
        if adblock.enabled():
            adblock.check(url, "tls")
        response = getter(url, **dict(kwargs, allow_redirects=False))
        if not follow or response.status_code not in {301, 302, 303, 307, 308}:
            return response
        location = response.headers.get("Location")
        if not location:
            return response
        target = urljoin(url, location)
        if urlsplit(target)[:2] != urlsplit(url)[:2]:
            kwargs = {k: v for k, v in kwargs.items() if k not in {"cookies", "auth"}}
            if kwargs.get("headers"):
                kwargs["headers"] = {
                    k: v
                    for k, v in kwargs["headers"].items()
                    if k.lower() not in {"authorization", "cookie", "proxy-authorization"}
                }
        response.close()
        url = target
    raise ValueError("too_many_redirects")


def __getattr__(name):
    # Preserve requests' public exception/types used by existing callers.
    return getattr(_requests, name)
