"""Network checks for the disposable Compose client projects."""

import ipaddress
import os
import socket
import struct
import sys
from urllib.request import ProxyHandler, build_opener

ECHO = "https://1.1.1.1/cdn-cgi/trace"
opener = build_opener(ProxyHandler({}))


def external_ip():
    with opener.open(ECHO, timeout=5) as reply:
        lines = reply.read(8192).decode().splitlines()
    return str(
        ipaddress.IPv4Address(
            next(line[3:] for line in lines if line.startswith("ip="))
        )
    )


def udp_dns(address):
    query_id = os.urandom(2)
    query = query_id + bytes.fromhex("01000001000000000000")
    query += b"\x07example\x03org\x00" + struct.pack("!HH", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(4)
        sock.connect((address, 53))
        sock.send(query)
        reply = sock.recv(4096)
    if len(reply) < 12 or reply[:2] != query_id or not reply[2] & 0x80:
        raise ValueError("invalid DNS response")


def must_fail(probe):
    try:
        probe()
    except OSError:
        return
    raise AssertionError("unexpected external connectivity")


def ipv6():
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
        sock.settimeout(4)
        sock.connect(("2606:4700:4700::1111", 443))


def tcp4():
    with socket.create_connection(("1.1.1.1", 443), timeout=5):
        pass


action = sys.argv[1]
if action == "ip":
    print(external_ip())
elif action == "online":
    assert external_ip() == sys.argv[2]
    socket.getaddrinfo("example.org", 443, socket.AF_INET)
    assert socket.getaddrinfo("client", 8080, socket.AF_INET)
    udp_dns(sys.argv[3])
    must_fail(ipv6)
elif action == "offline":
    must_fail(tcp4)
    must_fail(lambda: udp_dns(sys.argv[2]))
    assert socket.getaddrinfo("client", 8080, socket.AF_INET)
    must_fail(ipv6)
else:
    raise SystemExit("expected ip, online or offline")
