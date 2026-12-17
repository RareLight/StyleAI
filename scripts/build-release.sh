#!/bin/bash

set -e
cd ~/Documents/Coding/StyleAI

OUT="dist/release/$(date +%Y%m%d-%H%M%S)"
ZIP="StyleAI-macos-arm64-local-signed.zip"

bash scripts/build-local-release.sh \
--version local-signed --output "$OUT"

cd "$OUT"
shasum -a 256 -c "$ZIP.sha256"
ditto -x -k "$ZIP" StyleAI
open StyleAI
