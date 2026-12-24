#!/usr/bin/env bash
# Migrate a bundled-Postgres data folder across a MAJOR version in place.
#
#   scripts/pg-major-migrate.sh <install-dir>
#
# A data folder written by an older major can't be opened by the newer
# server image (postgres crash-loops on "database files are incompatible
# with server"). When the folder's PG_VERSION differs from the major the
# compose file pins, this dumps everything (roles included — the app/admin
# roles keep their passwords; the app's own nightly dump has no roles) with
# the OLD image, loads the dump into a NEW folder beside the data folder
# (through the stack's own postgres service), checks that everything arrived, and
# only then swaps the two folders. The old one is kept as a rollback point.
#
# No server of this script ever opens the data folder itself. Nothing would
# stop a second one from doing the same: postmaster.pid holds a process id,
# which is 1 in every container, and the shared memory it names is private
# to each container, so both servers start and between them ruin the files.
# The old major therefore reads a COPY, in a container that ends when this
# script does, however that happens.
#
# The data folder therefore always holds a whole cluster. A run that stops
# anywhere (an error, Ctrl-C, a dropped session, a power cut) leaves the old
# one in place, still at the old major, so the next run sees there is work
# to do and starts over. The folder names carry the state, beside the data
# folder:
#   <data>.pgNN-reading    the old major's copy while it is dumped; discarded
#   <data>.pgNN-loading    a copy being filled; never complete, discarded
#   <data>.pgNN-verified   complete and checked, waiting to be swapped in
#                          (or, when what is in it is an older major than NN,
#                          the old cluster, just swapped out)
#   <data>.pgNN-verified.ids  which cluster is which: the identifiers of the
#                          old one and of the checked copy
#   <data>.set-aside-<stamp>  a database found in place of either, kept
#   <data>.pgNN-<stamp>    the old cluster, kept after the swap
#   <data>.pgNN-to-MM-<stamp>.sql (.log)  the dump being loaded
#
# Exit 0 when nothing needed doing or the migration succeeded; non-zero
# with the old cluster intact otherwise. Called by
# install.sh on every install/upgrade and by deploy scripts
# that bring a stack up with a plain `compose up`. External/managed
# databases are never touched; which one the app really uses is asked of
# compose and the app's container, not read off docker/.env (db_state in
# env-file.sh).
set -euo pipefail
# The dump this writes is pg_dumpall output: every database in plaintext SQL
# — the whole ledger, every email and phone number — plus the `ALTER ROLE …
# PASSWORD` lines carrying the postgres/oikonome_app/oikonome_admin
# credentials. It is kept on disk whenever a step after it fails, so its
# lifetime is not bounded by this run. Same treatment scripts/backup.sh
# gives the identical artifact: umask 077 means the redirect creates it 0600
# from its first byte, with no world-readable window to race. It also makes
# the fresh data folder below 0700, which is what a PGDATA has to be anyway
# (postgres refuses to start on a group/world-accessible one).
umask 077
ROOT=${1:?install dir}
# both may be given relative to where this was started, so before the cd
SCRIPTS=$(cd "$(dirname "$0")" && pwd)
ROOT_ABS=$(cd "$ROOT" && pwd)
cd "$ROOT_ABS/docker"
say()  { printf "  %s\n" "$*"; }
die()  { printf "  ERROR: %s\n" "$*" >&2; exit 1; }
# dotenv_get / data_dir_resolve / pg_data_version: .env read the way
# compose reads it, so this looks at the folder postgres actually mounts
. "$SCRIPTS/env-file.sh"

if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1 9>&-; then
  ENGINE=docker; COMPOSE="docker compose"
elif command -v podman >/dev/null 2>&1 && podman compose version >/dev/null 2>&1 9>&-; then
  ENGINE=podman; COMPOSE="podman compose"
else
  ENGINE=podman; COMPOSE="podman-compose"
fi
# Descriptor 9 is the maintenance lock, this script's own or the caller's.
# Under podman a container's monitor process inherits every descriptor of
# the command that started it and lives as long as the container: one left
# running by a killed upgrade would hold the lock against every later
# upgrade and backup. So everything below that runs the engine closes it,
# call by call rather than with maint_engine_wrappers: a trap that fires
# inside such a function writes into the call's own redirection, and what an
# interrupted upgrade has to say would be lost.

# rootless podman maps host uid to the container's postgres uid via
# compose.override.yaml; on rootful docker the folder belongs to the
# container's uid. A passwordless sudo is used when there is one; without
# it the moves below still work (they rename entries of the parent folder,
# which the operator owns), and the version is read through a container.
SUDO=""
[ "$ENGINE" = docker ] && [ "$(id -u)" != 0 ] && command -v sudo >/dev/null \
  && sudo -n true 2>/dev/null && SUDO="sudo -n"

ABS_DATA=$(data_dir_resolve "$PWD" ../data/postgres)

# The maintenance lock every whole-database operation shares (backup.sh,
# restore, reset, uninstall). Without it a scheduled backup can connect
# during the reload: the reload's DROP DATABASE then fails on the open
# connection and stops the upgrade, or the backup dumps a half-loaded
# database that passes every check and becomes the newest "good" backup.
# Taken only when there is something to do, so an ordinary upgrade
# never waits on a backup. A caller that already holds it (oikonome.sh's
# maint_lock) says so in OIKONOME_MAINT_LOCK_HELD — re-opening the file
# here would wait on that caller's own lock.
LOCKED=""
take_lock() {
  [ -z "$LOCKED" ] || return 0
  LOCKED=1
  [ "${OIKONOME_MAINT_LOCK_HELD:-}" != "$ROOT_ABS" ] || return 0
  command -v flock >/dev/null 2>&1 || return 0
  . "$SCRIPTS/maint-lock.sh"
  maint_acquire "$ROOT_ABS" "${OIKONOME_MAINT_LOCK_WAIT:-600}" \
    || die "a backup/restore/reset is still running on this instance — wait for it, then re-run the upgrade (nothing was changed)"
  # say who holds it, so a backup waiting behind a long migration names
  # the migration rather than whoever held the lock last
  maint_holder_write "$ROOT_ABS" pg-major-migrate
  trap 'maint_holder_clear "$ROOT_ABS"' EXIT
}

# containers_on DIR [-a] — the running containers (-a: the stopped ones too)
# that mount exactly DIR, one name a line. Fails when the engine can't say.
containers_on() {
  local dir=$1 all=${2:-} ids out
  for _ in 1 2 3 4 5 6 7 8; do
    ids=$($ENGINE ps $all --format '{{.ID}}' 2>/dev/null 9>&-) || return 1
    [ -n "$ids" ] || return 0
    # a container that ended in between fails the whole question: ask again
    if out=$($ENGINE container inspect --format \
               '{{.Name}}{{range .Mounts}}{{"\t"}}{{.Source}}{{end}}' $ids 2>/dev/null 9>&-); then
      # Docker Desktop reports a host path as its VM sees it
      printf '%s\n' "$out" | DIR=$dir awk -F'\t' '{
        for (i = 2; i <= NF; i++) {
          src = $i; sub(/^\/host_mnt/, "", src)
          if (src == ENVIRON["DIR"]) { sub(/^\//, "", $1); print $1; break }
        } }'
      return 0
    fi
    sleep 0.3
  done
  return 1
}
# Readers of this data folder that a killed upgrade left. Earlier versions
# of this script read the folder itself, from a container that outlived the
# script and carries only the name.
leftover_readers() {
  { $ENGINE ps -a --filter "label=oikonome.pgmig=$ABS_DATA" --format '{{.Names}}' 2>/dev/null 9>&- || true
    containers_on "$ABS_DATA" -a | grep '^oikonome-pgmig-' || true; } | sort -u
}
# Killed, never asked to stop: a server that shuts down writes a checkpoint,
# and if another one has the same folder open that is one more overwrite.
stop_leftovers() {
  local c
  for c in $(leftover_readers); do
    $ENGINE kill -s KILL "$c" >/dev/null 2>&1 9>&- || true
    $ENGINE rm -f "$c" >/dev/null 2>&1 9>&- || true
  done
  [ -z "$(leftover_readers)" ]
}
# Before anything else, and so before every way out of here: the caller
# starts the app's own server on this folder next.
if [ -n "$(leftover_readers)" ]; then
  take_lock
  ON_IT=$(containers_on "$ABS_DATA" || true)
  LEFT=$(leftover_readers | tr '\n' ' ')
  stop_leftovers || die "an earlier Postgres upgrade was killed and its database container (${LEFT% }) can't be removed — nothing else was done. Remove it ('$ENGINE rm -f ${LEFT% }') before starting the app, then re-run the upgrade."
  say "Removed ${LEFT% }, left by a Postgres upgrade that was killed."
  if printf '%s\n' "$ON_IT" | grep -q '^oikonome-pgmig-' \
     && printf '%s\n' "$ON_IT" | grep . | grep -qv '^oikonome-pgmig-'; then
    say "WARNING: it had $ABS_DATA open at the same time as the app's own database server, which can damage the database. If the database does not start, or an upgrade cannot read it, restore your last backup."
  fi
fi

DB_STATE=$(db_state "$PWD" "$COMPOSE" "$ENGINE" 9>&-)
case $DB_STATE in
  bundled|ignored) : ;;      # the app uses the folder this script looks after
  pending)
    # compose has no server of its own for it any more, and the app is about
    # to be started on the other database
    say "Note: $(db_state_say "$DB_STATE" "$ABS_DATA"). It is not upgraded: the next start uses the external one."
    exit 0 ;;
  mismatch)
    die "$(db_state_say "$DB_STATE" "$ABS_DATA") — nothing was changed. Run this the way the instance was started, with COMPOSE_FILE set in the environment." ;;
  *)
    # "external" is also what db_state answers when neither compose nor a
    # container could say. A database in the folder is then not passed over.
    if BUNDLED=$(bundled_db_present "$PWD") \
       && [ "$(db_rendered "$PWD" "$COMPOSE" 9>&-)" != external ] \
       && [ "$(db_container_on "$PWD" "$ENGINE" 9>&-)" != external ]; then
      die "docker/.env names an external database, but there is one in $BUNDLED too and it could not be told which the app uses — nothing was changed. Check that '$COMPOSE config' works in $PWD, then re-run the upgrade."
    fi
    exit 0 ;;
esac

# The bundled postgres is built from the base_image compose.yaml names
# (docker/postgres/Dockerfile), under a tag that stays the same across
# majors — so that line, not the image tag, says which major this release runs.
WANT=$(grep -oE 'base_image: docker.io/library/postgres:[0-9]+' compose.yaml | head -1 | grep -oE '[0-9]+$')
[ -n "$WANT" ] || exit 0
# "No cluster here" (a fresh install) and "a cluster this user cannot read"
# are different answers: the second must stop the upgrade, because starting
# the new major on an old folder leaves postgres crash-looping.
# A folder this user cannot open is read through a container. It only reads
# one file, so any postgres image will do: the one this install already
# built when there is one (nothing pulled), else the base.
PROBE_IMG="docker.io/library/postgres:${WANT}-alpine"
OURS="oikonome-postgres:${COMPOSE_PROJECT_NAME:-$(dotenv_get .env COMPOSE_PROJECT_NAME)}"
[ "$OURS" != "oikonome-postgres:" ] || OURS=oikonome-postgres:local
if [ -e "$ABS_DATA" ] && ! { [ -r "$ABS_DATA" ] && [ -x "$ABS_DATA" ]; }; then
  $ENGINE image inspect "$OURS" >/dev/null 2>&1 9>&- && PROBE_IMG=$OURS
fi
read_have() {
  HAVE=$(pg_data_version "$ABS_DATA" "$ENGINE" "$PROBE_IMG" 9>&-) && return 0
  die "can't read which Postgres version wrote $ABS_DATA (its files belong to the database container and a probe container could not read them either) — nothing was changed. Check that $ENGINE can run containers, or re-run the upgrade as root."
}
# The verified copy an earlier run made but did not get to rename in, if any.
verified_copy() {
  local v
  for v in "$ABS_DATA".pg*-verified; do
    [ -e "$v" ] && printf '%s\n' "$v" && return 0
  done
  return 0
}
# cluster_id DIR — the identifier initdb gave the cluster in DIR, kept for
# its life: the first 8 bytes of its control file. A version says nothing
# about which database it is, this does. Prints nothing when there is no
# cluster; fails when there is one and it can't be read.
cluster_id() {
  local id
  [ -e "$1" ] || return 0
  if [ -r "$1" ] && [ -x "$1" ]; then
    [ -e "$1/PG_VERSION" ] || return 0
  fi
  if [ -r "$1/global/pg_control" ]; then
    id=$(od -An -t u8 -N 8 "$1/global/pg_control" 2>/dev/null) || return 2
  else
    id=$($ENGINE run --rm --network none --security-opt label=disable \
      --entrypoint sh -v "$1":/d:ro "$PROBE_IMG" \
      -c 'if [ -e /d/PG_VERSION ]; then od -An -tu8 -N8 /d/global/pg_control; else echo none; fi' \
      2>/dev/null 9>&-) || return 2
  fi
  id=$(printf '%s' "$id" | tr -d ' \t\r\n')
  case $id in
    none) return 0 ;;
    ""|0|*[!0-9]*) return 2 ;;
  esac
  printf '%s\n' "$id"
}
# The dumps this script has written for this data folder: one path a line,
# regular files with exactly the names it gives them. The first form carries
# the folder's own name, because two instances can keep their folders side
# by side. Earlier versions wrote the second, which is only known to be this
# instance's inside its own install folder.
own_dumps() {
  local parent f
  parent=$(dirname "$ABS_DATA")
  for f in "$ABS_DATA".pg*-to-*.sql "$ABS_DATA".pg*-to-*.sql.log \
           "$parent"/pg*-to-*.sql "$parent"/pg*-to-*.sql.log; do
    [ -f "$f" ] && [ ! -L "$f" ] || continue
    case $f in
      "$ABS_DATA".*) : ;;
      *) [ "$parent" = "$(canon_path "$PWD/../data")" ] || continue ;;
    esac
    [[ $f =~ (^|[./])pg[0-9]+-to-[0-9]+-[0-9]{8}-[0-9]{6}\.sql(\.log)?$ ]] || continue
    printf '%s\n' "$f"
  done
}
# drop_dumps [KEEP] — delete them, except KEEP and its log. Only called once
# a whole cluster made from (or newer than) every one of them is on disk.
drop_dumps() {
  local f
  own_dumps | while IFS= read -r f; do
    case $f in "${1:-/}"|"${1:-/}.log") continue ;; esac
    rm -f "$f" || say "Couldn't delete $f. It holds your whole database in plain text: delete it by hand."
  done
}
# Nothing to migrate, but a dump is here: a run killed right after its swap
# leaves one. The old folder it kept has the dump's own stamp, which proves
# that swap; without it the dump might be somebody's last copy, so it is
# named and left.
settle_dumps() {
  local f stamp left=""
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    left="$left${left:+, }$f"
    stamp=${f%.log}; stamp=${stamp%.sql}; stamp=$(printf '%s' "$stamp" | grep -oE '[0-9]{8}-[0-9]{6}$')
    if ls -d "$ABS_DATA".pg*-"$stamp" >/dev/null 2>&1; then drop_dumps; return 0; fi
  done <<EOF
$(own_dumps)
EOF
  [ -z "$left" ] || say "Left by an earlier Postgres upgrade: $left. It holds your whole database in plain text (only you can read it); delete it once you don't need it."
}
read_have
VERIFIED=$(verified_copy)
if [ -z "$VERIFIED" ]; then
  [ -n "$HAVE" ] || exit 0
  [ "$HAVE" != "$WANT" ] || { settle_dumps; rm -f "$ABS_DATA".pg*-verified.ids; exit 0; }
fi

take_lock
# whoever held the lock may have been this same migration
read_have
VERIFIED=$(verified_copy)

# bounded COMMAND… — run an engine command that only starts or stops things,
# for at most OIKONOME_PG_ENGINE_WAIT seconds. Compose can wait for ever on a
# container that will never be up; an upgrade that hangs with the app stopped
# says nothing to anyone. Its output is in $SAID. In the background, so an
# interruption is acted on at once. 124 when the time ran out.
SAID=""
BG=""
BG_OUT=""
WAIT_MAX=${OIKONOME_PG_ENGINE_WAIT:-300}
kill_tree() {
  local k
  for k in $(pgrep -P "$1" 2>/dev/null || true); do kill_tree "$k"; done
  kill "$1" 2>/dev/null || true
}
bounded() {
  local out end rc=0
  out=$(mktemp "${TMPDIR:-/tmp}/oikonome-pgmig-XXXXXX") || { SAID="no temporary file could be made"; return 1; }
  BG_OUT=$out
  "$@" >"$out" 2>&1 </dev/null 9>&- &
  BG=$!
  end=$((SECONDS + WAIT_MAX))
  while kill -0 "$BG" 2>/dev/null; do
    if [ "$SECONDS" -ge "$end" ]; then
      kill_tree "$BG"; rc=124; break
    fi
    sleep 0.2
  done
  if [ "$rc" = 124 ]; then
    wait "$BG" 2>/dev/null || true
    SAID="it did not finish in $WAIT_MAX seconds"
  else
    wait "$BG" || rc=$?
    # some compose versions echo the container's whole command line
    SAID=$(grep -viE 'password|secret|key|token' "$out" | grep . | tail -3 | cut -c1-300 || true)
  fi
  BG=""
  rm -f "$out"
  return "$rc"
}
# stack_db FORMAT — the stack's database containers, stopped ones too
stack_db() {
  local proj
  proj=${COMPOSE_PROJECT_NAME:-$(dotenv_get .env COMPOSE_PROJECT_NAME)}
  $ENGINE ps -a --filter "label=com.docker.compose.project=${proj:-oikonome}" \
    --filter "label=com.docker.compose.service=postgres" \
    --format "$1" 2>/dev/null 9>&-
}
# stack_down — stop the stack and remove its containers, so that nothing has
# a data folder open and compose does not take up an old container (whose
# folder is another one) or the services that wait on it. `down`, because
# podman-compose has no `rm`. What counts is that no database container is
# left; the reason is in $SAID when one is.
stack_down() {
  local rc=0 left
  bounded $COMPOSE down || rc=$?
  left=$(stack_db '{{.Names}}') \
    || { SAID="'$ENGINE ps' failed"; return 1; }
  [ -n "$left" ] || return 0
  SAID="$left is still there${SAID:+ ($SAID)}"
  return 1
}

# swap_in COPY — rename COPY to the data folder, which is absent or empty by
# now. rmdir, never rm: a folder with anything in it stops the swap (and mv
# onto a folder that exists would put COPY inside it).
swap_in() {
  if [ -e "$ABS_DATA" ]; then $SUDO rmdir "$ABS_DATA" || return 1; fi
  $SUDO mv "$1" "$ABS_DATA"
}

# exchange A B — swap two folders in one step, so there is no moment without
# a database at B: a stack started then (a reboot) would create an empty one.
# Fails, having changed nothing, where the system or filesystem has no such
# call.
exchange() {
  $SUDO python3 - "$1" "$2" 2>/dev/null <<'PY'
import ctypes, os, sys
a, b = (os.fsencode(p) for p in sys.argv[1:3])
libc = ctypes.CDLL(None, use_errno=True)
if sys.platform == "darwin":
    rc = libc.renamex_np(a, b, ctypes.c_uint(2))             # RENAME_SWAP
else:
    rc = libc.renameat2(-100, a, -100, b, ctypes.c_uint(2))  # RENAME_EXCHANGE
sys.exit(1 if rc else 0)
PY
}

# safe_in DIR MAJOR — where the database is, called safe only when it is
# there to be read
safe_in() {
  if [ "$(pg_data_version "$1" "$ENGINE" "$PROBE_IMG" 9>&- || true)" = "$2" ]; then
    printf '%s' "YOUR DATABASE IS SAFE in $1"
  else
    printf '%s' "Your database should be in $1, but it can't be read there. Don't start the app before you have looked"
  fi
}

# An earlier run stopped at its last step. What to do is decided by which
# cluster is where, never by a version or by a folder being there: between
# the renames a plain `up -d` or a reboot makes a new, empty database, and
# that has a version like any other. Every folder here may be the only copy
# of the data, so none is deleted, except a checked copy while the very
# database it was made from is still in place.
STALE=""
if [ -n "$VERIFIED" ]; then
  COPY_MAJOR=${VERIFIED##*.pg}; COPY_MAJOR=${COPY_MAJOR%-verified}
  LOOK="Nothing was changed, and nothing may be deleted: your data is in one of $ABS_DATA, $VERIFIED and the folders beside them. Don't start the app before you have looked"
  OLD_ID=""; NEW_ID=""
  [ ! -r "$VERIFIED.ids" ] || read -r OLD_ID NEW_ID < "$VERIFIED.ids" || true
  COPY_ID=$(cluster_id "$VERIFIED") || COPY_ID="?"
  HERE_ID=$(cluster_id "$ABS_DATA") || HERE_ID="?"
  if [ -z "$OLD_ID" ] || [ -z "$NEW_ID" ] || [ -z "$COPY_ID" ] || [ "$COPY_ID$HERE_ID" != "${COPY_ID%\?}${HERE_ID%\?}" ]; then
    die "an earlier Postgres upgrade stopped at its last step, and it can't be told which database is in which folder. $LOOK."
  fi
  if [ "$COPY_ID" = "$NEW_ID" ] && [ "$HERE_ID" = "$OLD_ID" ]; then
    # Before the swap. The old database is in place, and may have been used
    # since: the copy is made again below, and this one deleted there.
    STALE=$VERIFIED
  else
    say "An earlier Postgres upgrade stopped at its last step — finishing it…"
    # Whatever was started since has the wrong folder or the wrong image,
    # and compose may go on using such a container.
    stack_down || die "couldn't stop the stack to finish it: $SAID. $LOOK, then re-run the upgrade."
    ON_IT=$(containers_on "$ABS_DATA") || die "$ENGINE didn't say which containers have the database open. $LOOK."
    [ -z "$ON_IT" ] || die "$ABS_DATA is still open in: $(printf '%s' "$ON_IT" | tr '\n' ' '). Stop that, then re-run the upgrade. Nothing was changed."
    NOW=$(date +%Y%m%d-%H%M%S)
    if [ "$COPY_ID" = "$NEW_ID" ] && [ "$HERE_ID" != "$NEW_ID" ]; then
      # between the renames: the old folder is aside, the copy is not in yet
      if [ -n "$HERE_ID" ]; then
        ASIDE="$ABS_DATA.set-aside-$NOW"
        $SUDO mv "$ABS_DATA" "$ASIDE" || die "couldn't rename $ABS_DATA. $LOOK."
        say "Another database had been started at $ABS_DATA since. It is kept at $ASIDE: anything entered into it is there and not in your ledger. Delete it if it is only the empty one a start makes."
      fi
      swap_in "$VERIFIED" \
        || die "couldn't rename $VERIFIED to $ABS_DATA — $(safe_in "$VERIFIED" "$COPY_MAJOR"). Rename it by hand, then re-run the upgrade."
      say "Your database, moved to Postgres $COPY_MAJOR, is in place. The old one is kept beside it as $ABS_DATA.pg<major>-<date> — delete it once you're happy."
    elif [ "$COPY_ID" = "$OLD_ID" ] && [ -n "$HERE_ID" ]; then
      # after the swap: this is the old cluster, still under the copy's name
      COPY_HAS=$(pg_data_version "$VERIFIED" "$ENGINE" "$PROBE_IMG" 9>&- || true)
      KEPT="$ABS_DATA.pg${COPY_HAS:-old}-$NOW"
      $SUDO mv "$VERIFIED" "$KEPT" || die "couldn't rename $VERIFIED (your old database folder) to $KEPT. Your database is in place at $ABS_DATA."
      say "It is finished: the new database is in place. Old folder kept at $KEPT — delete it once you're happy."
    else
      die "the database in $VERIFIED is not one that upgrade knew, or there is none in $ABS_DATA. $LOOK."
    fi
    rm -f "$VERIFIED.ids"
    drop_dumps
    read_have
    if [ "$HAVE" = "$WANT" ]; then
      # that run may not have got to giving the new image its name
      $COMPOSE build postgres >/dev/null 2>&1 9>&- \
        || die "your Postgres $WANT database is in place at $ABS_DATA, but its image couldn't be built. Run '$COMPOSE build postgres' in $PWD to see why, then re-run the upgrade."
    fi
  fi
fi
[ -n "$HAVE" ] || exit 0
[ "$HAVE" != "$WANT" ] || exit 0

# is_mount DIR — true when a filesystem is mounted on DIR itself
is_mount() {
  if [ -r /proc/self/mountinfo ]; then
    DIR=$1 awk '{ gsub(/\\040/, " ", $5); if ($5 == ENVIRON["DIR"]) on = 1 }
                END { exit !on }' /proc/self/mountinfo
  else
    df -P "$1" 2>/dev/null | DIR=$1 awk '
      NR == 2 { sub(/^.*[0-9]% +/, ""); if ($0 == ENVIRON["DIR"]) on = 1 } END { exit !on }'
  fi
}
# The last step renames the folder. Whatever would stop that is found now,
# not after the app has been down for the whole dump and load.
if is_mount "$ABS_DATA"; then
  die "$ABS_DATA is where a disk or volume is mounted, and such a folder can't be renamed, which is how the upgraded database is put in place — nothing was changed and the app still runs. Stop the app, move the database into a folder on that disk, set OIKONOME_DATA_DIR in docker/.env to that folder, start the app, then re-run the upgrade."
fi
if [ -z "$SUDO" ] && ! [ -w "$(dirname "$ABS_DATA")" ]; then
  die "$(dirname "$ABS_DATA") can't be written to by $(id -un), and the upgraded database is made there — nothing was changed and the app still runs. Re-run the upgrade as a user who can."
fi
say "Database folder is Postgres $HAVE; this release runs Postgres $WANT."
say "Migrating in place (dump with $HAVE → reload into $WANT)…"
# The old cluster is read by a server of its own major, as the user the
# stack's own server runs as: the mapping is the one compose gives the
# postgres service. install.sh writes keep-id into docker/compose.override.yaml,
# but an operator's own file may do without it, and then the folder belongs to
# another uid that a mapped container cannot open. Tried while the stack still
# runs, so a folder it can't read (or an image it can't pull) changes nothing.
OLD_IMG="docker.io/library/postgres:${HAVE}-alpine"
USERNS=""
if [ "$ENGINE" = podman ]; then
  USERNS=$($COMPOSE config 2>/dev/null 9>&- | awk '
    /^  [^ ]/ { on = ($1 == "postgres:") }
    on && $1 == "userns_mode:" { gsub(/["\047]/, "", $2); print "--userns=" $2; exit }' || true)
fi
# OURS is the image's name in compose.yaml; an operator's own file can say
# another, and then nothing done to ours changes what compose starts.
IMAGE=$($COMPOSE config 2>/dev/null 9>&- | awk '
  /^  [^ ]/ { on = ($1 == "postgres:") }
  on && $1 == "image:" { gsub(/["\047]/, "", $2); print $2; exit }' || true)
OWN_NAME=""
case $IMAGE in
  "$OURS"|"localhost/$OURS") OWN_NAME=yes ;;
  ?*) OWN_NAME=no ;;
esac
# The new cluster is made by the stack's own postgres service, pointed at
# another folder through OIKONOME_DATA_DIR. An operator's own compose file
# can mount a fixed folder instead; the database is then the one in there,
# and this folder an old leftover. Compared without white space, because
# compose may fold a long line. Where compose can't render, the server is
# asked once it is up.
RENDERED=$(OIKONOME_DATA_DIR="$ABS_DATA.pg${WANT}-loading" $COMPOSE config 2>/dev/null 9>&- | tr -d ' \n' || true)
case $RENDERED in
  *"$(printf '%s' "$ABS_DATA.pg${WANT}-loading" | tr -d ' ')"*) : ;;
  *:/var/lib/postgresql*)
    die "there is a Postgres $HAVE database in $ABS_DATA, but the app's database server is given another folder, probably by docker/compose.override.yaml — nothing was changed and the app still runs. If the other folder holds your data, rename $ABS_DATA; if this one does, remove that mount. Then re-run the upgrade." ;;
esac
RENDERED=""
SIZE=$($ENGINE run --rm $USERNS --network none --security-opt label=disable \
  --entrypoint sh -v "$ABS_DATA":/d:ro "$OLD_IMG" \
  -c 'cat /d/PG_VERSION /d/global/pg_control >/dev/null && du -sk /d' 2>/dev/null 9>&-) \
  || die "a Postgres $HAVE container couldn't read $ABS_DATA — nothing was changed and the app still runs. Either $OLD_IMG can't be downloaded, or the folder belongs to another user than the postgres service of docker/compose.override.yaml runs as${USERNS:+ (${USERNS#--userns=})}."
# Beside the old folder there is, at the most, a copy of it and the dump, and
# later the new folder and the dump. What an earlier run left is deleted first.
SIZE=$(printf '%s' "$SIZE" | tr -dc '0-9 \t' | awk '{ print $1 }')
# Where df says nothing usable the check is skipped; 0 is an answer.
FREE=$(df -Pk "$(dirname "$ABS_DATA")" 2>/dev/null \
  | awk 'NR == 2 { for (i = 2; i <= NF; i++) if ($i ~ /^[0-9]+%$/) print $(i - 1) }' || true)
[ -z "$FREE" ] || FREE=$({ echo "$FREE"
         $SUDO du -sk "$ABS_DATA".pg*-reading "$ABS_DATA".pg*-loading "$ABS_DATA".pg*-verified 2>/dev/null || true
       } | awk '{ sum += $1 } END { print sum + 0 }')
if [ -n "$SIZE" ] && [ -n "$FREE" ] && [ "$FREE" -lt $((SIZE + SIZE / 2)) ]; then
  die "not enough free space in $(dirname "$ABS_DATA"): the upgrade needs about $(((SIZE + SIZE / 2) / 1024 + 1)) MB beside the database, and there are $((FREE / 1024)) MB — nothing was changed and the app still runs. Free some, then re-run the upgrade."
fi
FEED=$(mktemp -d "${TMPDIR:-/tmp}/oikonome-pgmig-XXXXXX") || die "no temporary folder could be made — nothing was changed and the app still runs"
# Build the new major's image, the last thing before the stack is stopped.
# Compose builds a tag only when it is missing, and every existing install
# has the stack's cached from the OLD major: a plain `up` would initialise
# and reload into an old-major cluster, report success, and leave the next
# rebuild crash-looping on that folder.
# The stack's tag is also what a plain `up -d` or a reboot starts, and until
# the folders are swapped that has to be a server the old folder opens in.
# So the new image is built under a tag of its own (OIKONOME_DB_TAG in
# compose.yaml) and gets the stack's only with the swap: a run that is
# killed before leaves an app that starts.
NEXT_TAG=-next
image_of() { $ENGINE image inspect --format "$1" "$OURS" 2>/dev/null 9>&- || true; }
image_opens_it() { image_of '{{range .Config.Env}}{{println .}}{{end}}' | grep -x "PG_MAJOR=$HAVE" >/dev/null; }
BEFORE=$(image_of '{{.Id}}')
trap 'rm -rf "$FEED"; die "interrupted — nothing was changed and the app still runs"' INT TERM HUP
OIKONOME_DB_TAG=$NEXT_TAG $COMPOSE build postgres >/dev/null 2>&1 9>&- \
  || { rm -rf "$FEED"; die "couldn't build the Postgres $WANT image — nothing was changed. Run '$COMPOSE build postgres' in $PWD to see why, then re-run the upgrade."; }
# No image under the stack's tag, or one an earlier upgrade left at the new
# major: the official one opens the same folder and stands in.
if [ "$OWN_NAME" != no ] && ! image_opens_it; then
  $ENGINE tag "$OLD_IMG" "$OURS" >/dev/null 2>&1 9>&- || true
fi
# the new image becomes the stack's
name_new_image() {
  [ "$OWN_NAME" = no ] || $ENGINE tag "$OURS$NEXT_TAG" "$OURS" >/dev/null 2>&1 9>&- || true
}
drop_next_tag() { $ENGINE rmi --no-prune "$OURS$NEXT_TAG" >/dev/null 2>&1 9>&- || true; }
STAMP=$(date +%Y%m%d-%H%M%S)
DUMP="$ABS_DATA.pg${HAVE}-to-${WANT}-${STAMP}.sql"
READING="$ABS_DATA.pg${HAVE}-reading"
NEW_DIR="$ABS_DATA.pg${WANT}-loading"
VERIFIED="$ABS_DATA.pg${WANT}-verified"
OLD_DIR="$ABS_DATA.pg${HAVE}-${STAMP}"
MIG=oikonome-pgmig-$$
LOADING=""
KEEP_DUMP=""
# discard DIR — delete a copy this script made. Its files may belong to the
# database container's uid, so the same ladder the uninstaller uses.
discard() {
  [ -e "$1" ] || return 0
  $SUDO rm -rf "$1" 2>/dev/null || true
  if [ -e "$1" ] && [ "$ENGINE" = podman ]; then
    podman unshare rm -rf "$1" 2>/dev/null 9>&- || true
  elif [ -e "$1" ]; then
    $ENGINE run --rm --network none --security-opt label=disable \
      --entrypoint find -v "$1":/d "docker.io/library/postgres:${WANT}-alpine" \
      /d -mindepth 1 -delete >/dev/null 2>&1 9>&- || true
    rmdir "$1" 2>/dev/null || true
  fi
  [ ! -e "$1" ]
}
# control_mark — a checksum of the old cluster's control file, which every
# start and stop of a server on it changes.
control_mark() {
  $ENGINE run --rm $USERNS --network none --security-opt label=disable \
    --entrypoint sh -v "$ABS_DATA":/d:ro "$OLD_IMG" \
    -c 'cksum < /d/global/pg_control' 2>/dev/null 9>&-
}
# From here on the stack is stopped: every way out says so, how to start it
# again, and where the database is. An interruption says it too. "Safe" is only said
# of a database that has been read from end to end, is still where it was,
# and that no container has open.
READ_WHOLE=""
ELSEWHERE=""
where_it_is() {
  local v on
  if [ -n "$ELSEWHERE" ]; then
    printf '%s' "Nothing was loaded into it or deleted from it, and $ABS_DATA was not changed either. docker/compose.override.yaml probably mounts another folder for the database. If that one holds your data, rename $ABS_DATA; if this one does, remove that mount"
    return 0
  fi
  v=$(pg_data_version "$ABS_DATA" "$ENGINE" "$PROBE_IMG" 9>&-) || v=""
  if [ "$v" != "$HAVE" ]; then
    printf '%s' "This upgrade wrote nothing to your database folder $ABS_DATA, but it can't be read as the Postgres $HAVE database it was. Don't start the app before you have looked at it"
  elif ! on=$(containers_on "$ABS_DATA"); then
    printf '%s' "This upgrade wrote nothing to your database at $ABS_DATA (Postgres $HAVE), but $ENGINE didn't say whether a container still has it open. Check that before starting the app"
  elif [ -n "$on" ]; then
    printf '%s' "This upgrade wrote nothing to your database at $ABS_DATA (Postgres $HAVE), but it is still open in: $(printf '%s' "$on" | tr '\n' ' '). Stop that before you start the app or the upgrade again: two servers on one folder ruin it"
  elif [ -n "$READ_WHOLE" ]; then
    printf '%s' "YOUR DATABASE IS SAFE: it was not touched and is still in place at $ABS_DATA (Postgres $HAVE)"
  else
    printf '%s' "Your database was not touched and is still in place at $ABS_DATA (Postgres $HAVE)"
  fi
}
abort() {
  local kept="" stuck="" back="" way
  trap '' INT TERM HUP
  exec 7>&-                  # the reader ends with this
  [ -z "$BG" ] || { kill_tree "$BG"; rm -f "$BG_OUT"; }
  rm -rf "$FEED"
  stop_leftovers || stuck=". Remove the container $MIG too: it could not be stopped"
  discard "$READING" || stuck="$stuck. $READING, a copy of your database, could not be deleted"
  # removed, not only stopped: it is made for a folder that will be deleted
  [ -z "$LOADING" ] || stack_down || stuck="$stuck. The new database's container could not be removed ($SAID)"
  # The old cluster is whole, so the dump is only good for finding out why
  # the new server refused it. Kept for that alone.
  if [ -z "$KEEP_DUMP" ]; then
    rm -f "$DUMP" "$DUMP.log"
  elif [ -f "$DUMP" ]; then
    kept=". The dump is kept at $DUMP so the cause can be looked up; it holds your whole database in plain text (only you can read it). The next upgrade that succeeds deletes it, or delete it yourself"
  fi
  drop_next_tag
  if [ -n "$ELSEWHERE" ]; then
    # the database that is mounted from elsewhere ran on the image there was
    way="The app is stopped. Re-run the upgrade then"
    [ -z "$BEFORE" ] || ! $ENGINE tag "$BEFORE" "$OURS" >/dev/null 2>&1 9>&- || back=1
  else
    way="The app is stopped. Re-run the upgrade to try again"
    ! image_opens_it || back=1
  fi
  if [ "$OWN_NAME" = yes ] && [ -n "$back" ]; then
    way="$way; to start the app as it was before, run '$COMPOSE up -d' in $PWD"
  else
    way="$way; or, to go back, check out the previous release and rebuild its database image ($COMPOSE build postgres) before starting it, since the image now built is Postgres $WANT"
  fi
  die "$1 — $(where_it_is). $way$stuck$kept"
}
trap 'KEEP_DUMP=""; abort "interrupted"' INT TERM HUP
stack_down || abort "couldn't stop the stack: $SAID"
stop_leftovers || abort "a database container of an earlier upgrade can't be removed"
ON_IT=$(containers_on "$ABS_DATA") || abort "$ENGINE didn't say which containers have the database open"
[ -z "$ON_IT" ] || abort "the stack is stopped, but the database is in use"
# Copies an earlier run left. The app never ran on one: the old cluster,
# still in place, is the database.
for c in "$ABS_DATA".pg*-reading "$ABS_DATA".pg*-loading "$ABS_DATA".pg*-verified; do
  case $c in
    *-verified) [ ! -e "$c" ] || [ "$c" = "$STALE" ] \
      || abort "there is a database in $c that this upgrade doesn't know, and it is not deleted" ;;
  esac
  discard "$c" || abort "couldn't remove $c, the partial copy an earlier run left (sudo rm -rf '$c')"
done
OLD_MARK=$(control_mark) || abort "couldn't read $ABS_DATA any more"
# What must be the same before and after: scripts/pg-facts.sql, every table
# with its exact row count, but also the row-level security, policies,
# indexes, constraints, grants, sequence values and so on that a dump
# creates after the rows, in every database there is. psql ends without an
# error when the dump is cut short, so its exit code is no proof of them.
FACTS_SQL=$(cat "$SCRIPTS/pg-facts.sql")
DBS_SQL="select datname from pg_database where datallowconn and not datistemplate order by 1"
# The reader, run in a container of the old major with the data folder
# mounted read-only: copies it, starts a server on the copy (reachable from
# inside the container only) and writes what it finds to its output, the
# facts as SQL comments ahead of the dump. No password is involved: one on
# the command line would be readable by every account on the host.
# Its input is held open by this script. When it closes, because the script
# is done, was interrupted or was killed outright, everything in the
# container is killed at once.
READER=""
IFS= read -r -d '' READER <<'SH' || true
set -u
exec 3<&0
work() {
  D=/var/lib/postgresql/data
  cp -a /old/. "$D"/ || exit 11
  rm -f "$D/postmaster.pid"
  as=""
  if [ "$(id -u)" = 0 ]; then chown -R postgres "$D"; as="gosu postgres"; fi
  chmod 700 "$D"
  echo "local all all trust" > /tmp/hba
  chmod 644 /tmp/hba
  $as pg_ctl -D "$D" -w -t 3600 -l /tmp/server.log -o "-c listen_addresses='' -c unix_socket_directories=/tmp -c hba_file=/tmp/hba -c logging_collector=off -c log_destination=stderr -c archive_mode=off -c autovacuum=off -c fsync=off" start >/dev/null \
    || { tail -n 5 /tmp/server.log >&2; exit 12; }
  export PGHOST=/tmp PGUSER=postgres PGOPTIONS="-c statement_timeout=0"
  psql -X -d postgres -v ON_ERROR_STOP=1 -tAc "$2" > /tmp/dbs || exit 13
  while IFS= read -r db; do
    db=$(printf '%s' "$db" | sed "s/[\\\\']/\\\\&/g")
    printf '%s\n' "$1" | psql -X -d "dbname='$db'" -v ON_ERROR_STOP=1 -qtA -f - >> /tmp/facts || exit 13
  done < /tmp/dbs
  sed 's/^/--@ /' /tmp/facts || exit 13
  echo "--@@"
  pg_dumpall --clean --if-exists || exit 14
  echo "--@end"
}
work "$1" "$2" 3<&- &
w=$!
( cat <&3 >/dev/null; kill -KILL -1 ) &
exec 3<&-
wait "$w"
SH
mkdir -p "$READING" || abort "couldn't create $READING"
mkfifo "$FEED/in" || abort "couldn't create a pipe in $FEED"
# Opened here first, for both directions, so that no side waits for the
# other: a reader forked by a script that is killed before it opened its own
# side would wait for ever. The lock is closed before anything else.
exec 7<>"$FEED/in"
# --log-driver none: podman would otherwise copy the output, the whole
# database, to the system's journal
$ENGINE run --rm -i --log-driver none --name "$MIG" --label "oikonome.pgmig=$ABS_DATA" $USERNS \
  --network none --security-opt label=disable --entrypoint sh \
  -v "$ABS_DATA":/old:ro -v "$READING":/var/lib/postgresql/data \
  "$OLD_IMG" -c "$READER" sh "$FACTS_SQL" "$DBS_SQL" 9>&- <"$FEED/in" 7>&- >"$DUMP" 2>"$DUMP.log" &
BG=$!
RC=0
wait "$BG" || RC=$?
BG=""
exec 7>&-
rm -rf "$FEED"
WHY=$(grep . "$DUMP.log" 2>/dev/null | tail -2 | tr '\n' ' ' | cut -c1-400 || true)
case $RC in
  0) : ;;
  11) abort "couldn't make the copy of the database that is read (a full disk, usually): $WHY" ;;
  12) abort "Postgres $HAVE doesn't start on a copy of the database, so the database itself may be damaged. If the app's previous release doesn't start on it either, restore a backup. The server says: $WHY" ;;
  13) abort "couldn't list what is in the old database, and it is not migrated without comparing: $WHY" ;;
  *) abort "dump of the Postgres $HAVE database failed (a full disk, usually): $WHY" ;;
esac
# pg_dumpall's own last words, and then the reader's. (Newer minor versions
# write a line or two after the former.)
{ [ "$(tail -n 1 "$DUMP")" = "--@end" ] \
  && tail -n 12 "$DUMP" | grep -q '^-- PostgreSQL database cluster dump complete'; } \
  || abort "the dump of the Postgres $HAVE database is cut short (a full disk, usually)"
READ_WHOLE=1
rm -f "$DUMP.log"
OLD_FACTS=$(sed -n -e '/^--@@$/q' -e 's/^--@ //p' "$DUMP" | LC_ALL=C sort)
# Without tables in it the comparison below would pass anything.
N=$(printf '%s\n' "$OLD_FACTS" | grep -c '^rows.oikonome: ' || true)
[ "$N" -gt 0 ] || abort "there are no tables in the old database, so nothing could be compared"
# the same from the server the dump was loaded into
new_facts() {
  local dbs db
  dbs=$($ENGINE exec "$DB" psql -X -U postgres -v ON_ERROR_STOP=1 -tAc "$DBS_SQL" 2>/dev/null 9>&- </dev/null | tr -d '\r')
  while IFS= read -r db; do
    [ -n "$db" ] || continue
    db=$(printf '%s' "$db" | sed "s/[\\\\']/\\\\&/g")
    printf '%s\n' "$FACTS_SQL" | $ENGINE exec -i "$DB" psql -X -U postgres \
      -d "dbname='$db'" -v ON_ERROR_STOP=1 -qtA -f - 2>/dev/null 9>&- | tr -d '\r' || return 1
  done <<EOF
$dbs
EOF
}
# facts_differ OLD NEW — what is not the same, for a person to read
facts_differ() {
  { LC_ALL=C comm -23 <(printf '%s\n' "$1") <(printf '%s\n' "$2") | awk '{ print "-\t" $0 }'
    LC_ALL=C comm -13 <(printf '%s\n' "$1") <(printf '%s\n' "$2") | awk '{ print "+\t" $0 }'
  } | awk -F'\t' '
    { k = $2 " " $3; d = $4
      if ($2 == "password") d = "(not shown)"
      if (d == "") d = "there"
      if (!(k in seen)) { seen[k] = 1; key[++n] = k; o[k] = w[k] = "missing" }
      if ($1 == "-") o[k] = d; else w[k] = d }
    END { for (i = 1; i <= n && i <= 15; i++) print key[i] ": " o[key[i]] " -> " w[key[i]]
          if (n > 15) print "and " (n - 15) " more" }'
}
# Belt and braces on the mode, in case a future writer reaches for a tool
# that ignores umask — the dump outlives every failure path below, so it
# must never be readable by other accounts on the host.
chmod 600 "$DUMP" 2>/dev/null || true
# earlier runs' dumps are older copies of the same cluster
drop_dumps "$DUMP"
discard "$READING" || abort "couldn't remove $READING, the copy that was read"
# The fresh cluster already has role postgres + db oikonome (POSTGRES_DB).
# --clean/--if-exists covers the database, but pg_dumpall's `DROP ROLE IF
# EXISTS postgres` / `CREATE ROLE postgres` both fail on every fresh cluster
# ("current user cannot be dropped", "role already exists") — they are the
# only errors a clean reload produces, so drop those two statements from the
# dump and run the rest under ON_ERROR_STOP. Without it psql skips the
# failing statement and exits 0, so a half-loaded table reports success.
# (The following ALTER ROLE postgres … PASSWORD line is kept: it carries the
# old password onto the new cluster.) Dropped on the way in, not in the file:
# an edit in place writes a second copy of the whole database.
dump_sql() { sed -e '/^DROP ROLE IF EXISTS postgres;$/d' -e '/^CREATE ROLE postgres;$/d' "$DUMP"; }
# The new cluster is the stack's own postgres service with the data folder
# pointed at the new one: compose takes the environment before .env.
# (Exported, not a wrapper function: a redirection on a function call would
# also swallow what the interruption trap prints.)
export OIKONOME_DATA_DIR="$NEW_DIR"
# And never started again by itself. After a reboot in the middle of the
# load it would run on a half-filled folder, or, once that is deleted, fail
# to start, and podman's start-at-boot service then fails as a whole and
# takes every other container of this user down with it.
export OIKONOME_DB_RESTART=no
# with the image built for it
export OIKONOME_DB_TAG=$NEXT_TAG
$SUDO mkdir -p "$NEW_DIR" || abort "couldn't create $NEW_DIR"
ON_IT=$(containers_on "$ABS_DATA") || abort "$ENGINE didn't say which containers have the database open"
[ -z "$ON_IT" ] || abort "the app was started during the upgrade, so nothing was loaded"
LOADING=1
bounded $COMPOSE up -d postgres || abort "couldn't start postgres:$WANT${SAID:+: $SAID}"
# From here on only this one container is spoken to, by its id and never as
# "the stack's postgres": somebody can start the app at any moment, and
# then that is the server of the real database. The load begins by dropping
# the databases that are there. If compose replaces the container, its id
# is gone and the next step fails.
DB=$(stack_db '{{.ID}}') || DB=""
case $DB in
  ""|*[!0-9a-f]*) abort "the new database server's container couldn't be found, or there is more than one, so nothing was loaded" ;;
esac
DB_ON=$($ENGINE container inspect --format '{{range .Mounts}}{{.Destination}}{{"\t"}}{{.Source}}{{"\n"}}{{end}}' "$DB" 2>/dev/null 9>&- \
  | awk -F'\t' '$1 == "/var/lib/postgresql/data" { sub(/^\/host_mnt/, "", $2); print $2 }' || true)
case $DB_ON in
  "$NEW_DIR") : ;;
  "$ABS_DATA") abort "the app was started during the upgrade, so nothing was loaded" ;;
  *) ELSEWHERE=1
     abort "the app's database server was not given the new folder $NEW_DIR but another one, so what it runs on may be your real database" ;;
esac
for i in $(seq 1 90); do $ENGINE exec "$DB" pg_isready -U postgres -q </dev/null >/dev/null 2>&1 9>&- && break; sleep 1; done
$ENGINE exec "$DB" pg_isready -U postgres -q </dev/null >/dev/null 2>&1 9>&- \
  || abort "postgres:$WANT never became ready (90s)"
ask() { $ENGINE exec "$DB" psql -X -U postgres -d "$1" -v ON_ERROR_STOP=1 -tAc "$2" </dev/null 2>/dev/null 9>&- | tr -d ' \r'; }
# The server that came up must BE the new major: reloading into any other
# one passes every check below and strands the data in a folder the
# release's server cannot open.
RUNNING=$(ask postgres "SHOW server_version_num" || true)
case $RUNNING in
  ""|*[!0-9]*) RUNNING="an unknown version of Postgres" ;;
  *) RUNNING="Postgres $((RUNNING / 10000))" ;;
esac
if [ "$RUNNING" != "Postgres $WANT" ]; then
  KEEP_DUMP=1
  abort "the database container runs $RUNNING, not $WANT, so nothing was reloaded"
fi
# And it must be serving the folder just made for it, with nothing of
# anybody's in it: the load begins by dropping the databases that are there.
NEW_HAS=$(pg_data_version "$NEW_DIR" "$ENGINE" "$PROBE_IMG" 9>&-) || NEW_HAS=""
SERVED=$(ask postgres "select system_identifier from pg_control_system()" || true)
ON_DISK=$(cluster_id "$NEW_DIR" || true)
if [ "$NEW_HAS" != "$WANT" ] || [ -z "$SERVED" ] || [ "$SERVED" != "$ON_DISK" ]; then
  ELSEWHERE=1
  abort "the app's database server doesn't use the new folder $NEW_DIR but another one, so what it runs on may be your real database"
fi
IN_USE_SQL="select (select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace where c.relkind in ('r','p','v','m','S','f') and n.nspname !~ '^pg_' and n.nspname <> 'information_schema' and not exists (select from pg_depend d where d.classid = 'pg_class'::regclass and d.objid = c.oid and d.deptype = 'e')) + (select count(*) from pg_database where datname not in ('postgres','oikonome','template0','template1'))"
for db in postgres oikonome; do
  if [ "$(ask "$db" "$IN_USE_SQL" || true)" != 0 ]; then
    ELSEWHERE=1
    abort "the app's new database server already has data in it (or can't say), and loading would replace that"
  fi
done
KEEP_DUMP=1
if ! dump_sql | $ENGINE exec -i "$DB" psql -U postgres -q -v ON_ERROR_STOP=1 -f - >/dev/null 2>"$DUMP.log" 9>&-; then
  abort "reload into Postgres $WANT stopped on an error, see $DUMP.log"
fi
NEW_FACTS=$(new_facts | LC_ALL=C sort) \
  || abort "couldn't list what is in the new database, so it could not be compared with the old one"
if [ "$NEW_FACTS" != "$OLD_FACTS" ]; then
  facts_differ "$OLD_FACTS" "$NEW_FACTS" | sed 's/^/  /' >&2
  abort "the reloaded database is not the same as the old one (above: old -> new)"
fi
KEEP_DUMP=""
# A dump carries no planner statistics, and until the server gathers its own
# a page that joins big tables can take minutes. Gathered here, before the
# app starts; without them the copy is still whole, so this never fails it.
$ENGINE exec "$DB" psql -U postgres -d oikonome -q -c ANALYZE </dev/null >/dev/null 2>&1 9>&- \
  || say "The new database's statistics couldn't be gathered; the app may be slow for its first minutes."
# Every row is in the copy. Stop its server, then put it in place: naming it
# "verified" first is what lets a run that stops during the swap below be
# finished by the next one.
stack_down || abort "couldn't stop postgres:$WANT to put the new folder in place: $SAID"
LOADING=""
# A server started on the old folder since it was read (somebody ran
# `compose up`) may have taken rows the copy hasn't got.
ON_IT=$(containers_on "$ABS_DATA") || abort "$ENGINE didn't say which containers have the database open"
if [ -n "$ON_IT" ] || [ "$(control_mark || true)" != "$OLD_MARK" ]; then
  abort "the old database was started while it was being migrated, so the copy may miss what was written since"
fi
# Which is which, for a run that has to finish this one, on disk before
# anything is renamed.
OLD_ID=$(cluster_id "$ABS_DATA") || OLD_ID=""
NEW_ID=$(cluster_id "$NEW_DIR") || NEW_ID=""
{ [ -n "$OLD_ID" ] && [ -n "$NEW_ID" ] && [ "$NEW_ID" = "$SERVED" ] && [ "$OLD_ID" != "$NEW_ID" ] \
  && printf '%s %s\n' "$OLD_ID" "$NEW_ID" > "$VERIFIED.ids"; } \
  || abort "couldn't write down which database is which in $VERIFIED.ids"
sync "$VERIFIED.ids" 2>/dev/null || sync || true
trap '' INT TERM HUP
$SUDO mv "$NEW_DIR" "$VERIFIED" || { rm -f "$VERIFIED.ids"; abort "couldn't rename $NEW_DIR"; }
if exchange "$VERIFIED" "$ABS_DATA"; then
  name_new_image
  # the new cluster is in place, and the old one has the copy's name
  $SUDO mv "$VERIFIED" "$OLD_DIR" || OLD_DIR=$VERIFIED
else
  $SUDO mv "$ABS_DATA" "$OLD_DIR" || abort "couldn't move $ABS_DATA aside"
  name_new_image
  swap_in "$VERIFIED" \
    || die "couldn't rename $VERIFIED to $ABS_DATA — $(safe_in "$VERIFIED" "$WANT") (the migrated copy), and the old folder is $OLD_DIR. Re-run the upgrade to finish."
fi
trap - INT TERM HUP
drop_next_tag
[ -e "$VERIFIED" ] || rm -f "$VERIFIED.ids"
# Verified: neither the plaintext dump nor psql's stderr from loading it
# has any reason to stay on disk (both are kept on every failure path).
drop_dumps
say "Postgres $HAVE → $WANT migrated ($N tables; rows, security rules and structure verified). Old folder kept at $OLD_DIR — delete it once you're happy."
