FROM ghcr.io/xtls/xray-core:26.11.9@sha256:9812e382e229e9ed63fd179bf1a4e3fe244c12ff3ae4fd8128745d79c87575ab AS xray
FROM alpine:3.24
RUN apk add --no-cache ca-certificates curl iproute2 nftables python3
COPY --from=xray /usr/local/bin/xray /usr/local/bin/xray
COPY entrypoint.sh healthcheck.sh profile.py setup-network.sh /opt/gateway/
ENTRYPOINT ["/bin/sh", "/opt/gateway/entrypoint.sh"]
