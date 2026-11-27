#!/bin/sh
# Runs entirely inside disposable user, network and mount namespaces.
set -eu
if [ "${1:-}" != inside ]; then
	export PATH="/usr/sbin:/sbin:$PATH"
	exec unshare -Urnm sh "$0" inside
fi
cd "$(dirname "$0")"
mount -t tmpfs tmpfs /run
mkdir /run/netns
ip link set lo up
sysctl -qw net.ipv4.ip_forward=1
ip link add br-xray-vpn address 02:00:00:00:00:01 type bridge
ip addr add 172.28.240.1/24 dev br-xray-vpn
ip link set br-xray-vpn up

link_peer() {
	name=$1
	ip netns add "$name"
	ip -n "$name" link set lo up
	ip link add "h_$name" type veth peer name eth0 netns "$name"
	ip link set "h_$name" master br-xray-vpn up
	ip -n "$name" addr add "$2/24" dev eth0
	ip -n "$name" link set eth0 up
	ip -n "$name" route add default via 172.28.240.1
}
link_peer client 172.28.240.130
link_peer gateway 172.28.240.2
ip -n gateway addr add 93.184.216.34/32 dev lo
ip link add uplink type veth peer name remote
ip addr add 192.0.2.1/24 dev uplink
ip link set uplink up
ip netns add lan
ip link set remote netns lan
ip -n lan addr add 192.0.2.2/24 dev remote
ip -n lan addr add 93.184.216.34/32 dev remote
ip -n lan link set remote up
ip -n lan route add default via 192.0.2.1
ip route add default via 192.0.2.2
sysctl -qw net.ipv4.conf.br-xray-vpn.rp_filter=2

cat >/run/settings.json <<'EOF'
{"local_ipv4":["192.0.2.0/24"],"secondary_ipv4":["10.42.0.2"]}
EOF
python3 host.py protect /run/settings.json
python3 host.py protect /run/settings.json
ip -4 route add default via 172.28.240.2 dev br-xray-vpn metric 10 table 219

ip netns exec gateway python3 -u -c '
import socket
s = socket.socket()
s.bind(("93.184.216.34", 8080))
s.listen()
print("ready", flush=True)
c, addr = s.accept()
assert addr[0] == "172.28.240.1", addr
c.sendall(b"gateway")
' >/run/gateway.log &
listener=$!
trap 'kill "$listener" 2>/dev/null || :' EXIT
until grep -q ready /run/gateway.log 2>/dev/null; do
	kill -0 "$listener"
	sleep .05
done
ip netns exec client python3 -c '
import socket
assert socket.create_connection(("93.184.216.34", 8080), 2).recv(16) == b"gateway"
'
wait "$listener"
trap - EXIT
if [ -n "${XRAY_TEST_BIN:-}" ]; then
	. ./test-tun.sh
	test_tun
fi
ip netns exec client ping -q -c1 -W1 192.0.2.2
ip netns exec lan ping -q -c1 -W1 172.28.240.130

# Simulate a Docker-published IPv4 port and assert the original LAN source
# and reverse NAT while the actual gateway is absent.
nft -f - <<'EOF'
table ip lab_ports {
    chain prerouting {
        type nat hook prerouting priority dstnat; policy accept;
        ip daddr 192.0.2.1 tcp dport 18096 dnat to 172.28.240.130:8096
    }
}
EOF
ip netns exec client python3 -u -c '
import socket
s = socket.socket()
s.bind(("172.28.240.130", 8096))
s.listen()
print("ready")
c, peer = s.accept()
assert peer[0] == "192.0.2.2"
c.sendall(b"lan")
' >/run/lan-server.log &
listener=$!
trap 'kill "$listener" 2>/dev/null || :' EXIT
until grep -q ready /run/lan-server.log 2>/dev/null; do
	kill -0 "$listener"
	sleep .05
done
ip netns exec lan python3 -c '
import socket
assert socket.create_connection(("192.0.2.1", 18096), 2).recv(16) == b"lan"
'
wait "$listener"
trap - EXIT

# Both endpoints can use IPv6 in this isolated fixture; only forwarding
# from the protected bridge is forbidden by the host rules.
sysctl -qw net.ipv6.conf.all.forwarding=1
ip -6 addr add 2001:db8:10::1/64 dev br-xray-vpn nodad
ip -6 addr add 2001:db8:20::1/64 dev uplink nodad
ip -n client -6 addr add 2001:db8:10::2/64 dev eth0 nodad
ip -n client -6 route add default via 2001:db8:10::1
ip -n client -6 neigh replace 2001:db8:10::1 lladdr 02:00:00:00:00:01 nud permanent dev eth0
ip -n lan -6 addr add 2001:db8:20::2/64 dev remote nodad
ip -n lan -6 route add default via 2001:db8:20::1
ping -6 -q -c1 -W1 2001:db8:20::2 >/dev/null
if ip netns exec client ping -6 -q -c1 -W1 2001:db8:20::2 >/dev/null 2>&1; then
	echo "unexpected IPv6 egress" >&2
	exit 1
fi
nft list chain inet xray_vpn forward | grep -Eq 'nfproto ipv6 counter packets [1-9][0-9]*'

ip -4 route del default via 172.28.240.2 dev br-xray-vpn metric 10 table 219
ip -4 rule del pref 21900

# Deliberately remove both steering and its unreachable fallback lookup.
# The independent filter must still catch the attempted WAN egress.
blocked() {
	if ip netns exec client python3 -c '
import socket
s = socket.socket()
s.settimeout(.3)
s.connect(("93.184.216.34", 8081))
' 2>/dev/null; then
		echo "unexpected direct egress" >&2
		exit 1
	fi
}
ip netns exec lan python3 -u -c '
import socket
s = socket.socket()
s.bind(("93.184.216.34", 8081))
s.listen()
print("ready", flush=True)
s.accept()
' >/run/remote.log &
listener=$!
trap 'kill "$listener" 2>/dev/null || :' EXIT
until grep -q ready /run/remote.log 2>/dev/null; do
	kill -0 "$listener"
	sleep .05
done
blocked
grep_drop() {
	nft list chain inet xray_vpn client_forward | grep -Eq 'counter packets [1-9][0-9]* bytes [0-9]+ drop'
}
grep_drop
ip link add h_other type veth peer name eth1 netns client
ip addr add 10.42.0.1/24 dev h_other
ip link set h_other up
ip -n client addr add 10.42.0.2/24 dev eth1
ip -n client link set eth1 up
ip -n client route replace default via 10.42.0.1 dev eth1
python3 host.py protect /run/settings.json # Reset counters as well.
blocked
grep_drop
echo "Routing, symmetric SNAT, LAN DNAT, IPv6 and independent egress guard passed"
