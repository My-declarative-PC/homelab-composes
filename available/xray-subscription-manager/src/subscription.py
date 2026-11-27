"""Bounded HTTPS retrieval; response bodies, URL and headers are never logged."""

import json
import os
import random
import ssl
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from profile import MAX_BYTES

ALLOWED_HEADERS = {"accept", "accept-language", "authorization", "x-api-key"}


class FetchError(Exception):
    def __init__(self, reason, retry=False):
        super().__init__(reason)
        self.retry = retry


def source(env=os.environ):
    url, file = (
        env.get(key, "").strip()
        for key in ("VPN_SUBSCRIPTION_URL", "VPN_SUBSCRIPTION_URL_FILE")
    )
    if bool(url) == bool(file):
        raise ValueError("set exactly one subscription URL or file")
    if file:
        with Path(file).open(encoding="utf-8") as input_file:
            url = input_file.read(8193).strip()
    parsed = urlsplit(url)
    if (
        not 0 < len(url) <= 8192
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.fragment
        or any(c.isspace() for c in url)
    ):
        raise ValueError(
            "subscription must be an HTTPS URL without userinfo or fragment"
        )
    if parsed.port == 0:
        raise ValueError("invalid port")
    return url


def headers(env=os.environ):
    custom = json.loads(env.get("VPN_SUBSCRIPTION_HEADERS") or "{}")
    if not isinstance(custom, dict):
        raise ValueError("headers must be a JSON object")
    result = {
        "User-Agent": env.get("VPN_SUBSCRIPTION_USER_AGENT")
        or "homelab-xray-subscriptions/1",
        "Accept": "application/json, text/plain;q=0.9, */*;q=0.1",
    }
    seen = set()
    for key, value in custom.items():
        lower = key.lower()
        if lower not in ALLOWED_HEADERS or lower in seen:
            raise ValueError("unsupported or duplicate subscription header")
        seen.add(lower)
        result[key.title()] = value
    if any(
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 8192
        or any(not 32 <= ord(char) <= 126 for char in value)
        for value in result.values()
    ):
        raise ValueError("invalid header value")
    return result


def origin(url):
    parsed = urlsplit(url)
    return parsed.scheme, parsed.hostname, parsed.port or 443


class SameOrigin(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, hdrs, newurl):
        if (
            origin(req.full_url) != origin(newurl)
            or urlsplit(newurl).username is not None
        ):
            raise FetchError("cross-origin redirect refused")
        return super().redirect_request(req, fp, code, msg, hdrs, newurl)


def once(url, request_headers, opener=None):
    opener = opener or build_opener(ProxyHandler({}), SameOrigin())
    try:
        with opener.open(Request(url, headers=request_headers), timeout=12) as response:
            if response.status != 200:
                raise FetchError(f"unexpected HTTP status {response.status}")
            if (
                response.headers.get("Content-Encoding", "identity").lower()
                != "identity"
            ):
                raise FetchError("unsupported content encoding")
            declared = response.headers.get("Content-Length")
            if declared is not None and (
                not declared.isdecimal() or not 0 < int(declared) <= MAX_BYTES
            ):
                raise FetchError("invalid response length")
            parts, size = [], 0
            deadline = time.monotonic() + 30
            while True:
                chunk = response.read1(min(65536, MAX_BYTES + 1 - size))
                if not chunk:
                    break
                parts.append(chunk)
                size += len(chunk)
                if size > MAX_BYTES or time.monotonic() > deadline:
                    raise FetchError("response too large or slow")
            if not size or (declared is not None and size != int(declared)):
                raise FetchError("empty or truncated response", retry=True)
            hours = response.headers.get("profile-update-interval", "")
            interval = (
                min(86400, max(900, int(hours) * 3600))
                if hours.isdecimal() and 0 < len(hours) <= 4 and int(hours) > 0
                else None
            )
            return b"".join(parts), interval
    except HTTPError as error:
        error.close()
        raise FetchError(
            f"HTTP status {error.code}",
            retry=error.code in {408, 429} or 500 <= error.code < 600,
        ) from None
    except (ssl.SSLCertVerificationError, URLError) as error:
        reason = getattr(error, "reason", error)
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise FetchError("TLS certificate verification failed") from None
        raise FetchError("network error", retry=True) from None
    except (OSError, HTTPException):
        raise FetchError("network error", retry=True) from None
    except (ValueError, UnicodeError):
        raise FetchError("invalid HTTPS request or response") from None


def fetch(url, request_headers, *, attempt=once, sleep=time.sleep):
    for retry in range(3):
        try:
            return attempt(url, request_headers)
        except FetchError as error:
            if not error.retry or retry == 2:
                raise
            sleep(3 * 2**retry + random.random())
