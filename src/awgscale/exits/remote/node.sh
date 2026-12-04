#!/usr/bin/env bash
# Runs ON an exit server the panel manages: the node agent (awgscale-node), which
# pulls the exit's state from control over its own link. In three calls:
#   node.sh facts     the release, iptables, and the fingerprint of IMAGE (if given)
#                     when the exit has it (the image itself is sent by the exits service)
#   node.sh request   the node's key (made once, never leaves the exit) and a
#                     certificate request for CN=$INDEX
#   node.sh install   the signed certificate, control's CA and the settings, then
#                     the container — recreated only when its image or settings changed
# Env: IMAGE (install; facts: optional); INDEX (request); CERT_B64, CA_B64, CONTROL_URL, MODE (install).
set -euo pipefail
D=/etc/awgscale-node
STATE=/var/lib/awgscale-node
FW=/etc/exit-firewall.conf
NAME=awgscale-node
# an image is told from another by its layers and its environment (as stack/deploy.sh tells them)
print_of() { docker image inspect -f '{{json .RootFS.Layers}} {{json .Config.Env}}' "$1" 2>/dev/null | sha256sum | cut -c1-16; }
case "${1:-}" in
    facts)
        IMAGE=${IMAGE:-}
        . /etc/os-release
        command -v docker >/dev/null || { echo "@@ERR на сервере нет Docker"; exit 1; }
        echo "@@RELEASE ${VERSION_ID:-}"
        echo "@@IPTABLES $(iptables --version 2>/dev/null || echo none)"
        if [ -n "$IMAGE" ] && docker image inspect "$IMAGE" >/dev/null 2>&1; then echo "@@PRINT $(print_of "$IMAGE")"; else echo "@@PRINT none"; fi
        echo "@@OK" ;;
    request)
        : "${INDEX:?}"
        command -v openssl >/dev/null || { echo "@@ERR на сервере нет openssl"; exit 1; }
        mkdir -p $D && chmod 700 $D
        umask 077
        [ -s $D/node.key ] || openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out $D/node.key 2>/dev/null \
            || { echo "@@ERR ключ узла не создан"; exit 1; }
        csr=$(openssl req -new -key $D/node.key -subj "/CN=$INDEX" 2>/dev/null) || { echo "@@ERR запрос сертификата не создан"; exit 1; }
        echo "@@CSR $(printf '%s\n' "$csr" | base64 -w0)"
        echo "@@OK" ;;
    install)
        : "${IMAGE:?}" "${CERT_B64:?}" "${CA_B64:?}" "${CONTROL_URL:?}" "${MODE:?}"
        host=$(iptables --version 2>/dev/null || echo none)
        image=$(docker run --rm --network none --entrypoint iptables "$IMAGE" --version 2>/dev/null || echo none)
        [ "$host" = "$image" ] || { echo "@@ERR iptables в образе агента узла ($image) не тот, что на сервере ($host) — агент не запущен"; exit 1; }
        [ -s $D/node.key ] || { echo "@@ERR ключа узла нет — запрос сертификата не делался"; exit 1; }
        umask 077
        # checked beside the ones in use, and only then put in their place: a refused one never replaces a working one
        printf '%s' "$CERT_B64" | base64 -d > $D/node.crt.new
        printf '%s' "$CA_B64" | base64 -d > $D/ca.crt.new
        [ "$(openssl x509 -noout -pubkey -in $D/node.crt.new 2>/dev/null)" = "$(openssl pkey -pubout -in $D/node.key)" ] \
            || { rm -f $D/node.crt.new $D/ca.crt.new; echo "@@ERR сертификат не от ключа этого узла"; exit 1; }
        openssl verify -CAfile $D/ca.crt.new $D/node.crt.new >/dev/null 2>&1 || { rm -f $D/node.crt.new $D/ca.crt.new; echo "@@ERR сертификат узла не подписан CA control"; exit 1; }
        mv -f $D/ca.crt.new $D/ca.crt
        mv -f $D/node.crt.new $D/node.crt
        printf 'NODE_CONTROL_URL=%s\nNODE_MODE=%s\n' "$CONTROL_URL" "$MODE" > $D/node.env
        mkdir -p $STATE && chmod 700 $STATE
        # mounted by itself into the container: it must be a file before the mount, or Docker makes a directory of it
        [ -d $FW ] && { echo "@@ERR $FW — каталог, а не файл"; exit 1; }
        [ -e $FW ] || ( umask 022; : > $FW )
        # the shape of `docker run` below: a change of its flags must make a running agent be made anew
        want="$(docker image inspect -f '{{.Id}}' "$IMAGE") $(sha256sum < $D/node.env | cut -c1-16) run2"
        if [ "$(docker inspect -f '{{index .Config.Labels "awgscale.node"}} {{.State.Running}}' $NAME 2>/dev/null)" = "$want true" ]; then
            echo "@@OK агент узла уже запущен с этим образом и настройками"; exit 0
        fi
        docker rm -f $NAME >/dev/null 2>&1 || true
        docker run -d --name $NAME --restart unless-stopped --network host --read-only --tmpfs /tmp --tmpfs /run \
            --cap-drop ALL --cap-add NET_ADMIN --cap-add NET_RAW --cap-add NET_BIND_SERVICE --security-opt no-new-privileges --memory 160m \
            --log-opt max-size=1m --log-opt max-file=3 --env-file $D/node.env --label "awgscale.node=$want" \
            -v $D:$D:ro -v $STATE:$STATE -v /etc/amnezia/amneziawg:/etc/amnezia/amneziawg -v $FW:$FW \
            -v /usr/local/sbin/exit-firewall.sh:/usr/local/sbin/exit-firewall.sh:ro -v /usr/bin/awg:/usr/bin/awg:ro \
            "$IMAGE" python -m awgscale.node >/dev/null
        sleep 2
        [ "$(docker inspect -f '{{.State.Running}}' $NAME 2>/dev/null)" = true ] \
            || { echo "@@ERR контейнер агента узла не запустился: $(docker logs $NAME 2>&1 | tail -2 | tr '\n' ' ' | cut -c1-200)"; exit 1; }
        echo "@@OK агент узла запущен ($MODE)" ;;
    *) echo "@@ERR facts | request | install"; exit 1 ;;
esac
