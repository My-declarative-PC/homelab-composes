#!/usr/bin/env python3
"""Own only the xray_vpn nftables table, one IP rule and its route table."""

import ipaddress
import json
import subprocess
import sys

TABLE = "219"
PREF = "21900"
MARK = "0x8000000"
MASKED_MARK = f"{MARK}/{MARK}"
NETWORK = "xray-vpn"
BRIDGE = "br-xray-vpn"
CONFIG = "/etc/xray-vpn/host.json"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def load(path):
    with open(path, encoding="utf-8") as file:
        settings = json.load(file)
    if settings.keys() - {
        "subnet",
        "bridge_gateway",
        "xray_address",
        "local_ipv4",
        "secondary_ipv4",
        "local_dns_ipv4",
    }:
        raise ValueError("unknown host setting")
    subnet = ipaddress.IPv4Network(settings.get("subnet", "172.28.240.0/24"))
    gateway = ipaddress.IPv4Address(settings.get("bridge_gateway", "172.28.240.1"))
    xray = ipaddress.IPv4Address(settings.get("xray_address", "172.28.240.2"))
    if gateway == xray or any(
        ip not in subnet or ip in (subnet.network_address, subnet.broadcast_address)
        for ip in (gateway, xray)
    ):
        raise ValueError("invalid bridge or Xray address")
    local = [ipaddress.IPv4Network(item) for item in settings.get("local_ipv4", [])]
    if any(net.prefixlen < 8 for net in local):
        raise ValueError("local prefixes must be explicit (/8 or narrower)")
    secondary = [
        ipaddress.IPv4Address(item) for item in settings.get("secondary_ipv4", [])
    ]
    if any(ip in subnet for ip in secondary):
        raise ValueError("secondary addresses must be outside xray-vpn")
    dns = [ipaddress.IPv4Address(item) for item in settings.get("local_dns_ipv4", [])]
    if any(ip not in subnet and not any(ip in net for net in local) for ip in dns):
        raise ValueError("trusted local DNS must be in an allowed local subnet")
    return subnet, gateway, xray, local, secondary, dns


def rules(settings):
    subnet, gateway, xray, local, secondary, dns = settings

    def members(items):
        return ", ".join(str(item) for item in sorted(set(items)))

    # Forward and input are independent of the prerouting marking chain.
    # Never allow external forwarding just because a packet has the mark:
    # also check the current output interface and resolved next hop.
    transitions = f"""
        ct state invalid counter drop
        ct direction reply ip daddr @local4 ct state {{ established, related }} return
        ip daddr @trusted_dns udp dport 53 return
        ip daddr @trusted_dns tcp dport 53 return
        ip daddr @local4 udp dport {{ 53, 853 }} counter drop
        ip daddr @local4 tcp dport {{ 53, 853 }} counter drop
        ip daddr @local4 return
    """
    # Clear only our mark bit on protected flows; leave other rules' bits
    # untouched. Run after Docker DNAT so that hairpin LAN connections stay LAN.
    return f'''
add table inet xray_vpn
delete table inet xray_vpn
table inet xray_vpn {{
    set local4 {{ type ipv4_addr; flags interval; auto-merge; elements = {{ {members([subnet, *local])} }}; }}
    set secondary4 {{ type ipv4_addr; {"elements = { " + members(secondary) + " };" if secondary else ""} }}
    set trusted_dns {{ type ipv4_addr; {"elements = { " + members(dns) + " };" if dns else ""} }}

    chain mark_transit {{
        meta mark set meta mark & 0xf7ffffff
        ip daddr @local4 return
        fib daddr type local return
        ct direction original meta l4proto {{ tcp, udp }} meta mark set meta mark | {MARK}
    }}
    chain classify {{
        type filter hook prerouting priority -90; policy accept;
        iifname "{BRIDGE}" ip saddr {subnet} ip saddr != {{ {gateway}, {xray} }} jump mark_transit
    }}
    chain client_forward {{
        {transitions}
        iifname "{BRIDGE}" oifname "{BRIDGE}" meta mark & {MARK} == {MARK} rt ip nexthop {xray} counter return
        counter drop
    }}
    chain client_input {{
        {transitions}
        counter drop
    }}
    chain forward {{
        type filter hook forward priority -10; policy accept;
        iifname "{BRIDGE}" meta nfproto ipv6 counter drop
        iifname "{BRIDGE}" ct direction reply ct mark & {MARK} == {MARK} return
        iifname "{BRIDGE}" ip saddr != {subnet} counter drop
        iifname "{BRIDGE}" ip saddr {subnet} ip saddr != {{ {gateway}, {xray} }} jump client_forward
        ip saddr @secondary4 jump client_forward
    }}
    chain input {{
        type filter hook input priority -10; policy accept;
        iifname "{BRIDGE}" meta nfproto ipv6 counter drop
        iifname "{BRIDGE}" ip saddr != {subnet} counter drop
        iifname "{BRIDGE}" ip saddr {subnet} ip saddr != {{ {gateway}, {xray} }} jump client_input
        ip saddr @secondary4 jump client_input
    }}
    chain no_redirects {{
        type filter hook output priority -10; policy accept;
        oifname "{BRIDGE}" icmp type redirect counter drop
    }}
    chain symmetric_transit {{
        type nat hook postrouting priority 90; policy accept;
        oifname "{BRIDGE}" ip saddr {subnet} meta mark & {MARK} == {MARK} rt ip nexthop {xray} ct mark set ct mark | {MARK} snat ip to {gateway}
    }}
}}
'''


def ensure_policy():
    current = [
        rule
        for rule in json.loads(
            run("ip", "-j", "-4", "rule", "show", capture_output=True).stdout
        )
        if str(rule.get("priority")) == PREF
    ]
    if current:
        rule = current[0]
        if (
            len(current) != 1
            or rule.get("fwmark") != MARK
            or rule.get("fwmask") != MARK
            or str(rule.get("table")) != TABLE
            or rule.get("src") != "all"
        ):
            raise ValueError("reserved IP rule priority is already in use")
    else:
        run(
            "ip",
            "-4",
            "rule",
            "add",
            "pref",
            PREF,
            "fwmark",
            MASKED_MARK,
            "lookup",
            TABLE,
        )
    run(
        "ip",
        "-4",
        "route",
        "replace",
        "unreachable",
        "default",
        "metric",
        "32760",
        "table",
        TABLE,
    )


def connect(settings):
    subnet, gateway, xray, *_ = settings
    data = json.loads(
        run("docker", "network", "inspect", NETWORK, capture_output=True).stdout
    )[0]
    expected = {"Subnet": str(subnet), "Gateway": str(gateway)}
    if (
        data["Driver"] != "bridge"
        or data["Internal"]
        or data["EnableIPv6"]
        or data["Options"].get("com.docker.network.bridge.name") != BRIDGE
        or data["Options"].get("com.docker.network.bridge.enable_icc") == "false"
        or not any(
            all(item.get(k) == v for k, v in expected.items())
            for item in data["IPAM"]["Config"]
        )
    ):
        raise ValueError("xray-vpn does not match the protected bridge definition")
    # The host is both ingress and egress for client transit; do not advertise
    # Xray as a next hop to clients via ICMP redirects.
    run("sysctl", "-qw", f"net.ipv4.conf.{BRIDGE}.send_redirects=0")
    # The VPN returns packets with remote source addresses over this bridge.
    # Loose reverse-path validation is needed here, not on the uplink.
    run("sysctl", "-qw", f"net.ipv4.conf.{BRIDGE}.rp_filter=2")
    run(
        "ip",
        "-4",
        "route",
        "replace",
        "default",
        "via",
        str(xray),
        "dev",
        BRIDGE,
        "onlink",
        "metric",
        "10",
        "table",
        TABLE,
    )


def create_network(settings):
    subnet, gateway, xray, *_ = settings
    exists = (
        subprocess.run(
            ["docker", "network", "inspect", NETWORK],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode
        == 0
    )
    if not exists:
        # Reserve the bottom half for static addresses incl. the gateway.
        if subnet.prefixlen > 27:
            raise ValueError("use a /27 or larger subnet")
        allocation = list(subnet.subnets(prefixlen_diff=1))[1]
        if xray in allocation:
            raise ValueError(
                "use a /27 or larger subnet with the Xray address in the lower half"
            )
        run(
            "docker",
            "network",
            "create",
            "--driver",
            "bridge",
            "--subnet",
            str(subnet),
            "--ip-range",
            str(allocation),
            "--gateway",
            str(gateway),
            "--opt",
            f"com.docker.network.bridge.name={BRIDGE}",
            NETWORK,
        )
    connect(settings)


def remove():
    # Refuse removal while a client could be relying on this table for safety.
    output = run(
        "docker", "network", "ls", "--format", "{{.Name}}", capture_output=True
    ).stdout
    if NETWORK in output.splitlines():
        raise ValueError(
            "remove the xray-vpn network after detaching all VPN clients first"
        )
    run("ip", "-4", "rule", "del", "pref", PREF, "fwmark", MASKED_MARK, "lookup", TABLE)
    run("ip", "-4", "route", "flush", "table", TABLE)
    run("nft", "delete", "table", "inet", "xray_vpn")


def main():
    action = sys.argv[1]
    if action == "remove":
        remove()
        return
    settings = load(sys.argv[2] if len(sys.argv) == 3 else CONFIG)
    if action == "render":
        print(rules(settings))
    elif action in ("protect", "create", "connect"):
        run("nft", "-f", "-", input=rules(settings))
        ensure_policy()
        if action == "create":
            create_network(settings)
        elif action == "connect":
            connect(settings)
    else:
        raise ValueError("use render, protect, create, connect or remove")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError, IndexError) as error:
        sys.exit(f"xray-vpn: {error}")
