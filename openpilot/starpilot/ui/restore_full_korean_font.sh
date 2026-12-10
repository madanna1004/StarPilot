#!/usr/bin/env bash
# Local (Bolt EV comma 3): the stock NotoSansCJKkr-Regular.otf is a 114 KB subset with 624 of 11,172 Hangul
# syllables, so road names such as "시흥" drew "?" on the turn cards. It was replaced on 2026-12-06 with the full
# Noto Sans KR 2.004 (SIL OFL) from github.com/notofonts/noto-cjk. Fonts are not in the source backup; run this
# after an update restores the subset. Parked only.
set -euo pipefail
[ "$(cat /data/params/d/IsOffroad 2>/dev/null)" = "1" ] || { echo "car is on - aborting"; exit 1; }
URL=https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/SubsetOTF/KR/NotoSansKR-Regular.otf
SHA=69975a0ac8472717870aefeab0a4d52739308d90856b9955313b2ad5e0148d68
DST=/data/openpilot/openpilot/selfdrive/assets/fonts/NotoSansCJKkr-Regular.otf
[ "$(sha256sum "$DST" | cut -c1-64)" = "$SHA" ] && { echo "full font already installed"; exit 0; }
TMP=$(mktemp /data/.fullfont.XXXXXX)
trap 'rm -f "$TMP"' EXIT
curl -fsSL "$URL" -o "$TMP"
[ "$(sha256sum "$TMP" | cut -c1-64)" = "$SHA" ] || { echo "downloaded font hash mismatch - not installing"; exit 1; }
mkdir -p /data/backup_before_fullfont
[ -f /data/backup_before_fullfont/NotoSansCJKkr-Regular.otf ] || cp "$DST" /data/backup_before_fullfont/
cp "$TMP" "$DST"
echo "full Korean font installed; reboot the comma to load it"
