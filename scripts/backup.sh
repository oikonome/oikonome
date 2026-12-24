#!/usr/bin/env bash
# Application-consistent Postgres backup for a compose-based Oikonome
# install. File-level backups (restic etc.) of a LIVE postgres data dir can
# be torn mid-write — this produces a dump that always restores.
#
# Usage:  ./scripts/backup.sh <install-dir> <backup-dir> [keep-days]
#   e.g.  /opt/oikonome/scripts/backup.sh /opt/oikonome /var/backups/oikonome 30
# Run it from cron/systemd nightly, with the backup dir OUTSIDE the install
# folder so removing the install never takes the backups with it.
set -euo pipefail
# A dump is the WHOLE database in plaintext SQL — every email, the entire
# transaction ledger, phone numbers, entity details. Only the aggregator
# tokens are encrypted at rest; nothing else is. So the dump gets the same
# owner-only treatment install.sh gives docker/.env: umask 077 means the
# gzip redirect below creates the file 0600 from its first byte (no
# world-readable window). The directory itself is the exception: it is
# created 0755 (see the mkdir below), and a directory the operator already
# made is left alone — the 0600 files inside it are protected either way.
umask 077
INSTALL=${1:?install dir}; DEST=${2:?backup dir}; KEEP=${3:-30}
# `find -mtime` takes digits alone; anything else would leave a backup that
# reports success and never prunes
case $KEEP in *[!0-9]*)
  echo "backup FAILED: keep-days must be a whole number of days, not '$KEEP'" >&2; exit 1 ;;
esac
# absolute: the lock's holder file is cleared on exit, after the cd below
INSTALL=$(cd "$INSTALL" && pwd)
# Same lock ./oikonome.sh takes around restore / reset / uninstall, so a
# scheduled dump never starts under one of them (see maint_lock there).
# Non-blocking-ish: a backup that cannot get the lock within the wait is
# skipped with a message, not run against a database being replaced.
# The skip says who holds it, because a scheduled backup that skips
# quietly every night looks exactly like one that is working — and it
# calls the lock stale only when the process that took it no longer
# holds it (scripts/maint-lock.sh has the rules).
. "$(dirname "$0")/maint-lock.sh"
maint_engine_wrappers
# the shared docker/.env reader (dotenv_get) and db_state: the dump path
# below follows the database really in use
. "$(dirname "$0")/env-file.sh"
if command -v flock >/dev/null 2>&1; then
  if ! maint_acquire "$INSTALL" "${OIKONOME_MAINT_LOCK_WAIT:-600}"; then
    SKIP=$(maint_skip_message "$INSTALL" "${OIKONOME_MAINT_LOCK_STALE_HOURS:-6}")
    printf '%s\n' "$SKIP" >&2
    # nobody may be reading a schedule's output: `./oikonome.sh status` says
    # it too, until a backup succeeds
    printf '%s: %s\n' "$(date '+%Y-%m-%d %H:%M')" "$SKIP" \
      > "$INSTALL/.backup-skipped" 2>/dev/null || true
    exit 1
  fi
  maint_holder_write "$INSTALL" backup
  trap 'maint_holder_clear "$INSTALL"' EXIT
fi
cd "$INSTALL/docker"
if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  C="docker compose"
elif command -v podman >/dev/null 2>&1 && podman compose version >/dev/null 2>&1; then
  C="podman compose"
else
  C="podman-compose"
fi
case $C in docker*) ENGINE=docker ;; *) ENGINE=podman ;; esac
DB_STATE=$(db_state . "$C" "$ENGINE")
# The folder, unlike the dumps, must be listable by the app container: when
# OIKONOME_BACKUP_DIR points the console's backup card here, compose binds
# it read-only into a container running under another uid, and a 0700
# folder reads there as "no backups at all". Names, sizes and ages are all
# the card needs; the dumps themselves stay 0600.
(umask 022; mkdir -p "$DEST")
STAMP=$(date +%Y%m%d-%H%M%S)
OUT="$DEST/oikonome-$STAMP.sql.gz"
# Dump to a name the restore picker CANNOT see, and rename into place only
# once the file has been proven whole. This script is scheduled from
# cron/systemd (docs/quickstart.md), so it races every admin-triggered
# `./oikonome.sh restore|reset|uninstall` and the in-place major-version
# migration — any of which stops the postgres container or drops the
# database out from under a running pg_dump. Both gzip and psql exit 0 on
# an empty stream, so without this a dump cut off mid-write lands under the
# newest timestamp and later "restores" cleanly over a wiped database. The
# leading dot plus the .partial suffix keeps a half-written file out of the
# `oikonome-*.sql.gz` glob the picker and `newest_backup` list.
TMP="$DEST/.oikonome-$STAMP.sql.gz.partial"
# the holder names this run only while it holds the lock
trap 'rm -f "$TMP"; maint_holder_clear "$INSTALL"' EXIT
fail() { rm -f "$TMP"; echo "backup FAILED: $*" >&2; exit 1; }

# --no-owner: dumps restore under ANY admin user (a managed provider has
# no `postgres` role — owner statements would abort ON_ERROR_STOP loads).
# External-db mode has no postgres container; dump through the
# migrate service's client tools + provider-admin DSN instead.
dump_to() {  # dump_to <path> — returns PG_DUMP's status, never gzip's.
             # gzip happily reports success on a stream that stopped
             # halfway, which is the whole failure this guards.
  local rc pgc overlay
  # What compose really uses, not what docker/.env asks for: with the
  # overlay named but left out, the household's data is in the bundled
  # database (db_state in env-file.sh).
  if [ "$DB_STATE" = mismatch ]; then
    # started with COMPOSE_FILE exported, which a schedule does not have:
    # give it to this one read-only command
    overlay=$(dotenv_get .env COMPOSE_FILE)
    COMPOSE_FILE=$overlay $C run --rm --no-deps -T migrate \
        sh -c 'exec pg_dump --no-owner "$OIKONOME_ADMIN_DSN"' \
      | gzip > "$1"
    rc=${PIPESTATUS[0]}
  elif [ "$DB_STATE" = pending ]; then
    # compose already renders the overlay, which has no postgres service to
    # exec into; the container the app still uses is reached by its label
    pgc=$(dotenv_get .env COMPOSE_PROJECT_NAME)
    pgc=$($ENGINE ps --filter "label=com.docker.compose.project=${pgc:-oikonome}" \
            --filter "label=com.docker.compose.service=postgres" \
            --format '{{.Names}}' 2>/dev/null | head -1) || pgc=""
    $ENGINE exec "$pgc" pg_dump --no-owner -U postgres oikonome \
      | gzip > "$1"
    rc=${PIPESTATUS[0]}
  elif [ "$DB_STATE" = external ]; then
    $C run --rm --no-deps -T migrate sh -c 'exec pg_dump --no-owner "$OIKONOME_ADMIN_DSN"' \
      | gzip > "$1"
    rc=${PIPESTATUS[0]}
  else
    $C exec -T postgres pg_dump --no-owner -U postgres oikonome \
      | gzip > "$1"
    rc=${PIPESTATUS[0]}
  fi
  return "$rc"
}
# `if !` is load-bearing: as a bare statement under `set -e` a failing
# pg_dump would abort the script here, skipping every check below and
# leaving the partial file behind.
if ! dump_to "$TMP"; then
  fail "pg_dump did not complete (database stopped, dropped, or unreachable?) — no backup was written"
fi
gzip -t "$TMP" 2>/dev/null || fail "the dump is not a valid gzip stream (cut off mid-write?)"
SZ=$(stat -c%s "$TMP" 2>/dev/null || stat -f%z "$TMP")
[ "$SZ" -gt 1024 ] || fail "empty dump ($SZ bytes)"
# gzip integrity only proves the container is whole — an empty dump
# compresses to a perfectly valid ~20-byte file. Require the decompressed
# stream to actually carry schema or data, the same test cmd_restore
# applies before it drops anything.
HEAD=$(gunzip -c "$TMP" 2>/dev/null | head -c 262144 || true)
case $HEAD in
  *"CREATE TABLE"*|*"COPY "*|*"INSERT INTO"*) : ;;
  *) fail "the dump contains no schema or data (no CREATE TABLE / COPY / INSERT)";;
esac
# Belt and braces on the mode: umask already made this 0600, but an
# operator running under a permissive default (or a future writer using a
# tool that ignores umask) must not silently publish the dump. Older dumps
# in DEST predate this and may still be 0644 — tighten the ones we own
# (our own oikonome-*.sql.gz naming), and
# never let a chmod failure on a file owned by someone else fail a backup
# that otherwise succeeded.
# Warn rather than abort: a destination on a filesystem with no unix
# permission bits (a vfat/exFAT drive, some network mounts — and this
# script's usage note recommends an external location) can refuse chmod,
# and a successful dump must not be thrown away over that. It does mean
# the operator has to hear about it.
chmod 600 "$TMP" 2>/dev/null || \
  echo "warning: could not restrict permissions on the dump — anyone with" \
       "access to $DEST can read every user's data" >&2
# Verified: publish it. Same directory, so the rename is atomic — the
# picker never sees a name it cannot restore.
mv -f "$TMP" "$OUT" || fail "could not move the finished dump into place"
trap 'maint_holder_clear "$INSTALL"' EXIT
rm -f "$INSTALL/.backup-skipped" 2>/dev/null || true
# Everything below stays in DEST itself: a folder inside it is somebody
# else's (dumps set aside, another install's backups).
# The trailing slash makes find enter a DEST that is a link to another disk.
find "$DEST/" -maxdepth 1 -name 'oikonome-*.sql.gz' -type f ! -perm 600 \
  -exec chmod 600 {} + 2>/dev/null || true
# Retention takes only the dumps this script names, oikonome-<date>-<time>:
# a pre-upgrade or pre-restore snapshot is the way back from that change
# (oikonome.sh thins those by its own, slower rule), and a renamed dump was kept on purpose. The newest KEEP_NEWEST stay
# whatever their age, so taking one backup after a long gap never deletes
# all the earlier ones. The stamp in the name sorts by time.
KEEP_NEWEST=3
D='[0-9][0-9]'
seen=0; pruned=0
while IFS= read -r f; do
  seen=$((seen + 1))
  [ "$seen" -gt "$KEEP_NEWEST" ] || continue
  [ -n "$(find "$f" -mtime +"$KEEP")" ] || continue
  if rm -f -- "$f"; then pruned=$((pruned + 1)); fi
done < <(find "$DEST/" -maxdepth 1 -type f \
           -name "oikonome-$D$D$D$D-$D$D$D.sql.gz" | sort -r)
# Leftovers from a run that was killed outright (SIGKILL, host reboot)
# never get their trap; they are invisible to the picker but not free.
find "$DEST/" -maxdepth 1 -name '.oikonome-*.sql.gz.partial' -mmin +720 -delete 2>/dev/null || true
[ "$pruned" -eq 0 ] || echo "pruned $pruned backup(s) older than $KEEP days"
DB_SAID=$(db_state_say "$DB_STATE" "$(data_dir_resolve . ../data/postgres)")
[ -z "$DB_SAID" ] || echo "note: $DB_SAID; that is the database this backup holds"
echo "ok: $OUT"
