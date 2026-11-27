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
sh /opt/gateway/setup-network.sh "$gateway" "$bridge"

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
