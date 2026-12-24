#!/usr/bin/env bash
# Oikonome guided installer — sets up a self-hosted instance from scratch.
# Run from the repo root:  ./install.sh
# Safe to re-run: keeps your existing .env and data; just rebuilds + restarts.
set -euo pipefail

say()  { printf "\033[1;36m▸ %s\033[0m\n" "$*"; }
ok()   { printf "  \033[1;32m✓\033[0m %s\n" "$*"; }
warn() { printf "  \033[1;33m!\033[0m %s\n" "$*"; }
die()  { printf "  \033[1;31m✗ %s\033[0m\n" "$*"; exit 1; }

# step N "label" — the installer is 5 numbered steps; each prints a header
# line, then one-line ✓ summaries of what happened (details stay quiet)
STEPS=5
step() { printf "\n\033[1m[%d/%d]\033[0m %s\n" "$1" "$STEPS" "$2"; }

# spin LOGFILE CMD…  — run a long command quietly: output to LOGFILE, an
# in-place spinner + elapsed clock while it runs (plain line when stdout is
# not a tty, e.g. CI). Returns the command's status; caller shows the log
# tail on failure.
spin() {
  local log=$1 label=$2; shift 2
  if [ -t 1 ]; then
    "$@" >"$log" 2>&1 &
    local pid=$! start=$SECONDS frames='|/-\' i=0 rc
    while kill -0 "$pid" 2>/dev/null; do
      printf '\r  \033[1;36m%s\033[0m %s… %ds ' \
        "${frames:$((i++ % 4)):1}" "$label" $((SECONDS - start))
      sleep 0.5
    done
    wait "$pid"; rc=$?
    printf '\r\033[K'
    [ $rc -eq 0 ] && ok "$label — done in $((SECONDS - start))s"
    return $rc
  else
    echo "  $label…"
    "$@" >"$log" 2>&1
  fi
}

# shared prereq check — one file, also sourced by oikonome.sh, so the two
# entry points can never drift apart on what a host needs
. "$(dirname "$0")/scripts/check-prereqs.sh"

# shared version-stamp helpers — also sourced by oikonome.sh, so the
# installer and the control script can never disagree about the version
. "$(dirname "$0")/scripts/version-stamp.sh"

# shared docker/.env readers (dotenv_get, data_dir_resolve, pg_data_version)
# — also sourced by oikonome.sh, uninstall.sh and pg-major-migrate.sh, so
# every script resolves the database folder the way compose does
. "$(dirname "$0")/scripts/env-file.sh"
# run by oikonome.sh this holds its maintenance lock, which the containers
# started below must not inherit (maint_engine_wrappers says why)
. "$(dirname "$0")/scripts/maint-lock.sh"

cd "$(dirname "$0")/docker"

# env_read KEY — KEY from docker/.env exactly as compose will hand it to the
# stack (last assignment, `export`, quotes and comments handled). A literal
# `grep ^KEY=` misses `export KEY=…`, and reading the master key as absent
# is how an upgrade would mint a second one that compose then prefers.
env_read() { dotenv_get "${ENV_FILE:-.env}" "$1"; }

echo
echo "  Oikonome — self-hosted installer"
echo "  ────────────────────────────────"

# 1. host prerequisites ------------------------------------------------------
# Missing docker/podman(+compose), curl, or openssl walks the operator
# through installing them (with re-check) BEFORE any secrets or config are
# written; non-interactive runs exit non-zero with the list instead.
# Sets COMPOSE + ENGINE (docker | podman).
step 1 "Container engine"
require_prereqs
maint_engine_wrappers
# the compose client answers `version` with no daemon behind it, so check
# the engine itself: otherwise the first container probe below fails with
# its output thrown away and the installer stops without a word
if ! $ENGINE info >/dev/null 2>&1; then
  die "Can't reach the $ENGINE engine — is it running (Docker Desktop started, docker.service up), and may this user use it (the docker group)? Nothing was changed."
fi
ok "Using $COMPOSE"

# port_busy comes from scripts/check-prereqs.sh (shared with oikonome.sh)

# set KEY=VALUE in .env (env_file_set in scripts/env-file.sh: whole, or not
# at all). A first install fills ENV_FILE, a copy beside .env that takes its
# name only once it is complete.
ENV_FILE=.env
set_env() {
  env_file_set "${ENV_FILE:-.env}" "$1" "$2" \
    || die "Can't write $1 to docker/.env — is the disk full or the folder read-only? The file is unchanged."
}

# 2. configuration -----------------------------------------------------------
step 2 "Configuration"
if [ -f .env ]; then
  ok "Existing .env found — keeping your configuration and data."
  # GUARD: the RUNNING stack is the source of truth for secrets. If this
  # instance's containers are up but .env is missing a secret they're
  # already using, the backfill below would mint a fresh random value that
  # cannot match the live database (auth failures) or decrypt stored data
  # (wrong master key). A stale/partial .env next to a running stack is not
  # a config to "repair" here — it must be recovered from the containers.
  # An .env without COMPOSE_PROJECT_NAME (older/self-host installs) is
  # normal, not an error.
  proj=$(env_read COMPOSE_PROJECT_NAME)
  proj=${proj:-oikonome}
  # Detect a RUNNING instance by compose LABEL, never by container name: the
  # name template differs per engine (`proj-app-1` on docker compose v2 vs
  # `proj_app_1` on podman-compose), so a `^${proj}-` name grep is dead code
  # on podman — which is exactly why the rest of this tooling resolves
  # containers via svc_container / label filters (oikonome.sh). The
  # working_dir label also catches a stub .env that lost COMPOSE_PROJECT_NAME
  # (compose then falls back to compose.yaml's `name:`, not our ${proj}).
  # a probe that fails must stop the install out loud: treating it as
  # "nothing running" would let the backfill below mint secrets the live
  # stack does not have
  ps_fail="Can't list this instance's containers ($ENGINE ps failed) — is the $ENGINE engine running, and may this user use it? Nothing was changed."
  running=$($ENGINE ps --filter "label=com.docker.compose.project=$proj" \
            --format '{{.Names}}' 2>/dev/null) || die "$ps_fail"
  if [ -z "$running" ]; then
    running=$($ENGINE ps \
              --filter "label=com.docker.compose.project.working_dir=$PWD" \
              --format '{{.Names}}' 2>/dev/null) || die "$ps_fail"
  fi
  if [ -n "$running" ]; then
    appc=$(printf '%s\n' "$running" | grep -m1 -- '-\?app-\?' || \
           printf '%s\n' "$running" | head -n1)
    for _k in OIKONOME_MASTER_KEY OIKONOME_APP_PASSWORD POSTGRES_PASSWORD \
              OIKONOME_ADMIN_PASSWORD; do
      [ -n "$(env_read "$_k")" ] && continue
      die "docker/.env is missing ${_k}, but this instance (${proj}) is running.
   The live containers hold the real secret — generating a new one here would
   break access to the existing database. Don't run install to fix a running
   stack; recover the full docker/.env from the containers
   ($ENGINE inspect ${appc} --format '{{range .Config.Env}}{{println .}}{{end}}'),
   or upgrade WITHOUT touching secrets:  cd docker && $COMPOSE up -d --build"
    done
  fi
  # compose now REQUIRES the master key (tokens must never sit plaintext);
  # a .env from before that, or a hand-rolled one, may lack it — backfill
  # so the stack still comes up. Any secrets stored plaintext meanwhile
  # re-encrypt as each connection is next saved (TOTP seeds sweep on boot).
  MK=$(env_read OIKONOME_MASTER_KEY)
  if [ -z "$MK" ]; then
    set_env OIKONOME_MASTER_KEY "$(openssl rand -base64 32 | tr '+/' '-_')"
    warn "No OIKONOME_MASTER_KEY in .env — generated one (bank tokens encrypt at rest)."
  fi
  # Redis AUTH — older .envs predate REDIS_PASSWORD; backfill so
  # the queue stops being open on the compose network. Takes effect when
  # compose recreates the redis container below.
  RP=$(env_read REDIS_PASSWORD)
  if [ -z "$RP" ]; then
    set_env REDIS_PASSWORD "$(openssl rand -hex 16)"
    warn "No REDIS_PASSWORD in .env — generated one (job-queue AUTH)."
  fi
  # least-privilege runtime-admin role — older .envs predate it;
  # backfill so app/worker stop carrying the postgres superuser DSN. The
  # migrate one-shot creates/aligns the role before app/worker start.
  AP=$(env_read OIKONOME_ADMIN_PASSWORD)
  if [ -z "$AP" ]; then
    set_env OIKONOME_ADMIN_PASSWORD "$(openssl rand -hex 16)"
    warn "No OIKONOME_ADMIN_PASSWORD in .env — generated one (runtime-admin role)."
  fi
  # OIKONOME_CREATED: a one-time creation stamp so the manager's instance list
  # can sort instances in creation order portably — the first
  # install writes it and it never changes; existing instances that predate it
  # fall back to folder birth time. Backfilled here for older .envs too.
  CR=$(env_read OIKONOME_CREATED)
  if [ -z "$CR" ]; then
    set_env OIKONOME_CREATED "$(date +%s)"
  fi
  # compose gives real environment variables precedence over .env, so an
  # exported OIKONOME_PORT would silently publish on a different port than
  # .env (and the health check) believes — keep the two in agreement
  if [ -n "${OIKONOME_PORT:-}" ]; then
    CUR_PORT=$(env_read OIKONOME_PORT)
    if [ "$OIKONOME_PORT" != "${CUR_PORT:-8042}" ]; then
      # the target must be free — otherwise the stack silently loses the
      # port race and another instance answers the health check
      port_busy "${OIKONOME_PORT}" \
        && die "Requested port ${OIKONOME_PORT} is already in use — pick another."
      set_env OIKONOME_PORT "$OIKONOME_PORT"
      warn "Port moves ${CUR_PORT:-8042} → ${OIKONOME_PORT} (OIKONOME_PORT is set; the compose project keeps its original name)."
    fi
  fi
else
  # An existing database with no .env means the passwords that database was
  # initialized with are gone (docker/.env was deleted without deleting
  # ../data). Freshly generated secrets would not match it and the app would
  # never come up. (Deleting the whole install folder can't hit this —
  # config and data go together.)
  # The folder is probed, not merely tested from the host: rootful Docker
  # leaves it owned by the database container at mode 0700, where a plain
  # `-f PG_VERSION` from this user is false and fresh passwords would be
  # minted against a cluster that already has its own.
  ORPHAN_DIR=$(data_dir_resolve "$PWD" ../data/postgres)
  # With no .env there is no project name, so the install's own built image
  # cannot be named: read the folder with the base that image is built from.
  PG_IMAGE=$(grep -oE 'base_image: docker.io/library/postgres:[0-9]+-alpine' compose.yaml 2>/dev/null | head -1 | sed 's/^base_image: //' || true)
  ORPHAN_RC=0
  ORPHAN_VER=$(pg_data_version "$ORPHAN_DIR" "$ENGINE" "${PG_IMAGE:-docker.io/library/postgres:18-alpine}") || ORPHAN_RC=$?
  if [ "$ORPHAN_RC" -ne 0 ]; then
    die "There is a database folder at $ORPHAN_DIR that this user cannot read, and no docker/.env (which held its passwords). Nothing was changed: restore the old docker/.env and re-run, or remove that folder (sudo rm -rf '$ORPHAN_DIR') to start fresh."
  fi
  if [ -n "$ORPHAN_VER" ]; then
    warn "Found an existing Oikonome database at $ORPHAN_DIR, but no docker/.env (which held its passwords)."
    echo "  • To KEEP that data: restore your old docker/.env and re-run."
    echo "  • To START FRESH:    type 'fresh' to delete the old database."
    printf "  Keep data (Enter) or type 'fresh': "
    read -r WIPE </dev/tty 2>/dev/null || WIPE=""
    if [ "$WIPE" = "fresh" ]; then
      # .env is gone, and compose.yaml marks the secrets required — feed
      # placeholders so interpolation succeeds and the down actually runs
      # (values are irrelevant for stopping containers)
      POSTGRES_PASSWORD=${POSTGRES_PASSWORD:-gone} \
        OIKONOME_APP_PASSWORD=${OIKONOME_APP_PASSWORD:-gone} \
        OIKONOME_ADMIN_PASSWORD=${OIKONOME_ADMIN_PASSWORD:-gone} \
        OIKONOME_MASTER_KEY=${OIKONOME_MASTER_KEY:-gone} \
        $COMPOSE down >/dev/null 2>&1 || true
      # rootless podman: postgres's files can be subuid-owned, so plain rm
      # gets EPERM — retry inside the user namespace (same as uninstall.sh)
      if ! rm -rf "$ORPHAN_DIR" 2>/dev/null; then
        if command -v podman >/dev/null 2>&1; then
          podman unshare rm -rf "$ORPHAN_DIR" 2>/dev/null || true
        fi
        # rootful docker: the files belong to the container uid; a
        # throwaway container removes them without host sudo
        if [ -e "$ORPHAN_DIR" ] && [ "$ENGINE" = docker ]; then
          docker run --rm --network none --security-opt label=disable \
            --entrypoint find -v "$ORPHAN_DIR":/d \
            "${PG_IMAGE:-docker.io/library/postgres:18-alpine}" /d -mindepth 1 -delete >/dev/null 2>&1 || true
          rmdir "$ORPHAN_DIR" 2>/dev/null || true
        fi
      fi
      if [ -e "$ORPHAN_DIR" ]; then
        die "Couldn't delete the old database (rootful Docker owns it as the container's uid?). Run: sudo rm -rf '$ORPHAN_DIR'  then re-run ./install.sh"
      fi
      ok "Old database removed — starting fresh."
    else
      die "Stopping so your data is untouched. Restore docker/.env, then re-run ./install.sh"
    fi
  fi
  # Fernet key: 32 random bytes, urlsafe base64 (encrypts bank tokens at rest).
  # `oikonome.sh reset` hands the previous key back in OIKONOME_KEEP_MASTER_KEY:
  # the backups it keeps were encrypted under that key, and a fresh one would
  # leave their two-factor seeds, webhook secrets and API keys undecryptable.
  # Checked before .env is written, with the same test oikonome.sh applies
  # (43 urlsafe-base64 characters and one '=').
  if [ -n "${OIKONOME_KEEP_MASTER_KEY:-}" ]; then
    case $OIKONOME_KEEP_MASTER_KEY in
      *[!A-Za-z0-9_=-]*) die "OIKONOME_KEEP_MASTER_KEY is not a master key (urlsafe base64)." ;;
    esac
    case ${OIKONOME_KEEP_MASTER_KEY%=} in
      *=*) die "OIKONOME_KEEP_MASTER_KEY is not a master key (urlsafe base64)." ;;
    esac
    [ "${#OIKONOME_KEEP_MASTER_KEY}" -eq 44 ] \
      && [ "${OIKONOME_KEEP_MASTER_KEY%=}" != "$OIKONOME_KEEP_MASTER_KEY" ] \
      || die "OIKONOME_KEEP_MASTER_KEY is not a master key (32 bytes, urlsafe base64)."
    MASTER_KEY=$OIKONOME_KEEP_MASTER_KEY
  else
    MASTER_KEY=$(openssl rand -base64 32 | tr '+/' '-_')
  fi
  unset OIKONOME_KEEP_MASTER_KEY
  # built beside .env and renamed when every setting is in: a half-written
  # .env would be taken for an existing configuration by the next run, which
  # would fill its gaps with secrets of its own
  # (mktemp: secrets land in here next — owner-only from the start)
  ENV_FILE=$(mktemp .env.XXXXXX) || die "Can't write a file in docker/ — is the disk full or the folder read-only?"
  trap '[ "$ENV_FILE" = .env ] || rm -f "$ENV_FILE"' EXIT
  { cat .env.example > "$ENV_FILE"; } 2>/dev/null && cmp -s .env.example "$ENV_FILE" \
    || die "Can't write docker/.env — is the disk full? Nothing was installed."
  rand() { openssl rand -hex 16; }
  # `oikonome.sh reset` hands over the operator's own settings (HTTPS,
  # bind address, external database, console, SMTP, LLM, data folder,
  # provider keys …) in OIKONOME_RESET_SETTINGS, one KEY=VALUE per line,
  # minus the secrets minted below. They are written first, so a reset
  # instance comes back configured the way it was; read from the
  # environment, never a file, so no extra copy of them lands on disk.
  CARRIED=""
  if [ -n "${OIKONOME_RESET_SETTINGS:-}" ]; then
    while IFS= read -r _line; do
      _line=${_line#export }
      _k=${_line%%=*}
      case $_line in *=*) : ;; *) continue ;; esac
      case $_k in ""|[0-9]*|*[!A-Za-z0-9_]*) continue ;; esac
      set_env "$_k" "${_line#*=}"
      CARRIED="$CARRIED $_k "
    done < <(printf '%s\n' "$OIKONOME_RESET_SETTINGS")
    ok "Settings carried over from before the reset"
  fi
  unset OIKONOME_RESET_SETTINGS
  carried() { case $CARRIED in *" $1 "*) return 0;; esac; return 1; }
  # host port: an exported OIKONOME_PORT wins (compose gives the
  # environment precedence over .env, so honoring it here keeps port,
  # project name, and health check in agreement); otherwise default 8042,
  # walking upward past ports already in use (e.g. another instance)
  if [ -n "${OIKONOME_PORT:-}" ]; then
    PORT=$OIKONOME_PORT
    port_busy "${PORT}" \
      && die "Requested port ${PORT} (OIKONOME_PORT) is already in use — pick another or unset it to auto-pick."
  else
    PORT=8042
    while port_busy "${PORT}"; do PORT=$((PORT+1)); done
    [ "$PORT" != "8042" ] && warn "Port 8042 is in use — this instance will use port ${PORT}."
  fi
  set_env OIKONOME_PORT "$PORT"
  # unique compose project per instance so containers/networks never clash
  # (a reset keeps the name it had, so its volumes are found again)
  carried COMPOSE_PROJECT_NAME || set_env COMPOSE_PROJECT_NAME "oikonome-${PORT}"
  # a password the reset carried is not ours to mint: on an external
  # database POSTGRES_PASSWORD is the provider's admin password
  carried POSTGRES_PASSWORD || set_env POSTGRES_PASSWORD "$(rand)"
  carried OIKONOME_APP_PASSWORD || set_env OIKONOME_APP_PASSWORD "$(rand)"
  carried OIKONOME_ADMIN_PASSWORD || set_env OIKONOME_ADMIN_PASSWORD "$(rand)"
  carried REDIS_PASSWORD || set_env REDIS_PASSWORD "$(rand)"
  set_env OIKONOME_MASTER_KEY "$MASTER_KEY"
  # one-time setup-wizard gate: only the link printed at the end (which
  # carries this token) can create the first account
  set_env OIKONOME_SETUP_TOKEN "$(openssl rand -hex 8)"
  ok "Secrets generated (db passwords + bank-token encryption key → docker/.env)"
  ok "Port ${PORT} → http://$(probe_host "${OIKONOME_BIND_ADDRESS:-$(env_read OIKONOME_BIND_ADDRESS)}"):${PORT}"
  # daily-email delivery (SMTP) is configured in docker/.env when wanted;
  # recipients and schedule live in the web UI under Settings

  # Local LLM: smart categorization + receipt parsing with a bundled
  # model. ON by default for interactive installs (just press Enter) — it's
  # the recommended experience. Downloads ~1GB and wants real RAM/CPU, so we
  # still ask, and non-interactive installs stay off (can't pull silently);
  # toggle any time with ./oikonome.sh llm on|off. A reset already
  # carried the instance's answer (and COMPOSE_PROFILES may hold tls too).
  if [ -t 0 ] && [ -z "$CARRIED" ]; then
    # model tier by host RAM: >=12GB comfortably fits the 7b,
    # which is markedly better at categorization; both are Apache-2.0
    LLM_KB=$(awk '/MemTotal/{print $2}' /proc/meminfo 2>/dev/null)
    if [ -n "$LLM_KB" ] && [ "$LLM_KB" -ge $((12 * 1024 * 1024)) ]; then
      LLM_MODEL="qwen2.5:7b";   LLM_SIZE="~5GB"
    else
      LLM_MODEL="qwen2.5:1.5b"; LLM_SIZE="~1GB"
    fi
    echo
    printf "  Enable built-in smart categorization? It runs a local model\n"
    printf "  (Qwen2.5, Apache-2.0) so vague/opaque merchants — e.g. SimpleFIN —\n"
    printf "  and receipts get auto-categorized. No API key; runs on this host.\n"
    printf "  Picked %s for this machine's RAM (%s download). [Y/n]: " \
           "$LLM_MODEL" "$LLM_SIZE"
    read -r LLM_ANS </dev/tty 2>/dev/null || LLM_ANS=""
    case $LLM_ANS in
      n|N|no|NO)
        echo "  Skipped. Enable later: ./oikonome.sh llm on" ;;
      *)  # default (Enter) or any yes → enable
        set_env COMPOSE_PROFILES "llm"
        set_env OIKONOME_LLM_URL "http://ollama:11434"
        set_env OIKONOME_LLM_MODEL "$LLM_MODEL"
        LLM_ENABLED=1
        ok "Smart categorization enabled ($LLM_MODEL) — downloads after startup."
        ;;
    esac
  fi
  mv "$ENV_FILE" .env
  ENV_FILE=.env
fi

# the bundled model's memory cap — sized to the model whenever none is set,
# on a new install and on an upgrade alike: compose's default fits only the
# smallest model, and a bigger one is killed while it loads its weights. A
# cap already in .env is the operator's and is kept, all but 3600m: older
# versions of `llm on` wrote that one for every model they had no size for.
case ",$(env_read COMPOSE_PROFILES)," in *,llm,*)
  LLM_NAMED=$(env_read OIKONOME_LLM_MODEL)
  LLM_CUR=$(env_read OLLAMA_MEM_LIMIT)
  if [ -n "$LLM_NAMED" ] && { [ -z "$LLM_CUR" ] || [ "$LLM_CUR" = 3600m ]; }; then
    if LLM_CAP=$(llm_mem_limit "$LLM_NAMED"); then
      [ "$LLM_CAP" = "$LLM_CUR" ] || set_env OLLAMA_MEM_LIMIT "$LLM_CAP"
      [ "$LLM_CAP" = "$LLM_CUR" ] || ok "Local model memory cap: $LLM_CAP (OLLAMA_MEM_LIMIT in docker/.env)"
    else
      warn "Can't tell how much memory $LLM_NAMED needs from its name, so the model server keeps the smallest cap, 3600m. If the model is killed while it loads, set OLLAMA_MEM_LIMIT in docker/.env (its size on disk plus about 3 GB) and run this again."
    fi
  fi ;;
esac

# 2a. version stamp — refreshed on EVERY install/upgrade so the running
# containers (GUI footer, doctor bundle) report what's actually deployed
# .demo-version: written by `oikonome.sh demo` — git archive drops .git,
# so describe fails in a demo copy; the file carries the source's version
RAW=$(git describe --tags --match "$VERSION_TAG_GLOB" --always --dirty 2>/dev/null \
      || cat ../.demo-version 2>/dev/null || echo unknown)
# Show a standard-looking version. git describe gives
# "vA.B.C-M-gSHA" (nearest version tag + commits-since + sha); collapse_version
# folds it into a clean semver. See scripts/version-stamp.sh for why the patch
# is BASE + commits-since and why the tag glob matches any series.
VER=$(collapse_version "$RAW")
set_env OIKONOME_VERSION "$VER"
ok "Version ${VER}"

# one-line "what changed" for the admin-console Deployments pane — the tip
# commit subject at deploy time (git archive demo copies have no .git, so
# this is best-effort and simply blank there). NOTE_FOR pins the note to
# the version it was captured with: migrate only trusts the note when the
# marker matches, so a deploy path that bumps OIKONOME_VERSION without
# re-running install.sh can never re-serve a stale note.
# The subject is free text, so it is written as a literal: one that opens
# with a quotation mark would otherwise make compose refuse the whole file.
VER_NOTE=$(git log -1 --format=%s 2>/dev/null || true)
set_env OIKONOME_VERSION_NOTE "${VER_NOTE:+$(dotenv_literal "$VER_NOTE")}"
set_env OIKONOME_VERSION_NOTE_FOR "$VER"

# build the baked manifest the admin console's version-history panel reads:
# the image carries no .git, so the history has to ship inside the package.
# It is GENERATED and gitignored.
# No-op without git or the anchor tag, which leaves an existing manifest
# exactly as shipped.
../scripts/gen-version-history.sh >/dev/null 2>&1 || true

# 2b. timezone — dates like "today" and the daily-email window follow the
# household's clock, not UTC. Detect once from the host; editable in .env.
# A presence test, not a value test: `OIKONOME_TZ=` left empty on purpose
# (UTC) is the operator's choice and is kept.
if ! grep -Eq "^[[:space:]]*(export[[:space:]]+)?OIKONOME_TZ[[:space:]]*=" .env 2>/dev/null; then
  HOST_TZ=$(timedatectl show -p Timezone --value 2>/dev/null ||
            cat /etc/timezone 2>/dev/null ||
            readlink /etc/localtime 2>/dev/null | sed 's|.*/zoneinfo/||' || true)
  if [ -n "${HOST_TZ:-}" ]; then
    set_env OIKONOME_TZ "$HOST_TZ"
    ok "Timezone $HOST_TZ (from the host; change OIKONOME_TZ in docker/.env)"
  fi
fi

# docker/.env can name the external-database overlay while this host's
# compose leaves it out (db_state in scripts/env-file.sh). An instance that
# already runs on the bundled database keeps running on it; a new one is not
# started on a database its operator did not ask for, and one on the external
# database is never moved off it.
DB_STATE=$(db_state "$PWD" "$COMPOSE" "$ENGINE")
DB_SAID=$(db_state_say "$DB_STATE" "$(data_dir_resolve "$PWD" ../data/postgres)")
case $DB_STATE in
  mismatch)
    die "Stopped, nothing was started: $DB_SAID. Run this the way the instance was started, with COMPOSE_FILE set in the environment (docs/quickstart.md → External database)." ;;
  pending)
    warn "Note: $DB_SAID. This install starts it on the external one; what is in the bundled database is neither copied there nor deleted." ;;
  ignored)
    DB_AT=$(bundled_db_present "$PWD") || DB_AT=""
    if [ -z "$DB_AT" ] && [ -z "$(db_container_on "$PWD" "$ENGINE")" ]; then
      die "Stopped, nothing was started: docker/.env names an external database (COMPOSE_FILE), but this host's compose does not read that setting from docker/.env, so everything would be stored in the bundled database instead. Use Docker's compose, which reads it, or take the COMPOSE_FILE line out of docker/.env to use the bundled database (docs/quickstart.md → External database)."
    fi
    warn "Note: $DB_SAID. It keeps running there. Your data is in that folder and nowhere else (docs/quickstart.md → External database)." ;;
esac

# 3. data folder + engine quirks ---------------------------------------------
# Everything lives inside the install folder: code, docker/.env, and the
# database at ./data/postgres. Delete the folder (after `compose down`) and
# the install is gone. OIKONOME_DATA_DIR in .env overrides the location.
step 3 "Data folder"
# read the way compose reads it (quotes, comments, `export`), as an
# absolute path, so this creates the folder postgres will mount
DATA_DIR=$(data_dir_resolve "$PWD" ../data/postgres)
DEFAULT_DATA_DIR=$(canon_path ../data/postgres)
mkdir -p "$DATA_DIR" || die "Can't create $DATA_DIR"
# the admin console's backup/host-health cards read these via
# read-only binds — pre-create so compose never auto-creates them as root.
# ../models is the local categorizer's folder (bound read-only at /models):
# left to Docker it is created root-owned, and the documented "drop the
# model file into ./models" step then fails for the person installing.
mkdir -p ../backups ../ops-state ../ops-cmd ../models 2>/dev/null || true
# a backup folder moved by OIKONOME_BACKUP_DIR is the console's bind source
# too: create it here for the same reason, and open it to go=rx whether or
# not it already existed — the app container lists it under another uid,
# and a 0700 folder (what scripts/backup.sh used to create) reads there as
# "no backups". Only a folder the install's owner owns: one someone else
# shares with us keeps the mode they gave it. The dumps stay 0600.
if [ -n "${OIKONOME_BACKUP_DIR:-$(env_read OIKONOME_BACKUP_DIR)}" ]; then
  BACKUP_DIR=$(backup_dir_resolve "$PWD")
  mkdir -p "$BACKUP_DIR" 2>/dev/null || true
  _uid() { stat -c %u "$1" 2>/dev/null || stat -f %u "$1" 2>/dev/null; }
  if [ -d "$BACKUP_DIR" ] && [ "$(_uid "$BACKUP_DIR")" = "$(_uid ..)" ]; then
    chmod u=rwx,go=rx "$BACKUP_DIR" 2>/dev/null || true
  fi
fi
# ops-cmd is the console→host command drop-box. Default it CLOSED (0700)
# so the reboot lever is inert until the root-run
# scripts/install-host-reboot-watcher.sh enables it — that installer
# chowns this dir to the container's uid at 0700, so ONLY the app/worker
# container (not arbitrary local users or neighbour containers) can drop a
# reboot flag; a world-writable 1777 here would let anyone reboot the host.
chmod 0700 ../ops-cmd 2>/dev/null || true
if [ "$DATA_DIR" = "$DEFAULT_DATA_DIR" ]; then
  ok "Database lives at data/postgres (inside the install folder)"
else
  ok "Database lives at $DATA_DIR"
fi

# Rootless Podman: map the host user to the container's postgres user so the
# files in ./data stay owned by YOU (plain rm -rf works). Without this they
# would be owned by a subuid and need 'podman unshare' to touch.
OVERRIDE_MARK="# generated by install.sh — do not edit (regenerated on every run)"
if [ "$ENGINE" = podman ] && [ "$(podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null)" = "true" ]; then
  if [ -s compose.override.yaml ] && ! head -1 compose.override.yaml | grep -qF "$OVERRIDE_MARK"; then
    # the operator's own file stays as written
    grep -q 'keep-id:uid=999,gid=999' compose.override.yaml \
      || warn "Keeping your docker/compose.override.yaml. For data files you own, its postgres service needs: userns_mode: keep-id:uid=999,gid=999"
  else
    {
      echo "$OVERRIDE_MARK"
      echo "services:"
      echo "  postgres:"
      echo "    userns_mode: keep-id:uid=999,gid=999"
    } > compose.override.yaml
    ok "Rootless Podman: data files stay owned by you (plain rm -rf works)"
  fi
elif [ -f compose.override.yaml ] && head -1 compose.override.yaml | grep -qF "$OVERRIDE_MARK"; then
  rm -f compose.override.yaml   # engine changed; stale generated override
fi

# 4. build + start -----------------------------------------------------------
step 4 "Build + start"
# Major Postgres upgrade: a data folder written by an older major can't be
# opened by the newer server image — scripts/pg-major-migrate.sh dumps with
# the old image, keeps the old folder aside, and reloads into the new one
# (no-op when the majors already match or the database is external).
# After the override above: the script reads the old folder as the user
# compose gives the postgres service, whatever that file says.
"$(cd .. && pwd)/scripts/pg-major-migrate.sh" "$(cd .. && pwd)" 9>&- || die "Postgres major-version migration failed — see above; your data folder was not changed or was kept aside"

echo "  Building the app image and starting 4 services (app, worker,"
echo "  postgres, redis). First build downloads base images — a few minutes;"
echo "  upgrades are much faster."
BUILD_LOG=$(mktemp /tmp/oikonome-install-XXXXXX.log)
if ! spin "$BUILD_LOG" "building + starting" $COMPOSE up -d --build; then
  warn "Build failed — last 25 log lines:"
  tail -25 "$BUILD_LOG"
  echo "  Full log: $BUILD_LOG"
  exit 1
fi

# 5. wait until ready --------------------------------------------------------
step 5 "Health check"
TRIES=60
for i in $(seq 1 $TRIES); do
  # effective port = environment first, then .env — same order compose uses
  PORT=$(env_read OIKONOME_PORT)
  PORT=${OIKONOME_PORT:-${PORT:-8042}}
  # the address it is published on: localhost answers only a wildcard bind
  PROBE_HOST=$(probe_host "${OIKONOME_BIND_ADDRESS:-$(env_read OIKONOME_BIND_ADDRESS)}")
  if curl -sf "http://${PROBE_HOST}:${PORT}/readyz" >/dev/null 2>&1; then
    [ -t 1 ] && printf '\r\033[K'
    ok "App is up — database migrated, all services healthy ($((i * 5))s)"
    # The commit that has now migrated this database. The next
    # `oikonome.sh install` compares it with the code it is about to
    # install and snapshots the database whenever they differ — however
    # the new code arrived (its own pull, a `git pull` by hand, main
    # checked out again after a rollback). Written only here, once the
    # stack is healthy: a failed install leaves the old record, so the
    # retry snapshots too. Empty outside a git checkout, where every
    # upgrade snapshots anyway.
    set_env OIKONOME_INSTALLED_COMMIT "$(git -C .. rev-parse -q --verify HEAD 2>/dev/null || true)"
    # opt-in local LLM: the ollama container is already up (COMPOSE_PROFILES
    # includes llm), but the model still has to be pulled once into its
    # volume. Do it now so smart categorization works on first sync.
    if [ "${LLM_ENABLED:-}" = 1 ]; then
      # scope to THIS install's project — the service label alone matches
      # every oikonome instance on the host, and the model then lands in
      # some OTHER instance's ollama container (leaving this one empty)
      PROJ=$(env_read COMPOSE_PROJECT_NAME)
      OLLAMA_CT=$($ENGINE ps \
                    --filter "label=com.docker.compose.project=${PROJ:-oikonome}" \
                    --filter "label=com.docker.compose.service=ollama" \
                    --format '{{.Names}}' 2>/dev/null | head -1)
      if [ -n "$OLLAMA_CT" ]; then
        # ollama's API takes a few seconds after container start
        for _ in $(seq 1 30); do
          $ENGINE exec "$OLLAMA_CT" ollama list >/dev/null 2>&1 && break; sleep 2
        done
        LLM_PULL=$(env_read OIKONOME_LLM_MODEL)
        if $ENGINE exec "$OLLAMA_CT" ollama pull "${LLM_PULL:-qwen2.5:1.5b}" >/dev/null 2>&1; then
          ok "Smart-categorization model ready (${LLM_PULL:-qwen2.5:1.5b})"
        else
          warn "Model download didn't finish — retry any time: ./oikonome.sh llm on"
        fi
      else
        warn "LLM container not found — enable later: ./oikonome.sh llm on"
      fi
    fi
    ROOT_DIR=$(cd .. && pwd)
    if [ "$DATA_DIR" = "$DEFAULT_DATA_DIR" ]; then
      echo "  Everything lives in: $ROOT_DIR  (code, config, and data)"
    else
      echo "  Install folder: $ROOT_DIR   Database: $DATA_DIR"
    fi
    SETUP_TOKEN=$(env_read OIKONOME_SETUP_TOKEN)
    # first LAN address of this machine — the localhost link is useless
    # when the browser is on another machine. Only when the port answers on
    # every interface: published on one address, that one is the only link.
    HOST_IP=""
    if [ "$PROBE_HOST" = localhost ]; then
      HOST_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
      [ -n "$HOST_IP" ] || HOST_IP=$(ipconfig getifaddr en0 2>/dev/null || true)
    fi
    # open-right box: no right border and no padding, so lines of any
    # length (long URLs, wide tokens) can never overflow the frame
    B() { printf "  │  %s\n" "$1"; }
    echo
    echo "  ┌────────────────────────────────────────────────────────────"
    # claimed instances 303 the setup link to login — curl -sf calls a 3xx
    # success, so require the actual setup FORM (200) before printing the
    # "create your account" box on an upgrade
    # Probe WITHOUT the token in the URL, so it never rides a request line
    # into the access log: GET / redirects to /setup while the instance is
    # unclaimed and to /app/ once it is (a tokenless GET /setup itself is
    # a 403 by design, so it cannot be the probe).
    CLAIM_PROBE=$(curl -s -o /dev/null -w '%{redirect_url}' \
        "http://${PROBE_HOST}:${PORT}/" 2>/dev/null || true)
    if [ -n "$SETUP_TOKEN" ] && case "$CLAIM_PROBE" in */setup) true ;; *) false ;; esac; then
      if [ -n "${OIKONOME_ASSUME_YES:-}" ] || [ ! -t 1 ]; then
        # non-interactive (the console's reset re-runs this through the
        # host agent, which captures stdout to a log the console shows):
        # the one-time claim token must not ride there. A terminal
        # operator sees the full link; anyone else is told where it is.
        B "No account yet. Run './oikonome.sh status' on the host to see"
        B "the one-time claim link (withheld from this log on purpose)."
      else
        # unclaimed instance: the ONLY way in is this one-time setup link
        B "Create your account with this one-time link:"
        B ""
        B "  http://${PROBE_HOST}:${PORT}/setup?token=${SETUP_TOKEN}"
        [ -n "$HOST_IP" ] \
          && B "  http://${HOST_IP}:${PORT}/setup?token=${SETUP_TOKEN}" \
          && B "  (use this one from another machine)"
      fi
    else
      B "Open:   http://${PROBE_HOST}:${PORT}"
      [ -n "$HOST_IP" ] && B "        http://${HOST_IP}:${PORT}  (from another machine)"
    fi
    B ""
    B "1. The setup wizard creates your account."
    B "2. Help (?) has guides; Feedback reaches the instance operator."
    B ""
    # Podman has no daemon to apply `restart:` at boot — say so where the
    # operator is looking, rather than let the first reboot find out
    if [ "$ENGINE" = podman ]; then
      B "Reboots:     Podman won't restart the stack by itself — run"
      B "             ./oikonome.sh start-at-boot   once to add a systemd unit"
    fi
    B "Stop:        $COMPOSE down   (data kept)"
    B "Upgrade:     ./oikonome.sh install"
    B "Start over:  ./oikonome.sh uninstall   (removes everything)"
    echo "  └────────────────────────────────────────────────────────────"
    echo
    exit 0
  fi
  # progress bar over the 5-minute wait (plain dots when not a tty)
  if [ -t 1 ]; then
    FILL=$((i * 30 / TRIES))
    printf '\r  [%-30s] waiting for the app… %ds ' \
      "$(printf '#%.0s' $(seq 1 $((FILL > 0 ? FILL : 1))))" $((i * 5))
  else
    printf "."
  fi
  sleep 5
done
echo
warn "Still not responding after 5 minutes. Last app logs:"
echo
# Never the raw log: its access-log lines carry every one-time link
# (password reset, invite, email verification) members opened meanwhile,
# and when the admin console runs this the output lands in a file other
# accounts on the host can read. `oikonome.sh logs` run non-interactively
# is the one scrubbed snapshot, so the tail comes from there.
OIKONOME_ASSUME_YES=1 "$(cd .. && pwd)/oikonome.sh" logs 2>&1 | tail -25 || true
echo
echo "  Full logs:  ./oikonome.sh logs"
exit 1
