"""Keep the Docker route available and enable Xray only after a TUN probe."""

import ipaddress
import os
import signal
import subprocess
import time
from pathlib import Path

from profile import publish, read_json, working_config

TUN = "xray0"
TUN_ADDRESS = "198.18.0.1"
TABLE = "219"
MARK = "0x08000000"
XRAY_UID = "65533"
XRAY = "/usr/local/bin/xray"
ACTIVE = Path("/run/xray/active.json")
LAST_GOOD = ACTIVE.with_name("last-good.json")
DESIRED = Path("/config/desired.json")
HEALTH_URL = os.environ.get("VPN_HEALTH_URL", "https://1.1.1.1/cdn-cgi/trace")
PROBE_INTERVAL = 5
LOCAL = """
0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16
172.16.0.0/12 192.168.0.0/16 198.18.0.0/15 224.0.0.0/3
"""


def run(*argv, check=True, **kwargs):
    return subprocess.run(
        argv, check=check, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs
    ).returncode == 0


def ip(*argv, check=True):
    return run("ip", "-4", *argv, check=check)


def app_route(action, check=True):
    ip("rule", action, "pref", "21901", "fwmark", f"{MARK}/{MARK}", "lookup", TABLE, check=check)


def configure_network():
    cidrs = LOCAL + "\n" + os.environ.get("VPN_LOCAL_IPV4", "")
    networks = ipaddress.collapse_addresses(
        ipaddress.IPv4Network(cidr) for cidr in cidrs.replace(",", " ").split()
    )
    local = ", ".join(map(str, networks))
    app_route("del", check=False)
    ip("rule", "del", "pref", "21900", "oif", TUN, "lookup", TABLE, check=False)
    # The explicit interface rule lets the probe test VPN even in direct mode.
    ip("rule", "add", "pref", "21900", "oif", TUN, "lookup", TABLE)
    run(
        "nft", "-f", "-", text=True,
        input=f"""
add table ip xray_sidecar
delete table ip xray_sidecar
table ip xray_sidecar {{
    chain output {{
        type route hook output priority mangle; policy accept;
        meta skuid {XRAY_UID} return
        oifname "{TUN}" return
        ct direction reply return
        fib daddr type local return
        ip daddr {{ {local} }} return
        meta l4proto {{ tcp, udp }} meta mark set meta mark | {MARK}
    }}
}}
""",
    )


def configure_tun():
    # Xray owns the nonpersistent TUN. If it dies, the table loses its
    # route and lookups fall through to Docker even before the supervisor reacts.
    ip("addr", "replace", f"{TUN_ADDRESS}/32", "dev", TUN)
    ip("route", "replace", "default", "dev", TUN, "src", TUN_ADDRESS, "table", TABLE)


def probe():
    return run(
        "curl", "--ipv4", "--interface", f"if!{TUN}", "--noproxy", "*",
        "--proto", "=https", "--fail", "--silent", "--connect-timeout", "2",
        "--max-time", "4", "--output", "/dev/null", "--", HEALTH_URL,
        check=False,
    )


def prepare_profile():
    # The bind mount has the subscription manager's GID, which need not
    # match the application project's PGID. Do not give Xray this group.
    os.setgroups([DESIRED.parent.stat().st_gid])
    bootstrap = ipaddress.IPv4Address(os.environ.get("VPN_BOOTSTRAP_DNS", "1.1.1.1"))
    for path in (DESIRED, LAST_GOOD):
        try:
            config = working_config(read_json(path))
            # Do not depend on the application's embedded Docker resolver:
            # once tunneled it may need this very VLESS connection to resolve.
            config["dns"] = {"servers": [f"tcp+local://{bootstrap}"], "queryStrategy": "UseIPv4"}
            config["outbounds"][0]["streamSettings"]["sockopt"] = {
                "domainStrategy": "ForceIPv4",
            }
            publish(ACTIVE, config)
            if run(XRAY, "run", "-test", "-c", str(ACTIVE), check=False):
                return True
        except (OSError, ValueError, RecursionError):
            pass
    ACTIVE.unlink(missing_ok=True)
    return False


def start_xray():
    # A separate socket UID prevents the VLESS transport and its bootstrap DNS
    # from being captured. The process gets the private config on stdin.
    with ACTIVE.open("rb") as config:
        return subprocess.Popen(
            (
                "setpriv", "--reuid", XRAY_UID, "--regid", XRAY_UID, "--clear-groups",
                "--inh-caps=+net_admin", "--ambient-caps=+net_admin",
                XRAY, "run", "-format", "json", "-c", "stdin:",
            ),
            stdin=config,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


class Supervisor:
    def __init__(self):
        self.child = None
        self.routed = False
        self.stopping = False
        self.reload = False

    def stop(self, *_):
        self.stopping = True

    def request_reload(self, *_):
        self.reload = True

    def set_routed(self, enabled):
        if enabled != self.routed:
            app_route("add" if enabled else "del")
            self.routed = enabled
            print("Маршрут приложений: " + ("через Xray" if enabled else "напрямую"), flush=True)

    def stop_xray(self):
        try:
            self.set_routed(False)
        finally:
            if self.child is not None:
                if self.child.poll() is None:
                    self.child.terminate()
                    try:
                        self.child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        self.child.kill()
                        self.child.wait()
                self.child = None

    def watch(self):
        if self.child is None:
            return
        self.routed = False
        tun_ready = False
        failures = 0
        next_probe = 0
        while not (self.stopping or self.reload) and self.child.poll() is None:
            now = time.monotonic()
            if not tun_ready and ip("link", "show", "dev", TUN, check=False):
                configure_tun()
                tun_ready = True
            if tun_ready and now >= next_probe:
                if probe() and self.child.poll() is None:
                    failures = 0
                    if not self.routed:
                        publish(LAST_GOOD, read_json(ACTIVE))
                        self.set_routed(True)
                else:
                    failures += 1
                    if failures >= 2:
                        self.set_routed(False)
                next_probe = now + PROBE_INTERVAL
            time.sleep(0.5)

    def run(self):
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        signal.signal(signal.SIGHUP, self.request_reload)
        os.umask(0o077)
        print("Маршрут приложений: напрямую до готовности туннеля", flush=True)
        prepared = False
        while not self.stopping:
            if self.reload:
                self.reload = prepared = False
            try:
                configure_network()
                if not prepared:
                    prepared = prepare_profile()
                if prepared:
                    self.child = start_xray()
                    self.watch()
            except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
                print("Не удалось настроить Xray; повторяем с прямым маршрутом", flush=True)
            finally:
                try:
                    self.stop_xray()
                except (OSError, subprocess.SubprocessError):
                    # Cleanup on next initialization; the TUN route is already gone.
                    self.routed = False
            if not (self.stopping or self.reload):
                time.sleep(PROBE_INTERVAL)


if __name__ == "__main__":
    Supervisor().run()
