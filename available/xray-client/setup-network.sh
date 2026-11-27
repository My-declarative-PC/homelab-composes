#!/bin/sh
set -eu
gateway=$1
bridge=$2

# Only the host's protected, SNATed transit can be forwarded. If the TUN
# route is lost, IP forwarding cannot fall back to the ordinary interface.
nft -f - <<EOF
add table inet xray_transit
delete table inet xray_transit
table inet xray_transit {
    chain forward {
        type filter hook forward priority filter; policy drop;
        iifname "$bridge" oifname "xray0" ip saddr $gateway meta l4proto { tcp, udp } counter accept
        iifname "xray0" oifname "$bridge" ip daddr $gateway ct direction reply ct state established counter accept
        counter drop
    }
    chain output {
        type filter hook output priority filter; policy accept;
        oifname "$bridge" ip daddr { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10,
            127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16,
            198.18.0.0/15, 224.0.0.0/3 } ct direction original drop
        oifname "$bridge" meta nfproto ipv6 drop
    }
}
EOF
# Only incoming transit and the bound health probe use this table.
ip tuntap add dev xray0 mode tun
ip -4 addr replace 198.18.0.1/32 dev xray0
ip link set dev xray0 up
ip -4 route replace default dev xray0 src 198.18.0.1 table 219
ip -4 rule del pref 21900 iif "$bridge" lookup 219 2>/dev/null || :
ip -4 rule del pref 21901 oif xray0 lookup 219 2>/dev/null || :
ip -4 rule add pref 21900 iif "$bridge" lookup 219
ip -4 rule add pref 21901 oif xray0 lookup 219
