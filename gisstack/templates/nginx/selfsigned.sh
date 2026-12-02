#!/bin/sh
# gisstack: self-signed certificate for the Nginx web server (tls = internal).   usage: selfsigned.sh <dir> <host>
# Only ever (re)writes a certificate this script made itself (marker file); anything else found in <dir> is left alone.
set -eu
dir="$1"; host="$2"
crt="$dir/fullchain.pem"; key="$dir/privkey.pem"; mark="$dir/.gisstack-selfsigned"
mkdir -p "$dir"
chmod 700 "$dir"
if [ -e "$crt" ] || [ -e "$key" ]; then
  [ -f "$mark" ] || exit 0
  if [ "$(cat "$mark")" = "$host" ] && [ -s "$key" ] && openssl x509 -in "$crt" -noout -checkend 2592000 >/dev/null 2>&1; then exit 0; fi
fi
case "$host" in
  *[!0-9.]*) san="DNS:$host" ;;
  *) san="IP:$host" ;;
esac
( umask 077
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 825 -subj "/CN=gisstack" -addext "subjectAltName=$san" \
    -keyout "$key.new" -out "$crt.new" >/dev/null 2>&1 ) || { echo "cannot create a self-signed certificate for $host (is openssl installed?)" >&2; exit 1; }
rm -f "$crt" "$key"
mv "$key.new" "$key"; mv "$crt.new" "$crt"
chmod 644 "$crt"
printf '%s' "$host" > "$mark"
echo "self-signed certificate for $host created in $dir"
