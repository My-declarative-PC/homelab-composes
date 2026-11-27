#!/bin/sh
set -eu
export PYTHONDONTWRITEBYTECODE=1
[ "$(cat /proc/1/comm)" = xray ]
[ -s /run/xray/active.json ]
ip -4 -o addr show up dev xray0 | grep -q '198\.18\.0\.1/32'
ip -4 route show table 219 | grep -q '^default dev xray0 '
ip -4 rule show | grep -q 'iif vpn0 lookup 219'
ip -4 rule show | grep -q 'oif xray0 lookup 219'
curl --ipv4 --interface 'if!xray0' --noproxy '*' --proto '=https' \
	--fail --silent --connect-timeout 4 --max-time 10 --output /dev/null "$VPN_HEALTH_URL"
python3 /opt/gateway/profile.py snapshot /run/xray/active.json /run/xray/last-good.json
