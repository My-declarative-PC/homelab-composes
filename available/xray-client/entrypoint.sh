#!/bin/sh
set -eu
umask 077
export PYTHONDONTWRITEBYTECODE=1

runtime=/run/xray
profile=/opt/gateway/profile.py
gateway=$(python3 "$profile" address "$VPN_BRIDGE_GATEWAY")
bridge=vpn0
rm -f "$runtime/active.json"
install -m 0700 -d "$runtime"

# Only the host's protected, SNATed transit can be forwarded. If the TUN
# route is lost, IP forwarding cannot fall back to the ordinary interface.
nft -f - <<EOF
table inet xray_transit {
    chain forward {
        type filter hook forward priority filter; policy drop;
        iifname "$bridge" oifname "xray0" ip saddr $gateway meta l4proto { tcp, udp } accept
        iifname "xray0" oifname "$bridge" ip daddr $gateway ct direction reply ct state established accept
    }
    chain output {
        type filter hook output priority filter; policy accept;
        oifname "$bridge" ip daddr { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10,
            127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16,
            198.18.0.0/15, 224.0.0.0/3 } drop
        oifname "$bridge" meta nfproto ipv6 drop
    }
}
EOF
# iproute2 policy rules apply only to incoming transit and the bound health
# probe. The main table remains available for the VPN transport and bootstrap.
ip tuntap add dev xray0 mode tun
ip -4 addr add 198.18.0.1/32 dev xray0
ip link set dev xray0 up
ip -4 route replace default dev xray0 src 198.18.0.1 table 219
ip -4 rule add pref 21900 iif "$bridge" lookup 219
ip -4 rule add pref 21901 oif xray0 lookup 219

valid() {
	/usr/local/bin/xray run -test -c "$1" >/dev/null 2>&1
}

printf '%s\n' 'Xray: waiting for a valid startup profile'
while :; do
	if python3 "$profile" generate /config/desired.json "$runtime/active.json" && valid "$runtime/active.json"; then
		break
	fi
	if valid "$runtime/last-good.json" &&
		python3 "$profile" snapshot "$runtime/last-good.json" "$runtime/active.json"; then
		printf '%s\n' 'Xray: desired profile missing or invalid; using last-good at startup'
		break
	fi
	rm -f "$runtime/active.json"
	sleep 10
done
exec /usr/local/bin/xray run -c "$runtime/active.json"
