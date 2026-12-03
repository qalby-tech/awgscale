#!/usr/bin/env bash
# The Worker that watches the edges' name (EDGE_HOST of site.env), built and shipped from a Node container.
#   cloudflare/edge-watch/build.sh             types and the tests
#   cloudflare/edge-watch/build.sh deploy      ship it, only logging what it would change (DRY_RUN=1)
#   cloudflare/edge-watch/build.sh deploy live ship it, changing the records
#   cloudflare/edge-watch/build.sh tail        what it logs
# The token is read from ~/.config/awgscale/cloudflare-token (chmod 600), never put in the repo: DNS edit of the
# ZONE of site.env, and Workers Scripts edit of the account (to ship it; the Worker uses it for the DNS only).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
IMAGE=${NODE_IMAGE:-node:22-alpine}
TOKEN_FILE=${CLOUDFLARE_TOKEN_FILE:-$HOME/.config/awgscale/cloudflare-token}
CF=https://api.cloudflare.com/client/v4
run() {                   # stdin is passed on (the token to `wrangler secret put`)
    docker run --rm -i --user "$(id -u):$(id -g)" -v "$HERE":/app -w /app -e HOME=/tmp \
        -e npm_config_update_notifier=false -e WRANGLER_SEND_METRICS=false \
        ${CLOUDFLARE_API_TOKEN:+-e CLOUDFLARE_API_TOKEN} ${CLOUDFLARE_ACCOUNT_ID:+-e CLOUDFLARE_ACCOUNT_ID} "$IMAGE" "$@"
}
[ -d "$HERE/node_modules/wrangler" ] || run npm install --no-audit --no-fund >/dev/null
case "${1:-}" in
    deploy | tail)
        . "$ROOT/site.sh"
        site_env EDGE_HOST ZONE
        [ -r "$TOKEN_FILE" ] || { echo "no Cloudflare token at $TOKEN_FILE" >&2; exit 1; }
        CLOUDFLARE_API_TOKEN=$(cat "$TOKEN_FILE")
        export CLOUDFLARE_API_TOKEN
        zone=$(curl -s -m 20 "$CF/zones?name=$ZONE" -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" | jq -r '.result[0].id // empty')
        [ -n "$zone" ] || { echo "Cloudflare: zone $ZONE not found (or the token cannot read it)" >&2; exit 1; }
        CLOUDFLARE_ACCOUNT_ID=$(curl -s -m 20 "$CF/zones/$zone" -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" | jq -r '.result.account.id // empty')
        export CLOUDFLARE_ACCOUNT_ID
        if [ "$1" = tail ]; then run npx wrangler tail --format pretty; exit; fi
        dry=1
        [ "${2:-}" = live ] && dry=0
        run npx wrangler deploy --var "EDGE_HOST:$EDGE_HOST" --var "ZONE_ID:$zone" --var "DRY_RUN:$dry"
        printf '%s' "$CLOUDFLARE_API_TOKEN" | run sh -c 'npx wrangler secret put DNS_TOKEN' >/dev/null
        echo "shipped; DRY_RUN=$dry" ;;
    *)
        run npx tsc --noEmit
        run npm test ;;
esac
