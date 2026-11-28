FROM ghcr.io/xtls/xray-core:26.11.9 AS xray
FROM alpine:3.24
RUN apk add --no-cache ca-certificates curl iproute2 nftables python3 setpriv
RUN install -d -m 0700 /run/xray
COPY --from=xray /usr/local/bin/xray /usr/local/bin/xray
COPY entrypoint.sh healthcheck.sh profile.py setup-network.sh sidecar.py /opt/gateway/
ENTRYPOINT ["/bin/sh", "/opt/gateway/entrypoint.sh"]
