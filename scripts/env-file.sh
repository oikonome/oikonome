# Shared docker/.env readers — sourced by oikonome.sh, install.sh, scripts/backup.sh,
# uninstall.sh and scripts/pg-major-migrate.sh, so every script that acts on
# the database folder or the database itself reads the setting the way
# compose does. A literal `grep ^KEY= | cut` read keeps the quotes of
# KEY="…", keeps a trailing ` # comment`, misses `export KEY=` and returns
# every line of a key set twice; compose strips, drops, accepts and takes
# the last. When the two disagree the stack runs on one folder while a
# reset deletes (or an uninstall keeps, or a major-version migration looks
# in) another.

# dotenv_get FILE KEY — KEY from FILE read the way compose reads it: the
# last assignment wins, a leading `export ` and a trailing CR are dropped, a
# quoted value loses its quotes and an unquoted one its trailing
# ` # comment`. Prints nothing when FILE or KEY is absent.
dotenv_get() {
  [ -f "$1" ] || return 0
  awk -v k="$2" -v q="'" '
    { sub(/\r$/, "") }
    $0 ~ "^[ \t]*(export[ \t]+)?" k "[ \t]*=" {
      v = $0
      sub("^[ \t]*(export[ \t]+)?" k "[ \t]*=[ \t]*", "", v)
      c = substr(v, 1, 1)
      if (c == "\"" || c == q) {
        v = substr(v, 2); i = index(v, c); if (i) v = substr(v, 1, i - 1)
      } else {
        sub(/[ \t]+#.*$/, "", v); sub(/[ \t]+$/, "", v)
      }
      val = v; seen = 1
    }
    END { if (seen) print val }' "$1"
}

# env_file_set FILE KEY [VALUE] — replace every spelling of KEY in FILE
# (`export KEY=`, `KEY = …`: a left-over line that compose reads after ours
# would win) by one KEY=VALUE line, or by nothing when no VALUE argument is given.
# The only writer of docker/.env, whose master key exists nowhere else: the
# new text goes into a file beside it, owner-only from its first byte, is
# read back and compared, and only then renamed over FILE. Returns 1 with
# FILE as it was when any of that fails (a full disk, say).
env_file_set() {
  local file=$1 key=$2 tmp want rc=0
  want=""
  if [ -e "$file" ]; then
    want=$(grep -Ev "^[[:space:]]*(export[[:space:]]+)?${key}[[:space:]]*=" "$file") || rc=$?
    # 1 is "no other line"; anything above it is a file that was not read
    [ "$rc" -le 1 ] || return 1
  fi
  if [ $# -ge 3 ]; then want="$want${want:+
}$key=$3"; fi
  tmp=$(mktemp "$file.XXXXXX") || return 1
  if { [ -z "$want" ] || printf '%s\n' "$want" > "$tmp"; } 2>/dev/null \
      && [ "$(cat "$tmp")" = "$want" ] \
      && chmod 600 "$tmp" && mv "$tmp" "$file"; then
    return 0
  fi
  rm -f "$tmp"
  return 1
}

# canon_path PATH — PATH made absolute (against $PWD), `.` and `..` folded
# lexically (exactly what compose does to a bind-mount source before it
# hands it to the engine), then the longest part of it that exists resolved
# through symlinks. Two spellings of one folder print the same string, so a
# "is this inside the install folder" test can compare prefixes safely —
# `$HERE/docker/../../x` is NOT inside $HERE, though it starts with it.
canon_path() {
  local p=$1 seg out="" d rest=""
  local -a segs
  case $p in /*) : ;; *) p="$PWD/$p" ;; esac
  IFS=/ read -ra segs <<< "$p"
  for seg in "${segs[@]}"; do
    case $seg in
      ""|.) : ;;
      ..) out=${out%/*} ;;
      *) out="$out/$seg" ;;
    esac
  done
  [ -n "$out" ] || out=/
  # the deepest ancestor that can be entered (a database folder is often
  # mode 0700 and owned by the container's uid: it is kept as spelled)
  d=$out
  while [ "$d" != / ] && ! { [ -d "$d" ] && [ -x "$d" ]; }; do
    rest="/${d##*/}$rest"
    d=${d%/*}; [ -n "$d" ] || d=/
  done
  local real
  real=$(cd -P "$d" 2>/dev/null && pwd -P) && d=$real
  [ "$d" = / ] && d=""
  out="$d$rest"
  printf '%s\n' "${out:-/}"
}

# data_dir_resolve DOCKER_DIR DEFAULT — the database folder the postgres
# service mounts, as a canonical absolute path: OIKONOME_DATA_DIR from the
# environment first, then DOCKER_DIR/.env (the precedence compose applies),
# relative values resolved against DOCKER_DIR as compose resolves them.
# DEFAULT (resolved the same way) when it is unset; empty when DEFAULT is.
data_dir_resolve() {
  local dir=$1 v
  v=${OIKONOME_DATA_DIR:-$(dotenv_get "$dir/.env" OIKONOME_DATA_DIR)}
  v=${v:-$2}
  [ -n "$v" ] || return 0
  case $v in /*) : ;; *) v="$dir/$v" ;; esac
  canon_path "$v"
}

# probe_host BIND_ADDRESS — the host part of a URL that reaches the app
# port from this machine. With OIKONOME_BIND_ADDRESS pinned to one address
# the port is published there only, so `localhost` finds nothing and every
# readiness probe reads a healthy app as down; a wildcard (or unset) bind
# answers on loopback. IPv6 literals are bracketed for use in a URL.
probe_host() {
  case ${1:-} in
    ""|0.0.0.0|::|"[::]") echo localhost ;;
    \[*\]) echo "$1" ;;
    *:*) echo "[$1]" ;;
    *) echo "$1" ;;
  esac
}

# backup_dir_resolve DOCKER_DIR — the folder scheduled and manual backups
# land in and the admin console reads (compose binds it at /state/backups):
# OIKONOME_BACKUP_DIR from the environment first, then DOCKER_DIR/.env, a
# relative value resolved against DOCKER_DIR as compose resolves a bind
# source; DOCKER_DIR/../backups when unset.
backup_dir_resolve() {
  local dir=$1 v
  v=${OIKONOME_BACKUP_DIR:-$(dotenv_get "$dir/.env" OIKONOME_BACKUP_DIR)}
  v=${v:-../backups}
  case $v in /*) : ;; *) v="$dir/$v" ;; esac
  canon_path "$v"
}

# pg_data_version DIR ENGINE IMAGE — the PG_VERSION of the Postgres data
# folder DIR. Prints the major and returns 0; prints nothing and returns 0
# when DIR holds no cluster (absent, or no PG_VERSION in it); returns 2
# when DIR exists but its contents cannot be read. Under rootful Docker the
# postgres entrypoint hands the folder to the container's uid at mode 0700,
# so the host user who runs the upgrade cannot look inside, and reading
# that as "no database" is how an upgrade would start a new server major
# on an old cluster. That case is read from inside a throwaway container
# of IMAGE (the stack's own postgres image, so nothing extra is pulled),
# the same way a reset deletes those files. label=disable: the folder
# carries the postgres container's private SELinux label, which a probe
# must neither be refused by nor overwrite.
pg_data_version() {
  local dir=$1 engine=$2 image=$3 out
  [ -e "$dir" ] || return 0
  if [ -r "$dir" ] && [ -x "$dir" ]; then
    if [ -f "$dir/PG_VERSION" ] && [ -r "$dir/PG_VERSION" ]; then
      tr -dc '0-9' < "$dir/PG_VERSION"; echo
      return 0
    fi
    [ -e "$dir/PG_VERSION" ] || return 0
  fi
  out=$("$engine" run --rm --network none --security-opt label=disable \
          --entrypoint sh -v "$dir":/d:ro "$image" \
          -c 'if [ -f /d/PG_VERSION ]; then cat /d/PG_VERSION; else echo none; fi' \
          2>/dev/null) || return 2
  out=$(printf '%s' "$out" | tr -d '\r\n ')
  case $out in
    none) return 0 ;;
    *[!0-9]*|"") return 2 ;;
  esac
  echo "$out"
}

# ── which database is really in use ──────────────────────────────────────────
# docker/.env names the external-database overlay in COMPOSE_FILE, but that
# is a wish until compose reads it: podman-compose takes COMPOSE_FILE from
# the environment alone, leaves the overlay out without a word, and the app
# runs on the bundled database. So a script that saves, replaces or deletes
# the database asks what compose renders and what the app was started on.

# db_named_external DOCKER_DIR — true when the environment or docker/.env
# asks for the overlay.
db_named_external() {
  case "${COMPOSE_FILE:-} $(dotenv_get "$1/.env" COMPOSE_FILE)" in
    *external-db*) return 0 ;;
  esac
  return 1
}

# db_rendered DOCKER_DIR COMPOSE — "external" or "bundled" as compose renders
# the stack from this shell; nothing when it cannot say. The rendering holds
# every password: it is only matched here, never printed. The placeholders
# stand in for what a first install has yet to mint, or compose would render
# nothing.
db_rendered() {
  local out
  out=$(cd "$1" && POSTGRES_PASSWORD=x OIKONOME_APP_PASSWORD=x \
          OIKONOME_ADMIN_PASSWORD=x OIKONOME_MASTER_KEY=x OIKONOME_DB_HOST=x \
          $2 config 2>/dev/null) || return 0
  case $out in
    # only the overlay defines the maintenance connection
    *OIKONOME_MAINT_DSN*) echo external ;;
    *@postgres:5432/oikonome*) echo bundled ;;
  esac
}

# db_container_on DOCKER_DIR ENGINE — "external" or "bundled": the database
# this instance's app container was started on, running or stopped. Nothing
# when there is no such container.
db_container_on() {
  local proj name all dsn
  proj=$(dotenv_get "$1/.env" COMPOSE_PROJECT_NAME)
  for all in "" -a; do
    name=$($2 ps $all --filter "label=com.docker.compose.project=${proj:-oikonome}" \
             --filter "label=com.docker.compose.service=app" \
             --format '{{.Names}}' 2>/dev/null | head -1) || name=""
    [ -z "$name" ] || break
  done
  [ -n "$name" ] || return 0
  dsn=$($2 inspect "$name" --format '{{range .Config.Env}}{{println .}}{{end}}' \
          2>/dev/null | grep '^OIKONOME_ADMIN_DSN=' | head -1) || return 0
  case $dsn in
    *@postgres:5432/oikonome) echo bundled ;;
    ?*) echo external ;;
  esac
}

# bundled_db_present DOCKER_DIR — prints the bundled database's folder when a
# database is in it (or a checked copy an interrupted major upgrade left
# beside it). A folder this user cannot open belongs to the database
# container and counts as holding one.
bundled_db_present() {
  local d v
  d=$(data_dir_resolve "$1" ../data/postgres)
  for v in "$d" "$d".pg*-verified; do
    [ -e "$v" ] || continue
    if [ -e "$v/PG_VERSION" ] || ! { [ -r "$v" ] && [ -x "$v" ]; }; then
      printf '%s\n' "$v"
      return 0
    fi
  done
  return 1
}

# db_state DOCKER_DIR COMPOSE ENGINE — one word:
#   bundled   the overlay is not asked for
#   external  it is, and nothing says the app is anywhere else
#   ignored   it is, but compose leaves it out: the bundled database is used
#   pending   compose would use it, but the app still runs on the bundled one
#   mismatch  the app runs on the external one, and compose, run from here,
#             would bring it up on the bundled one
db_state() {
  local will is
  db_named_external "$1" || { echo bundled; return 0; }
  will=$(db_rendered "$1" "$2")
  is=$(db_container_on "$1" "$3")
  case "$will/$is" in
    bundled/external) echo mismatch ;;
    external/bundled) echo pending ;;
    bundled/*|/bundled) echo ignored ;;
    *) echo external ;;
  esac
}

# db_state_say STATE FOLDER — the plain explanation of a state in which
# docker/.env and the running database differ; nothing for the other two.
db_state_say() {
  case $1 in
    ignored) printf '%s' "docker/.env names an external database (COMPOSE_FILE), but this host's compose does not read that setting from docker/.env, so the app uses the bundled database in $2" ;;
    pending) printf '%s' "docker/.env names an external database (COMPOSE_FILE), but the app still runs on the bundled database in $2" ;;
    mismatch) printf '%s' "the app runs on the external database, but compose, run from this shell, would start it on the bundled one: this host's compose reads COMPOSE_FILE only from the environment, and it is not set here" ;;
  esac
}

# llm_mem_limit MODEL — the ollama container's memory cap for MODEL, from
# the size its name gives ("llama3.1:8b"). Prints nothing and returns 1 when
# the name gives none ("mistral") or names weights stored wider than the
# usual four bits: a guess that is too low gets the runner killed, so the
# caller says so instead. It has to fit the LARGEST model wired up, so
# callers only ever raise it.
# Measured: qwen2.5vl:7b peaks ~8 GB parsing one receipt photo — under a
# 3600m cap the runner is memcg-OOM-killed mid-parse and every receipt
# upload 500s. Vision models carry image-token buffers on top of
# weights, so they rank above the same-size chat tier.
llm_mem_limit() {
  local name n gb
  local sized='(^|[^a-z0-9.])(([0-9]+)x)?([0-9]+)(\.[0-9]+)?([bm])([^a-z0-9]|$)'
  name=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')
  case $name in *q5*|*q6*|*q8*|*fp16*|*bf16*|*f16*|*fp32*|*f32*) return 1;; esac
  [[ $name =~ $sized ]] || return 1
  if [ "${BASH_REMATCH[6]}" = m ]; then
    n=1                                   # millions of parameters
  else
    # billions, a fraction rounded up; "8x7b" is eight sevens
    n=$(( 10#${BASH_REMATCH[4]} * 10#${BASH_REMATCH[3]:-1} ))
    if [ -n "${BASH_REMATCH[5]}" ]; then n=$((n + 1)); fi
  fi
  if   [ "$n" -le 3 ];  then gb=0         # the smallest tier, 3600m
  elif [ "$n" -le 7 ];  then gb=6
  elif [ "$n" -le 8 ];  then gb=7
  elif [ "$n" -le 14 ]; then gb=10
  else gb=$(( (n * 7 + 9) / 10 + 2 ))     # weights, and the context's cache
  fi
  case $name in
    *vl*|*vision*|*llava*|*minicpm-v*)
      if [ "$gb" = 0 ]; then gb=6; else gb=$((gb + 4)); fi;;
  esac
  if [ "$gb" = 0 ]; then printf 3600m; else printf '%sg' "$gb"; fi
}
# mem_to_mb SIZE — a compose memory size as whole MB, rounded up, for the
# only-raise comparison. Reads what compose reads: a number, a fraction
# allowed, then b, k, m, g or t in either case, alone or as gb / gib; plain
# digits are bytes. Prints nothing and returns 1 for anything else, so a
# caller never takes a size it could not read for a small one.
mem_to_mb() {
  printf '%s\n' "$1" | awk '
    { s = tolower($0) }
    s !~ /^[0-9]+(\.[0-9]+)? ?([kmgt]i?b?|b)?$/ { exit 1 }
    {
      n = s + 0; u = s; gsub(/[^a-z]/, "", u); u = substr(u, 1, 1)
      mb = u == "t" ? n * 1048576 : u == "g" ? n * 1024 : u == "m" ? n \
         : u == "k" ? n / 1024 : n / 1048576
      whole = int(mb); if (whole < mb) whole++
      printf "%d", whole
    }'
}

# dotenv_literal TEXT — TEXT as a docker/.env value every reader takes
# literally: single-quoted, so no quote, `#` or `$` in it means anything to
# compose. What a single-quoted value cannot hold is swapped for a look-alike
# (an apostrophe, a backslash), and `${` is split because podman-compose
# expands it inside quotes too. For free text shown to people, not for
# values that must survive to the byte.
dotenv_literal() {
  local v=$1 apos="'" brace='${'
  v=$(printf '%s' "$v" | tr -d '\000-\037')
  v=${v//$apos/’}
  v=${v//\\//}
  v=${v//"$brace"/\$ \{}
  printf "'%s'" "$v"
}
