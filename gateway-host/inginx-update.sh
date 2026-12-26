#!/usr/bin/env bash
# Updates inginx to a release, with backup and rollback. Run as root.
#
#   inginx-update.sh update                 back up, install, check; rolls the binary back if a check fails
#   inginx-update.sh rollback DIR           restore the binary of backup DIR, keep the database
#   inginx-update.sh rollback DIR --with-db restore binary and database; loses what was written since the backup
#
# A rollback keeps the database by default, because new versions so far only added
# columns and tables. Check the changelog before going back.
set -euo pipefail

VERSION="${VERSION:-}"
BIN="${BIN:-/usr/local/bin/inginx}"
STATE="${STATE:-/var/lib/inginx}"
DB="${DB:-$STATE/inginx.db}"
UNIT="${UNIT:-/etc/systemd/system/inginx.service}"
BACKUPS="${BACKUPS:-/root}"
URL="${URL:-http://127.0.0.1:8080}"
RELEASE="https://github.com/overcuriousity/inginx/releases/download/$VERSION"

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
sum() { sha256sum "$1" | cut -d' ' -f1; }

# sql FILE STATEMENT; read-only for the live database, rows as a|b
sql() {
  python3 - "$1" "$2" <<'PY'
import sqlite3, sys
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=30)
for row in c.execute(sys.argv[2]):
    print("|".join("" if v is None else str(v) for v in row))
PY
}

counts() {
  for t in api_keys models backends settings; do say "$t $(sql "$DB" "SELECT count(*) FROM $t")"; done
}

serving() {
  for _ in $(seq 1 15); do
    if systemctl is-active --quiet inginx &&
      [ "$(curl -s -o /dev/null -m 5 -w '%{http_code}' "$URL/admin/login")" = 200 ]; then
      return 0
    fi
    sleep 1
  done
  return 1
}

rollback() {
  local dir="$1" with_db="${2:-}"
  [ -f "$dir/inginx" ] || die "$dir holds no inginx binary"
  if [ "$with_db" = --with-db ]; then
    [ -f "$dir/inginx.db" ] || die "$dir holds no database"
    [ "$(sql "$dir/inginx.db" 'PRAGMA integrity_check')" = ok ] || die "the database copy is damaged, nothing changed"
  fi
  systemctl stop inginx
  install -m 0755 "$dir/inginx" "$BIN"
  if [ "$with_db" = --with-db ]; then
    # The replaced database stays beside the backup.
    local kept
    kept="$dir/replaced-$(date -u +%Y%m%dT%H%M%SZ)"
    mkdir -m 700 "$kept"
    for f in "$DB" "$DB-wal" "$DB-shm"; do
      if [ -e "$f" ]; then mv "$f" "$kept/"; fi
    done
    install -m "$(stat -c %a "$kept/$(basename "$DB")")" \
      -o "$(stat -c %u "$kept/$(basename "$DB")")" -g "$(stat -c %g "$kept/$(basename "$DB")")" \
      "$dir/inginx.db" "$DB"
    say "replaced database kept in $kept"
  fi
  systemctl reset-failed inginx || true
  systemctl start inginx
  serving || die "inginx does not answer after the rollback; see: journalctl -u inginx -n 50"
  say "rolled back, sha256 $(sum "$BIN")"
}

update() {
  [ -n "$VERSION" ] || die "which version? VERSION=v2026.12.9 $0 update"
  [ "$(uname -m)" = x86_64 ] || die "this script expects x86_64"
  for c in curl python3 sha256sum systemctl; do command -v "$c" >/dev/null || die "missing command: $c"; done
  [ -f "$DB" ] || die "no database at $DB"

  local dir need free
  stage="$(mktemp -d)" # global: the EXIT trap runs outside this function
  trap 'rm -rf "${stage:?}"' EXIT
  say "downloading $VERSION"
  curl -fsSL -o "$stage/inginx-x86_64-linux" "$RELEASE/inginx-x86_64-linux" || die "release $VERSION not found"
  curl -fsSL -o "$stage/inginx-x86_64-linux.sha256" "$RELEASE/inginx-x86_64-linux.sha256" || die "no checksum published"
  (cd "$stage" && sha256sum -c --quiet inginx-x86_64-linux.sha256) || die "checksum mismatch"
  if [ "$(sum "$stage/inginx-x86_64-linux")" = "$(sum "$BIN")" ]; then
    say "$VERSION is already installed"
    return
  fi

  dir="$BACKUPS/inginx-backup-$(date -u +%Y%m%dT%H%M%SZ)"
  need=$(($(stat -c %s "$DB") / 1024))
  free=$(df --output=avail -k "$BACKUPS" | tail -1)
  [ "$free" -gt "$need" ] || die "not enough space in $BACKUPS: ${free} KiB free, up to ${need} KiB needed"
  mkdir -m 700 "$dir"
  cp -p "$BIN" "$dir/inginx"
  if [ -f "$UNIT" ]; then cp -p "$UNIT" "$dir/"; fi
  if [ -f "$STATE/inginx.toml" ]; then cp -p "$STATE/inginx.toml" "$dir/"; fi
  sql "$DB" "VACUUM INTO '$dir/inginx.db'"
  [ "$(sql "$dir/inginx.db" 'PRAGMA integrity_check')" = ok ] || die "the database copy is damaged, nothing changed"
  counts > "$dir/counts"
  say "backup in $dir"

  # From here on, any failure puts the old binary back.
  trap 'rm -rf "${stage:?}"; say "update failed, rolling back"; rollback "'"$dir"'"' EXIT
  systemctl stop inginx
  install -m 0755 "$stage/inginx-x86_64-linux" "$BIN"
  systemctl start inginx
  serving || die "inginx does not answer; see: journalctl -u inginx -n 50"
  counts | diff "$dir/counts" - || die "row counts changed"
  sql "$DB" "SELECT count(*) FROM queues" >/dev/null || die "the new tables are missing"
  trap 'rm -rf "${stage:?}"' EXIT

  say "$VERSION is running, sha256 $(sum "$BIN")"
  say "concurrency limit per backend: $(sql "$DB" "SELECT name, coalesce(max_concurrent, 'unlimited') FROM backends" | paste -sd' ')"
  say "to undo: $0 rollback $dir"
}

[ "$(id -u)" -eq 0 ] || die "run as root"
case "${1:-}" in
  update) update ;;
  rollback) [ -n "${2:-}" ] || die "which backup? rollback DIR [--with-db]"; rollback "$2" "${3:-}" ;;
  *) die "usage: $0 update | rollback DIR [--with-db]" ;;
esac
