#!/bin/sh
# This stops the specifically named *lab* gateway. Never run on production.
set -eu
[ "${XRAY_DISPOSABLE_LAB:-}" = yes ] || {
	echo "Run only on the disposable lab host: XRAY_DISPOSABLE_LAB=yes" >&2
	exit 2
}
: "${EXPECTED_VPN_IP:?set the IPv4 expected from the test VPN provider}"
cd "$(dirname "$0")"
export LAB_DNS_IPV4="${LAB_DNS_IPV4:-9.9.9.9}"
base="xray-smoke-$$"
project() {
	LAB_HTTP_PORT=$1
	export LAB_HTTP_PORT
	name=$2
	shift 2
	docker compose -p "$base-$name" "$@"
}
gateway() {
	docker compose -f ../compose.yaml --env-file ../.env -p xray-gateway-lab "$@"
}
gateway_id=$(gateway ps -q xray-client)
[ -n "$gateway_id" ]
[ "$(docker inspect -f '{{.State.Health.Status}}' "$gateway_id")" = healthy ]
stopped=0
cleanup() {
	rc=$?
	trap - EXIT
	if [ "$stopped" = 1 ]; then gateway start xray-client || :; fi
	project 18080 a down || :
	project 18081 b down || :
	project 18082 control --profile control down || :
	exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
project 18080 a up -d client
project 18081 b up -d client
project 18082 control --profile control up -d control

host_ip() {
	curl -4fsS --noproxy '*' --max-time 6 https://1.1.1.1/cdn-cgi/trace | sed -n 's/^ip=//p'
}
control_ip() {
	project 18082 control --profile control exec -T control python3 /probe.py ip
}
local_ports() {
	for port in 18080 18081; do
		curl -4fsS --noproxy '*' --retry 3 --retry-connrefused --max-time 5 \
			"http://${LAB_BIND_IP:-127.0.0.1}:$port/" >/dev/null
	done
}
get_pid() {
	docker inspect -f '{{.State.Pid}}' "$1"
}
control_before=$(host_ip)
[ -n "$control_before" ]
[ "$control_before" != "$EXPECTED_VPN_IP" ]
[ "$(control_ip)" = "$control_before" ]
a=$(project 18080 a ps -q client)
b=$(project 18081 b ps -q client)
netip='{{(index .NetworkSettings.Networks "xray-vpn").IPAddress}}'
ip_a=$(docker inspect -f "$netip" "$a")
ip_b=$(docker inspect -f "$netip" "$b")
[ -n "$ip_a" ]
[ -n "$ip_b" ]
[ "$ip_a" != "$ip_b" ]
pid_a=$(get_pid "$a")
pid_b=$(get_pid "$b")
[ "$pid_a" != "$pid_b" ]
[ "$(docker exec "$a" readlink /proc/1/ns/net)" != "$(docker exec "$b" readlink /proc/1/ns/net)" ]
project 18080 a exec -T client python3 /probe.py online "$EXPECTED_VPN_IP" "$LAB_DNS_IPV4"
project 18081 b exec -T client python3 /probe.py online "$EXPECTED_VPN_IP" "$LAB_DNS_IPV4"
local_ports

stopped=1
gateway stop xray-client
project 18080 a exec -T client python3 /probe.py offline "$LAB_DNS_IPV4"
project 18081 b exec -T client python3 /probe.py offline "$LAB_DNS_IPV4"
local_ports
[ "$(control_ip)" = "$control_before" ]
[ "$(host_ip)" = "$control_before" ]

gateway up -d --no-deps --wait --wait-timeout 120 xray-client
stopped=0
project 18080 a exec -T client python3 /probe.py online "$EXPECTED_VPN_IP" "$LAB_DNS_IPV4"
[ "$(get_pid "$a")" = "$pid_a" ]
[ "$(get_pid "$b")" = "$pid_b" ]
echo "Docker lab: independent clients, public IP, local ports, DNS, IPv6 and stop/restart passed"
