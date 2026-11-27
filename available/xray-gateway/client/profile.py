"""The shared trust boundary for manual and subscription Xray profiles."""

import base64
import copy
import ipaddress
import json
import os
import re
import tempfile

MAX_BYTES = 2 * 1024 * 1024


def canonical(value):
    return json.dumps(
        value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False
    ).encode()


def publish(path, value, mode=0o600):
    """Publish a whole file, without touching the old inode when unchanged."""
    path = os.fspath(path)
    data = canonical(value) + b"\n"
    try:
        with open(path, "rb") as old:
            if old.read(len(data) + 1) == data:
                return False
    except FileNotFoundError:
        pass
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            os.fchmod(file.fileno(), mode)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
        directory = os.open(os.path.dirname(path), os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return True


def read_json(path, limit=MAX_BYTES):
    with open(path, "rb") as file:
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError("oversized document")
    return json.loads(data)


def mapping(value):
    if not isinstance(value, dict):
        raise ValueError("expected object")
    return value


def select_fields(obj, fields):
    return {key: copy.deepcopy(obj[key]) for key in fields.split() if key in obj}


def validate_address(address):
    if not isinstance(address, str):
        raise ValueError("invalid endpoint")
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        if not re.fullmatch(
            r"(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
            r"[A-Za-z](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.?",
            address,
        ):
            raise ValueError("invalid endpoint") from None
    else:
        if ip.version != 4 or not ip.is_global or ip.is_multicast:
            raise ValueError("endpoint must be publicly routed IPv4")


def text_fields(obj, names):
    for name in names.split():
        if name in obj:
            value = obj[name]
            if not isinstance(value, str) or any(ord(char) < 32 for char in value):
                raise ValueError("invalid transport or account field")


def http_headers(obj):
    fields = mapping(obj.get("headers", {}))
    for name, value in fields.items():
        if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9a-zA-Z-]+", name):
            raise ValueError("invalid HTTP header name")
        if (
            not isinstance(value, str)
            or "\r" in value
            or "\n" in value
            or "\x00" in value
        ):
            raise ValueError("invalid HTTP header value")


def raw_key(value, size):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("invalid REALITY key encoding")
    if len(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))) != size:
        raise ValueError("invalid REALITY key length")


def sanitize(outbound):
    outbound = mapping(outbound)
    if outbound.get("protocol") != "vless":
        raise ValueError("unsupported protocol")
    settings = mapping(outbound.get("settings"))
    if "vnext" in settings:
        vnext = settings["vnext"]
        if "address" in settings or not isinstance(vnext, list) or len(vnext) != 1:
            raise ValueError("expected one VLESS endpoint")
        peer = mapping(vnext[0])
        users = peer.get("users")
        if not isinstance(users, list) or len(users) != 1:
            raise ValueError("expected one VLESS user")
        settings = {
            **select_fields(
                mapping(users[0]), "id level email flow encryption testpre testseed"
            ),
            **select_fields(peer, "address port"),
        }
    else:
        settings = select_fields(
            settings, "address port id level email flow encryption testpre testseed"
        )
    validate_address(settings.get("address"))
    if type(settings.get("port")) is not int or not 1 <= settings["port"] <= 65535:
        raise ValueError("invalid endpoint port")
    settings.setdefault("encryption", "none")
    text_fields(settings, "id encryption flow email")
    user = settings.get("id", "")
    if not (
        0 < len(user.encode()) <= 30
        or re.fullmatch(
            r"[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", user, re.I
        )
    ):
        raise ValueError("invalid VLESS user")
    if settings["encryption"] != "none" and not settings["encryption"].startswith(
        "mlkem768x25519plus."
    ):
        raise ValueError("invalid VLESS encryption")
    if settings.get("flow", "") not in (
        "",
        "xtls-rprx-vision",
        "xtls-rprx-vision-udp443",
    ):
        raise ValueError("invalid VLESS flow")

    stream = mapping(outbound.get("streamSettings"))
    network, security = stream.get("network"), stream.get("security")
    if network in ("xhttp", "splithttp") and security == "reality":
        xhttp = mapping(
            stream.get("xhttpSettings", stream.get("splithttpSettings", {}))
        )
        # `extra` overrides the surrounding XHTTP settings. A second transport
        # can contain its own socket options and TLS file paths; do not import it.
        # Go's JSON decoder matches struct fields case-insensitively.
        extra_fields = [value for key, value in xhttp.items() if key.lower() == "extra"]
        if len(extra_fields) > 1:
            raise ValueError("ambiguous XHTTP extra settings")
        extra = mapping(extra_fields[0]) if extra_fields else {}
        if any(not key.isascii() for key in (*xhttp, *extra)):
            raise ValueError("invalid XHTTP field name")
        if any(key.lower() == "downloadsettings" for key in (*xhttp, *extra)):
            raise ValueError("separate XHTTP download transport is not supported")
        text_fields(xhttp, "host path mode")
        if xhttp.get("mode", "") not in (
            "",
            "auto",
            "packet-up",
            "stream-up",
            "stream-one",
        ):
            raise ValueError("invalid XHTTP mode")
        http_headers(xhttp)
        http_headers(extra)
        xhttp = copy.deepcopy(xhttp)
        reality = select_fields(
            mapping(stream.get("realitySettings")),
            "serverName fingerprint password publicKey shortId spiderX mldsa65Verify",
        )
        text_fields(
            reality,
            "serverName fingerprint password publicKey shortId spiderX mldsa65Verify",
        )
        raw_key(reality.get("password") or reality.get("publicKey"), 32)
        if not re.fullmatch(r"(?:[0-9a-f]{2}){0,8}", reality.get("shortId", ""), re.I):
            raise ValueError("invalid REALITY short ID")
        if reality.get("mldsa65Verify"):
            raw_key(reality["mldsa65Verify"], 1952)
        spider = reality.get("spiderX", "")
        if spider and (
            not spider.startswith("/") or re.search(r"%(?![A-Fa-f0-9]{2})", spider)
        ):
            raise ValueError("invalid REALITY spider path")
        transport = {
            "network": "xhttp",
            "security": "reality",
            "xhttpSettings": xhttp,
            "realitySettings": reality,
        }
    elif network in ("ws", "websocket") and security == "tls":
        ws = select_fields(
            mapping(stream.get("wsSettings", {})), "path host headers heartbeatPeriod"
        )
        tls = select_fields(
            mapping(stream.get("tlsSettings", {})),
            "serverName fingerprint alpn minVersion maxVersion cipherSuites "
            "curvePreferences pinnedPeerCertSha256 verifyPeerCertByName enableSessionResumption",
        )
        text_fields(ws, "path host")
        http_headers(ws)
        text_fields(
            tls,
            "serverName fingerprint minVersion maxVersion cipherSuites pinnedPeerCertSha256 verifyPeerCertByName",
        )
        for name in ("alpn", "curvePreferences"):
            if name in tls and not (
                isinstance(tls[name], str)
                or isinstance(tls[name], list)
                and all(isinstance(item, str) for item in tls[name])
            ):
                raise ValueError("invalid TLS list")
        # Never import certificates, file paths, or trust overrides.
        tls["useSystemCA"] = True
        transport = {
            "network": "ws",
            "security": "tls",
            "wsSettings": ws,
            "tlsSettings": tls,
        }
    else:
        raise ValueError("unsupported transport/security combination")
    result = {"protocol": "vless", "settings": settings, "streamSettings": transport}
    if "mux" in outbound:
        mux = select_fields(
            mapping(outbound["mux"]),
            "enabled concurrency xudpConcurrency xudpProxyUDP443",
        )
        if "enabled" in mux and type(mux["enabled"]) is not bool:
            raise ValueError("invalid MUX toggle")
        if any(
            type(mux[name]) is not int or not -32768 <= mux[name] <= 32767
            for name in ("concurrency", "xudpConcurrency")
            if name in mux
        ):
            raise ValueError("invalid MUX concurrency")
        if mux.get("xudpProxyUDP443", "") not in ("", "reject", "allow", "skip"):
            raise ValueError("invalid MUX UDP/443 mode")
        result["mux"] = mux
    canonical(result)
    return result


def working_config(document):
    outbounds = mapping(document).get("outbounds")
    if not isinstance(outbounds, list):
        raise ValueError("outbounds must be an array")
    profiles = [
        outbound
        for outbound in outbounds
        if isinstance(outbound, dict) and outbound.get("protocol") == "vless"
    ]
    if len(profiles) != 1:
        raise ValueError("select one VLESS outbound")
    outbound = sanitize(profiles[0])
    outbound["tag"] = "vpn"
    return {
        "log": {"loglevel": "none", "access": "none", "error": "none"},
        "inbounds": [
            {
                "tag": "transit",
                "protocol": "tun",
                "settings": {"name": "xray0", "mtu": 1500},
            }
        ],
        "outbounds": [outbound],
    }


if __name__ == "__main__":
    import sys

    try:
        if sys.argv[1] == "generate":
            publish(sys.argv[3], working_config(read_json(sys.argv[2])))
        elif sys.argv[1] == "snapshot":
            publish(sys.argv[3], read_json(sys.argv[2]))
        elif sys.argv[1] == "address":
            print(ipaddress.IPv4Address(sys.argv[2]))
        else:
            raise ValueError("invalid command")
    except (ValueError, OSError, RecursionError):
        sys.exit(1)  # neither traceback nor parser diagnostics may contain credentials
