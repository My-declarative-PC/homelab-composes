#!/bin/sh
# Tests real Docker processes and permissions, without a bridge or Internet.
set -eu
uid=$(id -u)
gid=$(id -g)
root=$(mktemp -d "${TMPDIR:-/tmp}/xray-startup.XXXXXXXX")
cid=
cleanup() {
	if [ -n "$cid" ]; then docker rm -f "$cid" >/dev/null 2>&1 || :; fi
	rm -f "$root/config/desired.json" "$root/subscription/cache.json" \
		"$root/subscription/servers.json" "$root/subscription/state.json"
	rmdir "$root/config" "$root/subscription" "$root"
}
trap cleanup EXIT
install -d -m 0750 "$root/config"
install -d -m 0700 "$root/subscription"

# Feed synthetic bytes to the worker inside the real, unprivileged image.
publish() {
	docker run --rm -i --network none --read-only --user "$uid:$gid" \
		--cap-drop ALL --security-opt no-new-privileges \
		--mount "type=bind,source=$root/config,target=/config" \
		--mount "type=bind,source=$root/subscription,target=/subscription" \
		--entrypoint python3 "${MANAGER_IMAGE:-xray-build-check-xray-subscription-manager}" \
		- "$1" <<'PY'
import json
import sys
from main import Manager

profile = {
    "remarks": "Synthetic profile",
    "outbounds": [{
        "protocol": "vless",
        "settings": {"address": "example.com", "port": 443,
                     "id": "00000000-0000-4000-8000-000000000001", "encryption": "none"},
        "streamSettings": {"network": "ws", "security": "tls",
                           "wsSettings": {"path": sys.argv[1]}, "tlsSettings": {"fingerprint": "chrome"}},
    }],
}
Manager("https://example.com/", {}, retrieve=lambda *_: (json.dumps(profile).encode(), None)).update()
PY
}

cid=$(docker run -d --network none --read-only --user "0:$gid" \
	--cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges \
	--device /dev/net/tun:/dev/net/tun \
	--sysctl net.ipv4.ip_forward=1 --sysctl net.ipv4.conf.all.rp_filter=0 \
	--sysctl net.ipv4.conf.default.rp_filter=0 --sysctl net.ipv6.conf.all.disable_ipv6=1 \
	--mount "type=bind,source=$root/config,target=/config,readonly" \
	--tmpfs /run/xray:mode=0700 -e VPN_BRIDGE_GATEWAY=172.28.240.1 \
	"${GATEWAY_IMAGE:-xray-build-check-xray-client}")
docker exec "$cid" sh -c 'test ! -e /run/xray/active.json'
publish /first
wait_xray() {
	for attempt in 1 2 3 4 5 6 7 8 9 10 11 12; do
		if docker exec "$cid" sh -c '[ "$(cat /proc/1/comm)" = xray ]' 2>/dev/null; then
			return 0
		fi
		sleep 1
	done
	docker logs "$cid" >&2
	return 1
}
pid() { docker inspect --format '{{.State.Pid}}' "$cid"; }
active() { docker exec "$cid" sha256sum /run/xray/active.json; }
wait_xray
first_pid=$(pid)
first_sum=$(active)
first_desired=$(sha256sum "$root/config/desired.json")
publish /second
[ "$(sha256sum "$root/config/desired.json")" != "$first_desired" ]
[ "$(pid)" = "$first_pid" ]
[ "$(active)" = "$first_sum" ]
docker restart "$cid" >/dev/null
wait_xray
[ "$(pid)" != "$first_pid" ]
[ "$(active)" != "$first_sum" ]
docker exec "$cid" grep -q '"/second"' /run/xray/active.json
echo "Docker without a network: first subscription, unchanged PID and active snapshot, manual restart passed"
