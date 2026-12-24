"""A staged install folder and a stand-in container engine, for driving the
lifecycle scripts (oikonome.sh, install.sh, uninstall.sh,
scripts/pg-major-migrate.sh) without a real engine or database.

The stand-in `docker` answers what the scripts ask of compose and of the
bundled postgres container from environment knobs, and appends what it was
asked to do to STUB_LOG, so a test can assert on the effect rather than on
the script's text. Every value it hands back is synthetic.
"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

DOCKER = r'''#!/bin/sh
log="${STUB_LOG:-/dev/null}"
echo "ARGS: $*" >> "$log"
if [ "$1" = compose ]; then
  shift
  # STUB_BAD_CONFIG: a required setting is blank, and compose refuses every
  # command before it runs anything
  [ -z "${STUB_BAD_CONFIG:-}" ] || [ "$1" = version ] \
    || { echo "required variable is missing a value" >&2; exit 1; }
  case "$1" in
    version) exit 0 ;;
    config)
      # STUB_RENDER: which database the rendered stack is on, whatever
      # docker/.env says ("external" or "bundled"; unset: no output at all).
      # An exported COMPOSE_FILE is always followed, as podman-compose does
      r=${STUB_RENDER:-}
      if [ -n "$r" ]; then
        case ${COMPOSE_FILE:-} in *external-db*) r=external ;; esac
      fi
      case $r in
        external) echo "      OIKONOME_ADMIN_DSN: postgresql://dbadmin@db.example.test:5432/ledger?sslmode=require"
                  echo "      OIKONOME_MAINT_DSN: postgresql://dbadmin@db.example.test:5432/postgres?sslmode=require" ;;
        bundled)  echo "      OIKONOME_ADMIN_DSN: postgresql://postgres@postgres:5432/oikonome" ;;
      esac
      exit 0 ;;
    up)
      # STUB_MIGRATE_FAILS: the live database does not survive its
      # migration, so an `up` that names no service (and so runs migrate)
      # exits 1 until a dump has been loaded over it
      if [ -n "${STUB_MIGRATE_FAILS:-}" ] && ! grep -q LOAD-BEGIN "$log"; then
        named=""; shift
        for a in "$@"; do case $a in -*) : ;; *) named=1 ;; esac; done
        [ -n "$named" ] || exit 1
      fi
      # STUB_UP_FAIL_AT=N: the Nth `compose up` exits 1, the way docker
      # compose v2 does when a one-shot service it waits on fails
      [ -n "${STUB_UP_FAIL_AT:-}" ] || exit 0
      n=$(( $(cat "$log.up" 2>/dev/null || echo 0) + 1 ))
      echo "$n" > "$log.up"
      [ "$n" = "$STUB_UP_FAIL_AT" ] && exit 1
      exit 0 ;;
    exec)
      shift; [ "$1" = -T ] && shift
      shift                      # service
      tool=$1; shift
      case $tool in
        caddy) exit "${STUB_CADDY_RELOAD_RC:-0}" ;;
        pg_isready) exit "${STUB_PG_READY_RC:-0}" ;;
        pg_dump)
          [ -n "${STUB_DUMP_FILE:-}" ] && cat "$STUB_DUMP_FILE"
          # STUB_DUMP_HANGS: the dump stops part-way until it is killed
          if [ -n "${STUB_DUMP_HANGS:-}" ]; then
            echo DUMPING >> "$log"; exec tail -f /dev/null
          fi
          exit "${STUB_DUMP_RC:-0}" ;;
        psql)
          sql=""
          for a in "$@"; do
            case $a in *SELECT*|*DROP*|*CREATE*) sql="$sql $a" ;; esac
          done
          case $sql in
            *information_schema.tables*) echo 5 ;;
            *string_agg*) echo "" ;;
            # STUB_NO_USERS_TABLE: the live database has no schema (until a
            # dump is loaded); STUB_NO_ANSWER: every question about it fails
            *pg_database*)
              [ -z "${STUB_NO_ANSWER:-}" ] || exit 2
              echo 1 ;;
            *"to_regclass('public.users')"*)
              [ -z "${STUB_NO_ANSWER:-}" ] || exit 2
              [ -z "${STUB_NO_USERS_TABLE:-}" ] && echo t || echo f ;;
            *"FROM users"*)
              if ! grep -q LOAD-BEGIN "$log"; then
                [ -z "${STUB_NO_ANSWER:-}" ] || exit 2
                [ -z "${STUB_NO_USERS_TABLE:-}" ] || exit 1
              fi
              echo "${STUB_USERS:-0}" ;;
            *DROP*) echo "DROPSQL:$sql" >> "$log" ;;
            *"CREATE ROLE"*)
              [ -z "${STUB_ROLE_RC:-}" ] || exit "$STUB_ROLE_RC"
              # STUB_NO_SLOTS: the app's connections use up the server's,
              # so nothing else gets in until it is stopped
              [ -z "${STUB_NO_SLOTS:-}" ] \
                || grep -q "ARGS: compose stop app worker" "$log" || exit 2
              for r in oikonome_app oikonome_admin; do
                case $sql in *"CREATE ROLE $r "*) echo "ROLE:$r" >> "$log" ;; esac
              done ;;
            "")
              cat > "$log.load"
              { echo "LOAD-BEGIN"; cat "$log.load"; echo "LOAD-END"; } >> "$log"
              # STUB_LOAD_ERR: the server refuses a row of the dump
              if [ -n "${STUB_LOAD_ERR:-}" ]; then
                printf '%b\n' "$STUB_LOAD_ERR" >&2; exit 3
              fi
              # STUB_NO_ROLES: a new server, where a grant to a role nobody
              # created stops the load
              if [ -n "${STUB_NO_ROLES:-}" ]; then
                for r in oikonome_app oikonome_admin; do
                  ! grep -q "^GRANT .* TO $r;" "$log.load" \
                    || grep -q "^ROLE:$r$" "$log" || exit 3
                done
              fi ;;
          esac
          exit 0 ;;
      esac
      exit 0 ;;
    run)
      # the external-database path: `run … migrate sh -c '<snippet>'` —
      # run the snippet against a recording psql
      while [ $# -gt 0 ] && [ "$1" != "-c" ]; do shift; done
      [ "$1" = "-c" ] || exit 0
      OIKONOME_MAINT_DSN=maint OIKONOME_ADMIN_DSN=admin \
        PATH="$STUB_BIN/psqlbin:$PATH" sh -c "$2"
      exit $? ;;
  esac
  exit 0
fi
case "$1" in
  inspect)
    # STUB_APP_ON: which database the app container was started on
    case ${STUB_APP_ON:-} in
      external) echo "OIKONOME_ADMIN_DSN=postgresql://oikonome_admin@db.example.test:5432/ledger?sslmode=require" ;;
      bundled)  echo "OIKONOME_ADMIN_DSN=postgresql://oikonome_admin@postgres:5432/oikonome" ;;
    esac
    exit 0 ;;
  network)
    # STUB_SUBNET: the compose network's address range
    [ -n "${STUB_SUBNET:-}" ] && echo "$STUB_SUBNET "
    exit 0 ;;
  image)
    # STUB_NO_IMAGE: `image inspect` finds no locally built image
    [ -n "${STUB_NO_IMAGE:-}" ] && exit 1
    exit 0 ;;
  run)
    [ -n "${STUB_RUN_OUT:-}" ] && echo "$STUB_RUN_OUT"
    exit "${STUB_RUN_RC:-0}" ;;
  ps)
    # STUB_RUNNING: some container of the project is up, whichever it is
    case " $* " in
      *compose.service=*) : ;;
      *) [ -n "${STUB_RUNNING:-}" ] && echo "$STUB_RUNNING" ;;
    esac
    # STUB_PG_CONTAINER: the running database container's name; asked for
    # by its service label, so it never answers for another service
    case " $* " in *"compose.service=postgres "*)
      [ -n "${STUB_PG_CONTAINER:-}" ] && echo "$STUB_PG_CONTAINER"
      exit 0 ;;
    esac
    # STUB_APP_CONTAINER: the name `ps` gives for a running container
    [ -n "${STUB_APP_CONTAINER:-}" ] && echo "$STUB_APP_CONTAINER"
    exit 0 ;;
  exec)
    case " $* " in *" pg_dump "*)
      [ -n "${STUB_DUMP_FILE:-}" ] && cat "$STUB_DUMP_FILE"
      exit "${STUB_DUMP_RC:-0}" ;;
    esac
    # `exec <container> oikonome clear-2fa --preview …` prints STUB_PREVIEW
    case " $* " in
      *" --preview "*) [ -n "${STUB_PREVIEW:-}" ] && printf '%b\n' "$STUB_PREVIEW" ;;
    esac
    exit 0 ;;
esac
exit 0
'''

PSQL = r'''#!/bin/sh
for a in "$@"; do echo "PSQLARG:$a" >> "${STUB_LOG:-/dev/null}"; done
# STUB_DROP_ALLOWED: the external server's answer to whether this role may
# drop and create the database (t or f; "down": the server does not answer)
case " $* " in *rolcreatedb*)
  [ "${STUB_DROP_ALLOWED:-t}" != down ] || exit 2
  echo "${STUB_DROP_ALLOWED:-t}" ;;
esac
exit 0
'''


PG_ISREADY = '#!/bin/sh\nexit "${STUB_PG_READY_RC:-0}"\n'
PG_DUMP = '#!/bin/sh\n[ -z "${STUB_DUMP_FILE:-}" ] || cat "$STUB_DUMP_FILE"\n'


def make_bin(root: Path, no_sleep: bool = False,
             curl_fails: bool = False) -> Path:
    binp = root / "bin"
    (binp / "psqlbin").mkdir(parents=True)
    (binp / "docker").write_text(DOCKER)
    (binp / "psqlbin" / "psql").write_text(PSQL)
    (binp / "psqlbin" / "pg_isready").write_text(PG_ISREADY)
    (binp / "psqlbin" / "pg_dump").write_text(PG_DUMP)
    if no_sleep:
        quiet_sleep(binp)
    if curl_fails:
        (binp / "curl").write_text("#!/bin/sh\nexit 7\n")
    for f in binp.rglob("*"):
        if f.is_file():
            f.chmod(0o755)
    return binp


def quiet_sleep(binp: Path) -> None:
    """Make every wait in the scripts return at once."""
    (binp / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (binp / "sleep").chmod(0o755)


def stage(tmp: Path, env_text: str, with_compose: bool = False) -> Path:
    """An install folder holding the real oikonome.sh, uninstall.sh and
    scripts/, a docker/.env, and an install.sh that only records it ran."""
    inst = tmp / "install"
    inst.mkdir()
    shutil.copy(ROOT / "oikonome.sh", inst / "oikonome.sh")
    shutil.copy(ROOT / "uninstall.sh", inst / "uninstall.sh")
    shutil.copytree(ROOT / "scripts", inst / "scripts")
    (inst / "docker").mkdir()
    if with_compose:
        shutil.copy(ROOT / "docker" / "compose.yaml",
                    inst / "docker" / "compose.yaml")
    if env_text is not None:
        (inst / "docker" / ".env").write_text(env_text)
    (inst / "backups").mkdir()
    (inst / "install.sh").write_text(
        "#!/bin/sh\necho ran >> \"$(dirname \"$0\")/install-ran\"\n")
    (inst / "install.sh").chmod(0o755)
    return inst


def run_env(binp: Path, log: Path, **extra) -> dict:
    env = dict(os.environ, PATH=f"{binp}:{os.environ['PATH']}",
               STUB_LOG=str(log), STUB_BIN=str(binp))
    for k in ("OIKONOME_ASSUME_YES", "OIKONOME_DATA_DIR",
              "OIKONOME_KEEP_MASTER_KEY"):
        env.pop(k, None)
    env.update({k: str(v) for k, v in extra.items()})
    return env


def tempdir(test) -> Path:
    t = tempfile.TemporaryDirectory()
    test.addCleanup(t.cleanup)
    return Path(t.name)


def bash(script: str, cwd=None, env=None) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", script], cwd=cwd, env=env,
                          capture_output=True, text=True)
