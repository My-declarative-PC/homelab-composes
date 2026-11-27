# Sourced by test-host.sh, after the isolated IPv4 topology is ready.
test_tun() (
	set -eu
	cd /run
	fixture=$OLDPWD
	client_dir=$(dirname "$fixture")
	pids=
	trap 'for pid in $pids; do kill "$pid" 2>/dev/null || :; done; wait' EXIT
	ip -n gateway addr del 93.184.216.34/32 dev lo
	ip -n lan link set lo up
	ip -n lan addr add 93.184.216.35/32 dev lo
	link_peer second 172.28.240.131
	ip netns exec gateway sysctl -qw net.ipv4.ip_forward=1
	ip netns exec gateway sysctl -qw net.ipv4.conf.all.rp_filter=0 net.ipv4.conf.default.rp_filter=0
	ip netns exec gateway sh "$client_dir/setup-network.sh" 172.28.240.1 eth0

	openssl req -x509 -newkey rsa:2048 -noenc -days 1 -subj /CN=transport.example.test \
		-addext 'subjectAltName=DNS:transport.example.test,IP:93.184.216.35' \
		-keyout key.pem -out cert.pem >/dev/null 2>&1
	python3 "$fixture/test-tun.py" configs
	python3 "$client_dir/profile.py" generate desired.json /run/active.json
	ip netns exec lan python3 "$fixture/test-tun.py" serve >/run/peer.log 2>&1 &
	pids="$pids $!"
	ip netns exec lan "$XRAY_TEST_BIN" run -c /run/server.json >/run/server.log 2>&1 &
	server_pid=$!
	pids="$pids $server_pid"
	ip netns exec gateway env SSL_CERT_FILE=/run/cert.pem \
		"$XRAY_TEST_BIN" run -c /run/active.json >/run/xray.log 2>&1 &
	gateway_pid=$!
	pids="$pids $gateway_pid"
	test_url=https://93.184.216.35:8443/
	nft -f - <<EOF
table inet observed {
    chain wan {
        type filter hook forward priority 30; policy accept;
        oifname "uplink" ip daddr 93.184.216.35 counter
    }
}
EOF
	fetch() {
		ip netns exec "$1" curl --cacert /run/cert.pem --noproxy '*' \
			-fsS --connect-timeout 1 --max-time 2 "$test_url"
	}
	# Test a probe with the gateway's healthcheck routing requirements first.
	attempts=0
	until ip netns exec gateway curl --cacert /run/cert.pem --noproxy '*' \
		--interface 'if!xray0' -fsS --connect-timeout 1 --max-time 2 "$test_url" >/dev/null 2>&1; do
		attempts=$((attempts + 1))
		if [ "$attempts" -ge 12 ]; then
			cat /run/peer.log /run/server.log /run/xray.log >&2
			exit 1
		fi
	done
	if [ "$(fetch client)" != "через VPN" ]; then
		nft list table inet xray_vpn >&2
		ip netns exec gateway nft list table inet xray_transit >&2
		cat /run/xray.log >&2
		exit 1
	fi
	[ "$(fetch second)" = "через VPN" ]
	ip netns exec client python3 "$fixture/test-tun.py" udp
	kill "$server_pid"
	wait "$server_pid" || :
	if fetch client >/dev/null 2>&1; then
		echo "traffic succeeded after test VPN server stopped" >&2
		exit 1
	fi
	kill -0 "$gateway_pid"
	kill "$gateway_pid"
	wait "$gateway_pid" || :
	if fetch client >/dev/null 2>&1; then
		echo "TUN traffic succeeded after Xray stopped" >&2
		exit 1
	fi
	ip link del h_gateway
	if fetch second >/dev/null 2>&1; then
		echo "traffic succeeded after gateway disconnect" >&2
		exit 1
	fi
	nft list chain inet observed wan | grep -q 'counter packets 0 bytes 0'
	echo "Native TUN: two clients, UDP/53, server and gateway stop, zero direct packets"
)
