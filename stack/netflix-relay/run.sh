#!/bin/sh
# Run on the exit, with nginx.conf in /opt/netflix-relay: Netflix's names, asked for on 198.18.0.7:443 from the link
# to the entry only, passed on over IPv6 without opening TLS. To take it away: docker rm -f netflix-relay
set -eu
docker rm -f netflix-relay >/dev/null 2>&1 || true
exec docker run -d --name netflix-relay --restart unless-stopped --network host \
    --ulimit nofile=16384:16384 --memory 256m --log-opt max-size=5m --log-opt max-file=2 \
    --cap-drop ALL --cap-add NET_ADMIN --cap-add NET_BIND_SERVICE --cap-add SETUID --cap-add SETGID --cap-add CHOWN \
    -v /opt/netflix-relay/nginx.conf:/etc/nginx/nginx.conf:ro --entrypoint sh nginx:alpine \
    -c 'ip addr replace 198.18.0.7/32 dev lo && exec nginx -g "daemon off;"'
