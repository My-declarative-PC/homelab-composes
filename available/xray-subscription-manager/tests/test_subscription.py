import base64
from http.client import HTTPMessage
from io import BytesIO
import json
from pathlib import Path
import stat
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request

from main import Manager
from parser import parse
from profile import working_config
from selector import profile_filter, select
from subscription import FetchError, SameOrigin, fetch, headers, once, source

USER = "00000000-0000-4000-8000-000000000001"
KEY = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
URL = "https://sub.example.com/privateToken?key=secretValue"
URI = (
    f"vless://{USER}@server.example.com:443?type=ws&security=tls&"
    "path=%2Fmedia&host=front.example.com&sni=front.example.com&alpn=http%2F1.1&fp=chrome#Auto"
)


def ws(name="Auto", host="server.example.com", path="/media"):
    return {
        "remarks": name,
        "outbounds": [
            {
                "protocol": "vless",
                "settings": {
                    "vnext": [
                        {
                            "address": host,
                            "port": 443,
                            "users": [{"id": USER, "encryption": "none"}],
                        }
                    ]
                },
                "streamSettings": {
                    "network": "ws",
                    "security": "tls",
                    "wsSettings": {
                        "path": path,
                        "headers": {"Host": "front.example.com"},
                    },
                    "tlsSettings": {
                        "alpn": ["http/1.1"],
                        "fingerprint": "chrome",
                        "serverName": "front.example.com",
                    },
                },
                "mux": {"enabled": True, "concurrency": 4},
            }
        ],
        "inbounds": [{"protocol": "socks"}],
        "routing": {"rules": [{"outboundTag": "direct"}]},
    }


def encode(document):
    return json.dumps(document).encode()


class ParserTests(unittest.TestCase):
    def test_json_and_array(self):
        count, (profile,) = parse(encode(ws()))
        self.assertEqual(count, 1)
        self.assertEqual(profile["name"], "Auto")
        self.assertEqual(profile["outbound"]["settings"]["id"], USER)
        self.assertEqual(profile["outbound"]["mux"]["concurrency"], 4)
        stream = profile["outbound"]["streamSettings"]
        self.assertEqual(stream["wsSettings"]["headers"]["Host"], "front.example.com")
        self.assertEqual(stream["tlsSettings"]["alpn"], ["http/1.1"])
        self.assertEqual(
            len(parse(encode([ws(), ws("Optimal", "other.example.com")]))[1]), 2
        )

    def test_plain_and_base64_uri(self):
        text = f"{URI}\n{URI}\n".encode()
        for body in (
            text,
            base64.b64encode(text),
            base64.urlsafe_b64encode(text).rstrip(b"="),
        ):
            with self.subTest(body_length=len(body)):
                count, (profile,) = parse(body)
                self.assertEqual(count, 2)
                stream = profile["outbound"]["streamSettings"]
                self.assertEqual(
                    stream["wsSettings"],
                    {"path": "/media", "host": "front.example.com"},
                )
                self.assertEqual(
                    stream["tlsSettings"]["serverName"], "front.example.com"
                )

    def test_xhttp_reality(self):
        uri = (
            f"vless://{USER}@server.example.com?security=reality&type=xhttp&fp=chrome&pbk={KEY}&"
            "sid=abcd&mode=stream-one&path=%2Fx&extra=%7B%22xPaddingBytes%22%3A%22100-200%22%7D&"
            "sni=front.example.com#Optimal"
        )
        stream = parse(uri.encode())[1][0]["outbound"]["streamSettings"]
        self.assertEqual(stream["xhttpSettings"]["mode"], "stream-one")
        self.assertEqual(stream["xhttpSettings"]["path"], "/x")
        self.assertEqual(stream["xhttpSettings"]["extra"]["xPaddingBytes"], "100-200")
        self.assertEqual(
            stream["realitySettings"],
            {
                "fingerprint": "chrome",
                "serverName": "front.example.com",
                "publicKey": KEY,
                "shortId": "abcd",
            },
        )

    def test_unsafe_input(self):
        source = ws()
        source["outbounds"][0]["streamSettings"]["sockopt"] = {"dialerProxy": "direct"}
        source["outbounds"][0]["streamSettings"]["tlsSettings"]["masterKeyLog"] = (
            "/root/log"
        )
        source["outbounds"][0]["streamSettings"]["tlsSettings"]["certificates"] = [
            {"certificateFile": "/secret"}
        ]
        result = working_config(source)
        self.assertEqual(result["inbounds"][0]["protocol"], "tun")
        self.assertNotIn("routing", result)
        self.assertNotIn("sockopt", result["outbounds"][0]["streamSettings"])
        self.assertNotIn(
            "certificates", result["outbounds"][0]["streamSettings"]["tlsSettings"]
        )
        self.assertNotIn(
            "masterKeyLog", result["outbounds"][0]["streamSettings"]["tlsSettings"]
        )
        for body in (
            b"[]",
            b"",
            b"<html>bad</html>",
            b'{"outbounds":null}',
            b"vless://bad:port",
            URI.replace("server.example.com", "127.0.0.1").encode(),
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                parse(body)
        source["outbounds"][0]["streamSettings"] = {
            "network": "xhttp",
            "security": "reality",
            "realitySettings": {"publicKey": KEY},
            "xhttpSettings": {
                "extra": {"DownloadSettings": {"sockopt": {"dialerProxy": "direct"}}}
            },
        }
        with self.assertRaises(ValueError):
            parse(encode(source))


class SelectorTests(unittest.TestCase):
    def test_selection(self):
        original = ws("Optimal")
        _, (previous,) = parse(encode(original))
        state = {
            "sha256": previous["sha256"],
            "name": "Optimal",
            "endpoint": ["server.example.com", 443],
        }
        auto = ws(host="auto.example.com")
        for document in ([auto, original], [original, auto]):
            profiles = parse(encode(document))[1]
            self.assertEqual(select(profiles, state, profile_filter("")), previous)
            self.assertEqual(
                select(profiles, None, profile_filter("Auto"))["name"], "Auto"
            )
            self.assertEqual(
                select(profiles, None, profile_filter("re:^Opt"))["name"], "Optimal"
            )
            self.assertIsNone(select(profiles, state, profile_filter("missing")))
        changed = ws("Optimal", "changed.example.com", "/new")
        actual = select(parse(encode([auto, changed]))[1], state, profile_filter(""))
        self.assertEqual(actual["name"], "Optimal")
        self.assertNotEqual(actual["sha256"], state["sha256"])
        self.assertEqual(
            select(parse(encode(auto))[1], state, profile_filter(""))["name"], "Auto"
        )


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.body = encode(ws())
        self.manager = Manager(
            URL,
            {"Authorization": "Bearer SyntheticSecret"},
            config_dir=self.directory,
            subscription_dir=self.directory,
            retrieve=self.retrieve,
        )

    def retrieve(self, url, request_headers):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body, None

    def test_atomic_publish_and_no_change(self):
        path = self.manager.desired
        self.manager.update()
        initial = path.stat()
        self.assertEqual(stat.S_IMODE(initial.st_mode), 0o640)
        self.body = encode([ws("Added", "also.example.com"), ws()])
        self.manager.update()
        self.assertEqual(path.stat().st_ino, initial.st_ino)
        self.assertEqual(path.stat().st_mtime_ns, initial.st_mtime_ns)
        with path.open("rb") as previous:
            self.body = encode(ws(path="/modified"))
            self.manager.update()
            self.assertNotEqual(path.stat().st_ino, initial.st_ino)
            self.assertIn(b'"/media"', previous.read())
            self.assertIn(b'"/modified"', path.read_bytes())
        self.assertEqual(
            {p.name for p in self.directory.iterdir()},
            {"desired.json", "cache.json", "state.json", "servers.json"},
        )

    def test_http_and_parse_errors_preserve_files(self):
        self.manager.update()
        previous = {p.name: p.read_bytes() for p in self.directory.iterdir()}
        for error in (FetchError("HTTP status 502"), b"[]"):
            self.body = error
            with self.assertLogs("subscription") as logs:
                self.manager.update()
            self.assertIn("Сохраняется", "\n".join(logs.output))
            self.assertEqual(
                {p.name: p.read_bytes() for p in self.directory.iterdir()}, previous
            )
        self.manager.desired.unlink()
        with self.assertLogs("subscription", level="INFO") as logs:
            self.manager.update()
        self.assertIn("кешированной", "\n".join(logs.output))
        self.assertEqual(self.manager.desired.read_bytes(), previous["desired.json"])

    def test_safe_logging_and_filter_miss(self):
        for sensitive in (USER, URL, "secretValue", "SyntheticSecret", URI):
            self.body = encode(ws(sensitive))
            with self.assertLogs("subscription", level="INFO") as logs:
                self.manager.update()
            self.assertNotIn(sensitive, "\n".join(logs.output))
        before = self.manager.desired.read_bytes()
        self.manager.allowed = profile_filter("Optimal")
        self.body = encode(ws(path="/new"))
        self.manager.update()
        self.assertEqual(self.manager.desired.read_bytes(), before)


class TransportTests(unittest.TestCase):
    def test_retry_and_http_error(self):
        calls, delays = [], []

        def transient(*_):
            calls.append(True)
            if len(calls) < 3:
                raise FetchError("HTTP status 503", retry=True)
            return b"valid", None

        self.assertEqual(
            fetch(URL, {}, attempt=transient, sleep=delays.append), (b"valid", None)
        )
        self.assertEqual(len(delays), 2)
        self.assertGreater(delays[1], delays[0])

        class Fail:
            def open(self, req, timeout):
                raise HTTPError(
                    req.full_url, 503, "sensitive", HTTPMessage(), BytesIO()
                )

        with self.assertRaisesRegex(FetchError, "^HTTP status 503$") as caught:
            once(URL, {}, opener=Fail())
        self.assertTrue(caught.exception.retry)

    def test_credentials_configuration(self):
        self.assertEqual(source({"VPN_SUBSCRIPTION_URL": URL}), URL)
        with self.assertRaises(ValueError):
            source(
                {"VPN_SUBSCRIPTION_URL": URL, "VPN_SUBSCRIPTION_URL_FILE": "/secret"}
            )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "url"
            path.write_text(URL + "\n")
            self.assertEqual(source({"VPN_SUBSCRIPTION_URL_FILE": str(path)}), URL)
        with self.assertRaises(ValueError):
            headers({"VPN_SUBSCRIPTION_HEADERS": '{"X-HWID":"fake"}'})
        with self.assertRaises(FetchError):
            SameOrigin().redirect_request(
                Request(URL), None, 302, "", {}, "https://else.example.com/token"
            )
