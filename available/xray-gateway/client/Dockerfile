FROM ghcr.io/xtls/xray-core:26.11.9 AS xray
FROM alpine:3.24
RUN apk add --no-cache ca-certificates curl iproute2 nftables python3 setpriv
RUN install -d -m 0700 /run/xray
COPY --from=xray /usr/local/bin/xray /usr/local/bin/xray
COPY profile.py sidecar.py /opt/gateway/
ENV PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python3", "/opt/gateway/sidecar.py"]
