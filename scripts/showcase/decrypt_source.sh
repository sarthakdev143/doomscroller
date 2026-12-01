#!/usr/bin/env bash
# Decrypt a showcase source on the runner and prove it is the pinned file.
#
#   SHOWCASE_SOURCE_KEY=... bash scripts/showcase/decrypt_source.sh <encrypted> <out.mp4> <sha256> <bytes>
#
# The asset was made with `openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass file:<keyfile>` (base64 text,
# no newline). A secret pasted or piped on Windows can pick up a trailing newline, or lose the UTF-8 byte-order mark a
# PowerShell-written key file starts with, or the carriage return `-pass file:` keeps from a CRLF line, so the key
# is tried as set, with whitespace stripped, with a BOM in front or removed, and with a trailing carriage return.
# Only a decryption whose size and sha256 match the edit list counts: a wrong key passes openssl's padding check
# about one time in 256. Nothing here prints the key; on failure it prints only its shape.
set -uo pipefail
enc="$1"; out="$2"; want_sha="$3"; want_bytes="$4"
key="${SHOWCASE_SOURCE_KEY:-}"
if [ -z "$key" ]; then
  echo "::error title=Missing repository secret::add SHOWCASE_SOURCE_KEY under Settings > Secrets and variables > Actions"
  exit 1
fi
stripped=$(printf '%s' "$key" | tr -d ' \t\r\n')
bom=$(printf '\357\273\277')
cr=$(printf '\r')

attempt() {
  SHOWCASE_TRY="$1" openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in "$enc" -out "$out" \
    -pass env:SHOWCASE_TRY 2>/dev/null || return 1
  [ "$(stat -c %s "$out")" = "$want_bytes" ] && [ "$(sha256sum "$out" | cut -d' ' -f1)" = "$want_sha" ]
}

for label in "as set" "whitespace stripped" "with a byte-order mark" "without a byte-order mark" \
             "with a trailing carriage return"; do
  case "$label" in
    "as set") pw="$key" ;;
    "whitespace stripped") pw="$stripped" ;;
    "with a byte-order mark") pw="$bom$stripped" ;;
    "without a byte-order mark") pw="${stripped#"$bom"}" ;;
    *) pw="$stripped$cr" ;;
  esac
  if attempt "$pw"; then
    echo "decrypted and verified (key $label): $want_bytes bytes, sha256 $want_sha"
    exit 0
  fi
done
rm -f "$out"
if [[ "$stripped" =~ ^[A-Za-z0-9+/=_-]+$ ]]; then charset="base64 characters only"; else charset="not only base64 characters"; fi
if [ "${#key}" != "${#stripped}" ]; then spaces="had whitespace"; else spaces="no whitespace"; fi
echo "::error title=Cannot decrypt the source::SHOWCASE_SOURCE_KEY (${#stripped} characters, $charset, $spaces) does not open the release asset into the pinned file. Re-set the secret from the exact key file used with openssl enc."
exit 1
