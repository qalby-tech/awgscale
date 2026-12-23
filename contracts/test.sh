#!/usr/bin/env bash
# The till's tests, in containers: the compiler and Foundry come from their official images. Nothing live is touched.
set -euo pipefail
cd "$(dirname "$0")"
[ -d lib/openzeppelin-contracts ] || git clone -q --depth 1 -b v5.7.0 https://github.com/OpenZeppelin/openzeppelin-contracts lib/openzeppelin-contracts
[ -d lib/forge-std ] || { git clone -q https://github.com/foundry-rs/forge-std lib/forge-std; git -C lib/forge-std checkout -q 429be6ed31a005436cf769b5919680a53d3cefac; }
SOLC=$(mktemp -d); trap 'rm -rf "$SOLC"' EXIT
made=$(docker create ethereum/solc:0.8.28); docker cp -q "$made:/usr/bin/solc" "$SOLC/solc"; docker rm "$made" >/dev/null
docker run --rm --network none -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/w" -v "$SOLC/solc:/solc:ro" -w /w --entrypoint forge ghcr.io/foundry-rs/foundry:stable test --offline --use /solc --isolate -vv
# what the page publishes (Till.bin) is what this source compiles to
python3 -c 'import json; assert open("Till.bin").read().strip() == json.load(open("out/Till.sol/Till.json"))["bytecode"]["object"][2:], "Till.bin is not the compiled source"; print("Till.bin: ok")'
