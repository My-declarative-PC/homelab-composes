"""Parse only subscription formats this gateway can consume."""

import base64
import binascii
import hashlib
import json
from urllib.parse import parse_qsl, unquote, urlsplit

from profile import MAX_BYTES, canonical, mapping, sanitize


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def parse_uri(line):
    url = urlsplit(line)
    if (
        url.scheme != "vless"
        or url.username is None
        or url.password is not None
        or url.path not in ("", "/")
    ):
        raise ValueError("invalid VLESS URI")
    options = {}
    for key, value in parse_qsl(url.query, keep_blank_values=True, max_num_fields=80):
        if key in options:
            raise ValueError("duplicate URI parameter")
        options[key] = value
    network = options.get("type", "")
    security = options.get("security", "")
    stream = {"network": network, "security": security}
    port = url.port
    settings = {
        "address": url.hostname,
        "port": 443 if port is None else port,
        "id": unquote(url.username),
        "encryption": options.get("encryption", "none"),
    }
    if "flow" in options:
        settings["flow"] = options["flow"]
    common = {
        "serverName": options.get("sni", url.hostname),
        "fingerprint": options.get("fp", "chrome"),
    }
    if network in ("xhttp", "splithttp"):
        xhttp = {
            key: options[key] for key in ("path", "host", "mode") if key in options
        }
        if "extra" in options:
            xhttp["extra"] = mapping(json.loads(options["extra"]))
        stream["xhttpSettings"] = xhttp
        stream["realitySettings"] = {
            **common,
            "publicKey": options.get("pbk"),
            "shortId": options.get("sid", ""),
        }
        for source, target in (("spx", "spiderX"), ("pqv", "mldsa65Verify")):
            if source in options:
                stream["realitySettings"][target] = options[source]
    elif network in ("ws", "websocket"):
        stream["wsSettings"] = {
            key: options[key] for key in ("path", "host") if key in options
        }
        stream["tlsSettings"] = {
            **common,
            "alpn": options.get("alpn", "http/1.1").split(","),
        }
    return unquote(url.fragment), {
        "protocol": "vless",
        "settings": settings,
        "streamSettings": stream,
    }


def normalize_name(value):
    if not isinstance(value, str):
        return ""
    return " ".join("".join(ch for ch in value if ch.isprintable()).split())[:160]


def json_candidates(contents):
    documents = contents if isinstance(contents, list) else [contents]
    for document in documents:
        if not isinstance(document, dict):
            yield "", None
            continue
        if "outbounds" not in document:
            yield (
                document.get("remarks") or document.get("name") or document.get("tag"),
                document,
            )
            continue
        outbounds = document["outbounds"]
        if not isinstance(outbounds, list):
            yield "", None
            continue
        vless = [
            entry
            for entry in outbounds
            if isinstance(entry, dict) and entry.get("protocol") == "vless"
        ]
        if not vless:
            yield "", None
        for outbound in vless:
            name = document.get("remarks") or document.get("name")
            tag = outbound.get("tag")
            if (
                len(vless) > 1
                and name
                and isinstance(name, str)
                and isinstance(tag, str)
            ):
                name = f"{name} / {tag}"
            yield name or tag, outbound


def uri_candidates(text):
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            yield parse_uri(line)
        except (ValueError, RecursionError):
            yield "", None


def parse(body):
    if not 0 < len(body) <= MAX_BYTES:
        raise ValueError("empty or oversized subscription")
    text = body.decode("utf-8-sig").strip()
    if text.startswith(("{", "[")):
        candidates = json_candidates(json.loads(text))
    else:
        if "://" not in text:
            encoded = "".join(text.split())
            try:
                decoded = base64.b64decode(
                    encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
                )
                text = decoded.decode("utf-8-sig")
            except (UnicodeError, ValueError, binascii.Error):
                raise ValueError("unsupported subscription encoding") from None
        candidates = uri_candidates(text)
    profiles = {}
    received = 0
    for name, outbound in candidates:
        received += 1
        if received > 4096:
            raise ValueError("too many profiles")
        try:
            outbound = sanitize(outbound)
        except (ValueError, RecursionError):
            continue
        checksum = digest(outbound)
        label = normalize_name(name)
        profile = {"name": label, "sha256": checksum, "outbound": outbound}
        previous = profiles.get(checksum)
        if previous is None or (not label, label) < (
            not previous["name"],
            previous["name"],
        ):
            profiles[checksum] = profile
    if not profiles:
        raise ValueError("no compatible profiles")
    return received, sorted(
        profiles.values(),
        key=lambda profile: (profile["name"].casefold(), profile["sha256"]),
    )
