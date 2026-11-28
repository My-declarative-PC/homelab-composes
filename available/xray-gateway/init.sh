#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077

if [ ! -e .env ]; then
    (
        set -C
        {
            printf 'PUID=%s\nPGID=%s\n' "$(id -u)" "$(id -g)"
            sed '/^PUID=/d; /^PGID=/d' template.env
        } >.env
    )
fi

for dir in xray_data xray_data/config xray_data/subscription xray_data/secrets; do
    if [ ! -d "$dir" ]; then
        mode=0700
        [ "$dir" != xray_data/config ] || mode=0750
        mkdir -m "$mode" "$dir"
    fi
done
if [ ! -e xray_data/secrets/subscription-url ]; then
    (set -C; : >xray_data/secrets/subscription-url)
fi
