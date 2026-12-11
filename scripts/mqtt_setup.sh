#!/usr/bin/env bash
# Lock down the MQTT broker: a password for the laptop, one for a read-only reader and
# one per Pi, plus an access list that lets each Pi publish only its own sensor types
# and only the laptop publish tracks and alerts.
#
#   scripts/mqtt_setup.sh [--tls HOST] PI:TYPE[,TYPE] ...
#   scripts/mqtt_setup.sh --tls laptop.tailnet.ts.net adsb-pi:adsb rid-pi:remoteid,acoustic cam-pi:camera
#
# Writes config/mosquitto/ (gitignored): passwd, acl, conf.d/, credentials.txt and with
# --tls a small certificate authority and a server certificate for HOST. Passwords are
# random; credentials.txt says which goes in which machine's .env. Running it again
# makes new passwords for every user.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=config/mosquitto
TLS_HOST=""
if [ "${1:-}" = "--tls" ]; then TLS_HOST="${2:?--tls needs the host name of the broker}"; shift 2; fi
if [ $# -eq 0 ]; then sed -n '2,13p' "$0"; exit 1; fi

mkdir -p "$OUT/conf.d"
chmod 700 "$OUT"
: > "$OUT/passwd"
: > "$OUT/acl"
: > "$OUT/credentials.txt"
chmod 600 "$OUT/passwd" "$OUT/acl" "$OUT/credentials.txt"

# mosquitto_passwd hashes the passwords: from a local install, else from the broker's image.
passwd_add() {
  if command -v mosquitto_passwd >/dev/null; then
    mosquitto_passwd -b "$OUT/passwd" "$1" "$2"
  else
    docker run --rm -v "$PWD/$OUT:/out" eclipse-mosquitto:2 mosquitto_passwd -b /out/passwd "$1" "$2"
  fi
}
add_user() {  # name, then the access lines
  local name="$1"; shift
  local pw; pw="$(openssl rand -hex 16)"
  passwd_add "$name" "$pw"
  { echo "user $name"; printf '%s\n' "$@"; echo; } >> "$OUT/acl"
  printf '%-14s MQTT_USER=%s MQTT_PASSWORD=%s\n' "$name" "$name" "$pw" >> "$OUT/credentials.txt"
}

# The laptop: the server, the database writer and the bench test all use this one, and
# the public ADS-B feed script (server/ingest/adsb_feed.py) publishes as it too.
add_user tessera-server "topic read tessera/#" "topic write tessera/tracks" "topic write tessera/alerts" \
  "topic write tessera/detections/adsb"
add_user tessera-reader "topic read tessera/#"  # read-only, for anything else that just watches
for spec in "$@"; do
  name="${spec%%:*}"; types="${spec#*:}"
  lines=()
  IFS=, read -ra list <<< "$types"
  for t in "${list[@]}"; do
    case "$t" in adsb|camera|remoteid|acoustic) ;; *) echo "unknown sensor type: $t"; exit 1;; esac
    lines+=("topic write tessera/detections/$t")
  done
  add_user "$name" "${lines[@]}"
done

if [ -n "$TLS_HOST" ]; then
  C="$OUT/certs"; mkdir -p "$C"
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=Tessera CA" \
    -keyout "$C/ca.key" -out "$C/ca.crt" 2>/dev/null
  openssl req -newkey rsa:2048 -nodes -subj "/CN=$TLS_HOST" -keyout "$C/server.key" -out "$C/server.csr" 2>/dev/null
  printf 'subjectAltName=DNS:%s,DNS:localhost,IP:127.0.0.1\n' "$TLS_HOST" > "$C/san.ext"
  openssl x509 -req -in "$C/server.csr" -CA "$C/ca.crt" -CAkey "$C/ca.key" -CAcreateserial \
    -days 825 -extfile "$C/san.ext" -out "$C/server.crt" 2>/dev/null
  chmod 600 "$C"/*.key
  cat > "$OUT/conf.d/tls.conf" <<CONF
listener 8883
cafile /mosquitto/secrets/certs/ca.crt
certfile /mosquitto/secrets/certs/server.crt
keyfile /mosquitto/secrets/certs/server.key
tls_version tlsv1.2
CONF
  echo "TLS: copy $C/ca.crt to each Pi and set MQTT_TLS_CA=<its path> and MQTT_PORT=8883 in its .env"
fi

echo "Wrote $OUT/. Put each line of $OUT/credentials.txt in that machine's .env:"
cat "$OUT/credentials.txt"
echo "Then: docker compose restart mqtt"
