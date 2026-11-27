"""Offline VLESS/WS/TLS and traffic fixtures; only used in the isolated test."""

import http.server
import json
import socket
import socketserver
import ssl
import sys
import threading
from pathlib import Path

USER = "00000000-0000-4000-8000-000000000001"
DEST = "93.184.216.35"
TRANSPORT_IP = "93.184.216.34"
PORT = 14443


def configs():
    transport = {
        "network": "ws",
        "security": "tls",
        "wsSettings": {"path": "/synthetic-transit", "host": "transport.example.test"},
    }
    server = {
        "log": {"loglevel": "info"},
        "inbounds": [
            {
                "port": PORT,
                "listen": TRANSPORT_IP,
                "protocol": "vless",
                "settings": {"clients": [{"id": USER}], "decryption": "none"},
                "streamSettings": {
                    **transport,
                    "tlsSettings": {
                        "alpn": ["http/1.1"],
                        "certificates": [
                            {
                                "certificateFile": "/run/cert.pem",
                                "keyFile": "/run/key.pem",
                            }
                        ],
                    },
                },
            }
        ],
        "outbounds": [{"protocol": "freedom"}],
    }
    client = {
        "outbounds": [
            {
                "protocol": "vless",
                "settings": {
                    "address": TRANSPORT_IP,
                    "port": PORT,
                    "id": USER,
                    "encryption": "none",
                },
                "streamSettings": {
                    **transport,
                    "tlsSettings": {
                        "alpn": ["http/1.1"],
                        "serverName": "transport.example.test",
                        "fingerprint": "chrome",
                    },
                },
            }
        ]
    }
    for name, config in (("server.json", server), ("desired.json", client)):
        Path(name).write_text(json.dumps(config), encoding="utf-8")


def udp_peer():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind((DEST, 53))
        while True:
            query, address = udp.recvfrom(1024)
            udp.sendto(b"vpn:" + query, address)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        data = "через VPN\n".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Server(http.server.ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer would make a reverse DNS request on this offline network.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


def serve():
    threading.Thread(target=udp_peer, daemon=True).start()
    server = Server((DEST, 8443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/run/cert.pem", "/run/key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


def udp():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(4)
        sock.sendto(b"udp-test", (DEST, 53))
        answer, address = sock.recvfrom(1024)
        assert answer == b"vpn:udp-test" and address == (DEST, 53)


if __name__ == "__main__":
    {"configs": configs, "serve": serve, "udp": udp}[sys.argv[1]]()
