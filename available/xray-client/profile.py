"""The shared trust boundary for manual and subscription Xray profiles."""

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
        if ip.version != 4 or not ip.is_global:
            raise ValueError("endpoint must be publicly routed IPv4")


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
    if not isinstance(settings.get("id"), str) or not settings["id"]:
        raise ValueError("missing VLESS user")
    settings.setdefault("encryption", "none")
    if not isinstance(settings["encryption"], str) or not settings["encryption"]:
        raise ValueError("invalid VLESS encryption")

    stream = mapping(outbound.get("streamSettings"))
    network, security = stream.get("network"), stream.get("security")
    if network in ("xhttp", "splithttp") and security == "reality":
        xhttp = mapping(
            stream.get("xhttpSettings", stream.get("splithttpSettings", {}))
        )
        # `extra` overrides the surrounding XHTTP settings. A second transport
        # can contain its own socket options and TLS file paths; do not import it.
        extra = mapping(xhttp.get("extra", {}))
        if any(key.lower() == "downloadsettings" for key in (*xhttp, *extra)):
            raise ValueError("separate XHTTP download transport is not supported")
        xhttp = copy.deepcopy(xhttp)
        reality = select_fields(
            mapping(stream.get("realitySettings")),
            "serverName fingerprint password publicKey shortId spiderX mldsa65Verify",
        )
        if not (reality.get("publicKey") or reality.get("password")):
            raise ValueError("missing REALITY public key")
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
        result["mux"] = select_fields(
            mapping(outbound["mux"]),
            "enabled concurrency xudpConcurrency xudpProxyUDP443",
        )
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
