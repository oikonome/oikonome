"""A Postgres major upgrade reloads into a server of the NEW major.

The bundled database runs an image built locally from the base named in
compose.yaml, under a tag that stays the same across majors. Compose only
builds that tag when it is missing, so on an existing install a plain
`compose up` starts the image cached from the OLD major: the reload lands in
a fresh old-major cluster, the migration reports success and deletes its
dump, and the next rebuild starts the new major on that folder, where
postgres refuses the files and restarts in a loop. The migration must build
the image from the new base before it starts the new cluster, and must
refuse to reload into a server of any other major.

The data folder holds a whole cluster at every moment. A run that stops
part-way (an error, a kill, a power cut) must not leave a new-major folder
without the data in it there: the next run would read its version, find
nothing to migrate, and the app would start on an empty database while the
real one sat in a renamed folder nobody mentions.

The stand-in engine keeps one cached image per tag, and behaves like
compose: `up` builds only a missing image, `build` rebuilds it from the
base_image line, the postgres service mounts OIKONOME_DATA_DIR when it is
set and the install's own folder otherwise, and the server initialises an
empty folder with its own major. A finished load leaves a `loaded` file in
the cluster it went into. Like podman-compose, it has no `rm`, a database
container stays until `down` removes it, and `up` waits for ever on one that
is still there. What it starts inherits the caller's descriptors, as a
podman container's monitor does, so it notes any call that comes with
descriptor 9, the maintenance lock.
"""

import ctypes
import re
import sys
import time
import unittest

from . import lifecycle_stub as ls

ROOT = ls.ROOT

ENGINE = r'''#!/bin/sh
st="$STUB_STATE"
echo "ARGS: $*" >> "$st/log"
if { true >&9; } 2>/dev/null; then echo "$*" >> "$st/lock-inherited"; fi
facts='rows\toikonome: public.accounts\t3\nrow security\toikonome: public.accounts\ton=true\n'
base_major() {
  grep -oE 'base_image: docker.io/library/postgres:[0-9]+' compose.yaml \
    | head -1 | grep -oE '[0-9]+$'
}
build() {
  if [ -n "${STUB_BUILD_NOOP:-}" ]; then
    [ -f "$tagged" ] || cp "$st/image" "$tagged"
    return 0
  fi
  base_major > "$tagged"
}
tagged="$st/image${OIKONOME_DB_TAG:-}"     # the file is the tag
given="${STUB_ELSEWHERE:-${OIKONOME_DATA_DIR:-$STUB_DATA}}"
data=$(cat "$st/container" 2>/dev/null)
id_of() { od -An -tu8 -N8 "$1/global/pg_control"; }
server() {   # the cluster the container runs on its image, if it can
  [ -f "$data/PG_VERSION" ] || { cp "$st/ran" "$data/PG_VERSION"
    mkdir -p "$data/global"
    head -c 8 /dev/urandom > "$data/global/pg_control"; }
  cmp -s "$st/ran" "$data/PG_VERSION"
}
if [ "$1" = compose ]; then
  shift
  case "$1" in
    version) exit "${STUB_COMPOSE_RC:-0}" ;;
    config) printf '%s\n' "${STUB_CONFIG-  postgres:
    image: oikonome-postgres:acme}"
            [ -z "${STUB_MOUNT:-}" ] \
              || printf '    volumes: ["%s:/var/lib/postgresql/data"]\n' "$(eval "echo $STUB_MOUNT")"
            exit 0 ;;
    rm) echo "invalid choice: 'rm'" >&2; exit 2 ;;
    down) [ -n "${STUB_DOWN_FAILS:-}" ] && { echo "device busy" >&2; exit 1; }
          rm -f "$st/container"; exit 0 ;;
    build) build; exit $? ;;
    up)
      case " $* " in *" --build "*) build ;; esac
      [ -f "$tagged" ] || build
      # by hand compose replaces a container made for another folder, and
      # docker makes a folder that is missing
      if [ -n "${STUB_BY_HAND:-}" ]; then
        rm -f "$st/container"; mkdir -p "$given"
      fi
      [ -f "$st/container" ] && exec tail -f /dev/null
      [ -z "${STUB_RACED:-}" ] || given=$STUB_DATA   # somebody was faster
      echo "$given" > "$st/container"
      cp "$tagged" "$st/ran"     # whatever gets the tag later
      # as compose.yaml asks for it
      sed -n '/^  postgres:/,/^  redis:/s/^    restart: *//p' compose.yaml \
        | sed 's/.*OIKONOME_DB_RESTART.*/'"${OIKONOME_DB_RESTART:-unless-stopped}"'/' \
        >> "$st/restart"
      [ -z "${STUB_BY_HAND:-}" ] || { data=$given; server; }
      exit 0 ;;
  esac
  exit 0
fi
case "$1" in
  exec)
    shift; [ "$1" = -i ] && shift
    [ "$1" = c0ffee ] && [ -f "$st/container" ] || exit 125
    shift
    tool=$1; shift
    server || exit 2
    case $tool in
      pg_isready) exit 0 ;;
      psql)
        case "$*" in
          *server_version_num*) echo "$(cat "$st/ran")0000" ;;
          *datallowconn*) echo oikonome ;;
          *dbname=*) cat > /dev/null; printf "${STUB_NEW_FACTS:-$facts}" ;;
          *pg_control_system*) id_of "$data" ;;
          *relkind*) if [ -n "${STUB_ROWS:-}" ] || [ -f "$data/loaded" ]
                     then echo 7; else echo 0; fi ;;
          *ANALYZE*) [ -f "$data/loaded" ] && echo yes > "$data/analyzed" ;;
          *)   # the load
            cat > /dev/null
            echo yes > "$st/load-tried"
            case "${STUB_LOAD:-}" in
              fail) echo "ERROR: disk full" >&2; exit 3 ;;
              # `up -d` just now: compose replaced the container
              raced) echo "$STUB_DATA" > "$st/container"
                     mv "$st/container" "$st/another"; exit 125 ;;
              KILL|TERM|HUP) kill -$STUB_LOAD $PPID; exit 3 ;;
            esac
            [ -z "${STUB_TOUCHED:-}" ] || echo 2 > "$st/control"
            echo yes > "$data/loaded" ;;
        esac
        exit 0 ;;
    esac
    exit 0 ;;
  image) [ -f "$st/image" ] || exit 1
         case "$*" in *PG_MAJOR*|*.Env*) echo "PG_MAJOR=$(cat "$st/image")" ;;
                      *postgres:*-alpine) echo "id-${5##*:}" | sed 's/-alpine//' ;;
                      *id-*) echo "$5" ;;
                      *) echo "id-$(cat "$st/image")" ;; esac
         exit 0 ;;
  rmi) rm -f "$st/image-next"; exit 0 ;;
  tag) case "$2" in *-next) cp "$st/image-next" "$st/image"; exit $? ;; esac
       printf '%s\n' "$2" | sed 's/.*[-:]\([0-9][0-9]*\)\(-alpine\)*$/\1/' > "$st/image"
       exit 0 ;;
esac
mkdir -p "$st/others"      # containers outside the stack: name -> its mount
case "$1" in
  ps) case "$*" in
        *service=postgres*) [ ! -f "$st/container" ] || case "$*" in
                              *.ID*) echo c0ffee ;; *) echo acme_postgres_1 ;; esac ;;
        *label=oikonome.pgmig*) : ;;
        *) ls "$st/others" ;;
      esac
      exit 0 ;;
  container)
    case "$*" in *.Destination*)
      printf '/var/lib/postgresql/data\t%s\n' "$data"; exit 0 ;; esac
    for f in "$st"/others/*; do
      [ -f "$f" ] && printf '/%s\t%s\n' "${f##*/}" "$(cat "$f")"
    done
    exit 0 ;;
  rm) shift; [ "$1" = -f ] && shift; rm -f "$st/others/$1"; exit 0 ;;
  run)
    case "$*" in
      *oikonome.pgmig=*)     # the old major reads its copy
        printf "$facts" | sed 's/^/--@ /'; echo '--@@'
        echo 'CREATE ROLE postgres;'
        [ -n "${STUB_DUMP_CUT:-}" ] \
          || echo '-- PostgreSQL database cluster dump complete'
        [ -z "${STUB_DUMP:-}" ] || kill -$STUB_DUMP $PPID
        case "${STUB_DUMP:-}" in ?*) cat > /dev/null
          echo yes > "$st/reader-ended"; exit 137 ;; esac
        [ -z "${STUB_READER_RC:-}" ] || exit "$STUB_READER_RC"
        echo '--@end' ;;
      *-tu8*) id_of "$(printf '%s' "$*" | sed 's/.* -v \([^:]*\):.*/\1/')" ;;
      *cksum*) cat "$st/control" 2>/dev/null || echo 1 ;;
      *pg_control*) printf '%s\t/d\n' "${STUB_SIZE:-10}"
                    exit "${STUB_READ_RC:-0}" ;;
    esac
    exit 0 ;;
esac
exit 0
'''


class MajorUpgradeTests(unittest.TestCase):

    def _stage(self, cached_major="18"):
        t = ls.tempdir(self)
        inst = ls.stage(t, "COMPOSE_PROJECT_NAME=acme\n", with_compose=True)
        compose = inst / "docker" / "compose.yaml"
        src = compose.read_text()
        have = re.search(r"base_image: docker.io/library/postgres:(\d+)",
                         src).group(1)
        want = str(int(have) + 1)
        # the next release: the base names the next major
        compose.write_text(src.replace(
            f"base_image: docker.io/library/postgres:{have}-",
            f"base_image: docker.io/library/postgres:{want}-"))
        data = inst / "data" / "postgres"
        data.mkdir(parents=True)
        self._cluster(data, have, b"the old1")
        state = t / "state"
        state.mkdir()
        # every existing install already built its tag at the old major
        (state / "image").write_text(f"{cached_major or have}\n")
        binp = t / "bin"
        binp.mkdir()
        for name, body in (("docker", ENGINE), ("podman", ENGINE),
                           ("sudo", '#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n'),
                           ("sleep", "#!/bin/sh\nexit 0\n")):
            (binp / name).write_text(body)
            (binp / name).chmod(0o755)
        self.binp, self.state, self.t = binp, state, t
        return have, want, data, inst

    def _cluster(self, folder, major, ident):
        (folder / "global").mkdir(parents=True, exist_ok=True)
        (folder / "global" / "pg_control").write_bytes(ident)
        (folder / "PG_VERSION").write_text(f"{major}\n")

    def _migrate(self, inst, data, **knobs):
        return ls.bash(f'bash "{inst}/scripts/pg-major-migrate.sh" "{inst}"',
                       env=ls.run_env(self.binp, self.t / "unused",
                                      STUB_STATE=self.state, STUB_DATA=data,
                                      OIKONOME_MAINT_LOCK_WAIT=1, **knobs))

    def _run(self, **knobs):
        have, want, data, inst = self._stage()
        r = self._migrate(inst, data, **knobs)
        return r, have, want, data, inst

    def test_the_new_cluster_is_written_by_the_new_major(self):
        r, have, want, data, _ = self._run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((data / "PG_VERSION").read_text().strip(), want,
                         "the reload went into a cluster of the cached old "
                         "image, which the new server cannot open")
        self.assertIn(f"{have} → {want} migrated", r.stdout)

    def test_a_server_of_another_major_is_refused_with_the_way_back(self):
        r, have, _want, data, inst = self._run(STUB_BUILD_NOOP=1)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("YOUR DATABASE IS SAFE", r.stderr)
        self.assertNotIn("migrated", r.stdout)
        # the dump is kept, and the old folder never moved
        self.assertTrue(list((inst / "data").glob(
            f"postgres.pg{have}-to-*.sql")))
        self.assertIn("plain text", r.stderr)
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)

    def _assert_migrated(self, r, have, want, data):
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((data / "PG_VERSION").read_text().strip(), want)
        self.assertTrue((data / "loaded").exists(),
                        "the app would start on a database with nothing in it")
        self.assertTrue((data / "analyzed").exists(),
                        "without statistics the first pages take minutes")
        old = [p for p in data.parent.glob(f"postgres.pg{have}-*")
               if p.is_dir()]
        self.assertEqual(len(old), 1)
        self.assertEqual((old[0] / "PG_VERSION").read_text().strip(), have)
        self.assertEqual(list(data.parent.glob("postgres.pg*-loading")), [])
        self.assertEqual(list(data.parent.glob("postgres.pg*-verified*")), [])
        self.assertEqual(self._dumps(data), [],
                         "the whole database is left behind in plain text")

    def _dumps(self, data):
        return sorted(p.name for p in data.parent.glob("*pg*-to-*"))

    def test_a_run_that_stops_during_the_load_is_done_again(self):
        for how in ("fail", "KILL", "TERM"):
            with self.subTest(how):
                have, want, data, inst = self._stage()
                r = self._migrate(inst, data, STUB_LOAD=how)
                self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual((data / "PG_VERSION").read_text().strip(),
                                 have, "the data folder is not the old "
                                 "cluster any more, so the next run finds "
                                 "nothing to migrate")
                if how != "KILL":        # a killed run cannot say anything
                    self.assertIn("YOUR DATABASE IS SAFE", r.stderr)
                    self.assertIn("The app is stopped", r.stderr)
                self._assert_migrated(self._migrate(inst, data),
                                      have, want, data)

    def _no_exchange(self):
        """A filesystem that cannot swap two folders in one step."""
        py = self.binp / "python3"
        py.write_text('#!/bin/sh\ncase "$2" in *-verified) exit 1 ;; esac\n'
                      f'exec {sys.executable} "$@"\n')
        py.chmod(0o755)

    def _can_exchange(self):
        a, b = self.t / "a", self.t / "b"
        a.mkdir(), b.mkdir()
        try:
            return ctypes.CDLL(None).renameat2(
                -100, bytes(a), -100, bytes(b), ctypes.c_uint(2)) == 0
        except AttributeError:
            return False

    def _killed_between_the_renames(self):
        have, want, data, inst = self._stage()
        self._no_exchange()
        mv = self.binp / "mv"
        mv.write_text('#!/bin/sh\nfor last in "$@"; do :; done\n'
                      f'[ "$last" = "{data}" ] && kill -KILL $PPID && exit 1\n'
                      'exec /bin/mv "$@"\n')
        mv.chmod(0o755)
        r = self._migrate(inst, data)
        mv.unlink()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(data.exists())
        return have, want, data, inst

    def test_a_run_killed_between_the_two_renames_is_finished(self):
        have, want, data, inst = self._killed_between_the_renames()
        data.mkdir()             # install.sh makes the folder before it asks
        r = self._migrate(inst, data)
        self.assertIn("finishing it", r.stdout)
        self._assert_migrated(r, have, want, data)

    def test_a_database_started_in_the_gap_is_not_taken_for_the_real_one(self):
        # `up -d` or a reboot between the renames: an empty cluster, of the
        # old major or the new one, whichever image has the tag
        for major in ("old", "new"):
            with self.subTest(major):
                have, want, data, inst = self._killed_between_the_renames()
                self._cluster(data, have if major == "old" else want,
                              b"started!")
                (data / "newer").write_text("rows\n")
                r = self._migrate(inst, data)
                aside = list(data.parent.glob("postgres.set-aside-*"))
                self.assertEqual(len(aside), 1, r.stdout + r.stderr)
                self.assertTrue((aside[0] / "newer").exists())
                self.assertIn(str(aside[0]), r.stdout)
                self._assert_migrated(r, have, want, data)

    def _killed_at(self, inst, data, line):
        """Killed outright just before the command on this line."""
        env = self.t / "kill.sh"
        env.write_text('case $0 in *pg-major-migrate.sh) trap '
                       f"'[ $LINENO != {line} ] || kill -KILL $$' DEBUG ;; "
                       'esac\n')
        # (into a file: a process left behind would keep a pipe open)
        return ls.bash(f'bash "{inst}/scripts/pg-major-migrate.sh" "{inst}" '
                       f'>"{self.t}/out" 2>&1',
                       env=ls.run_env(self.binp, self.t / "unused",
                                      STUB_STATE=self.state, STUB_DATA=data,
                                      OIKONOME_MAINT_LOCK_WAIT=1,
                                      BASH_ENV=env))

    def _up_by_hand(self, inst, data):
        """`up -d`, or a reboot with the stack started at boot."""
        return ls.bash(f'cd "{inst}/docker" && docker compose up -d',
                       env=ls.run_env(self.binp, self.t / "unused",
                                      STUB_STATE=self.state, STUB_DATA=data,
                                      STUB_BY_HAND=1))

    def _kill_matrix(self, since):
        """Every line from the one that starts with `since`: killed there,
        started by hand, upgraded again."""
        lines = (ROOT / "scripts/pg-major-migrate.sh").read_text().split("\n")
        first = [n for n, x in enumerate(lines, 1) if x.startswith(since)]
        self.assertEqual(len(first), 1)
        kills = 0
        for exchange in (True, False):
            for line in range(first[0], len(lines) + 1):
                with self.subTest(line=line, exchange=exchange):
                    have, want, data, inst = self._stage()
                    if not exchange:
                        self._no_exchange()
                    r = self._killed_at(inst, data, line)
                    if r.returncode == 0:
                        continue           # no command starts on this line
                    self.assertIn(r.returncode, (-9, 137))
                    kills += 1
                    self._up_by_hand(inst, data)
                    self._assert_migrated(self._migrate(inst, data),
                                          have, want, data)
                    self.assertEqual(self._image(), want)
        return kills

    def test_killed_anywhere_near_the_swap_then_started_then_upgraded(self):
        self.assertGreater(self._kill_matrix("OLD_ID=$(cluster_id"), 12)

    def test_killed_as_the_reader_starts_it_leaves_the_lock_free(self):
        # what it left would hold every later upgrade and backup up
        lines = (ROOT / "scripts/pg-major-migrate.sh").read_text().split("\n")
        first = next(n for n, x in enumerate(lines, 1)
                     if x.startswith("mkfifo "))
        last = next(n for n, x in enumerate(lines, 1)
                    if n > first and x.startswith("wait "))
        for line in range(first, last + 1):
            with self.subTest(line=line, text=lines[line - 1]):
                _have, _want, data, inst = self._stage()
                if self._killed_at(inst, data, line).returncode == 0:
                    continue
                r = ls.bash(f'flock -w 5 "{inst}/.maintenance.lock" true',
                            env=ls.run_env(self.binp, self.t / "unused"))
                self.assertEqual(r.returncode, 0, "the lock is still held")

    def test_nothing_is_deleted_when_nobody_can_say_which_is_which(self):
        for lost in ("ids", "copy", "here"):
            for major in ("old", "new"):
                with self.subTest(lost=lost, major=major):
                    have, want, data, inst = self._killed_between_the_renames()
                    self._cluster(data, have if major == "old" else want,
                                  b"started!")
                    copy = data.parent / f"postgres.pg{want}-verified"
                    if lost == "ids":
                        copy.with_name(copy.name + ".ids").unlink()
                    else:
                        (copy if lost == "copy" else data).joinpath(
                            "global", "pg_control").unlink()
                    before = sorted(p.name for p in data.parent.iterdir())
                    r = self._migrate(inst, data)
                    self.assertNotEqual(r.returncode, 0, r.stdout)
                    self.assertIn("Nothing was changed", r.stderr)
                    self.assertNotIn("SAFE", r.stderr)
                    self.assertEqual(before, sorted(
                        p.name for p in data.parent.iterdir()))

    def test_a_server_started_on_the_old_image_after_the_swap_is_removed(self):
        # compose goes on using the container there is, on the old major
        have, want, data, inst = self._stage()
        if not self._can_exchange():
            self.skipTest("this system cannot swap two folders in one step")
        mv = self.binp / "mv"
        mv.write_text('#!/bin/sh\ncase "$1" in *-verified) '
                      'kill -KILL $PPID; exit 1 ;; esac\nexec /bin/mv "$@"\n')
        mv.chmod(0o755)
        self._migrate(inst, data)
        mv.unlink()
        (self.state / "container").write_text(f"{data}\n")
        self._assert_migrated(self._migrate(inst, data), have, want, data)
        self.assertFalse((self.state / "container").exists())

    def test_an_app_started_before_the_load_is_never_loaded_into(self):
        have, _want, data, inst = self._stage()
        r = self._migrate(inst, data, STUB_RACED=1)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("the app was started during the upgrade", r.stderr)
        self.assertFalse((self.state / "load-tried").exists())
        self.assertFalse((data / "loaded").exists())
        # and in the moment of the load: only the container's id is used
        have, want, data, inst = self._stage()
        r = self._migrate(inst, data, STUB_LOAD="raced")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertFalse((data / "loaded").exists())
        for x in (self.state / "log").read_text().splitlines():
            self.assertNotIn("compose exec", x)

    def test_starting_as_before_is_only_advised_when_that_works(self):
        for image, works in (("oikonome-postgres:acme", True),
                             ("localhost/oikonome-postgres:acme", True),
                             ("registry.example.test/mine:1", False)):
            with self.subTest(image):
                _have, _want, data, inst = self._stage()
                r = self._migrate(
                    inst, data, STUB_LOAD="fail",
                    STUB_CONFIG=f"  postgres:\n    image: {image}")
                self.assertEqual("up -d" in r.stderr, works, r.stderr)

    def test_a_copy_that_is_gone_is_not_called_safe(self):
        _have, want, data, inst = self._killed_between_the_renames()
        (data.parent / f"postgres.pg{want}-verified" / "PG_VERSION").unlink()
        r = self._migrate(inst, data)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("SAFE", r.stderr)
        self.assertFalse(data.exists())

    def test_a_run_killed_before_the_swap_keeps_the_old_database(self):
        have, want, data, inst = self._stage()
        mv = self.binp / "mv"
        mv.write_text('#!/bin/sh\n/bin/mv "$@"\nkill -KILL $PPID\n')
        mv.chmod(0o755)
        r = self._migrate(inst, data)
        mv.unlink()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)
        self._assert_migrated(self._migrate(inst, data), have, want, data)

    def test_there_is_no_moment_without_a_database_in_the_data_folder(self):
        # killed at the first rename after the swap: the folder is there and
        # full, and the next run only gives the old one its own name
        have, want, data, inst = self._stage()
        if not self._can_exchange():
            self.skipTest("this system cannot swap two folders in one step")
        mv = self.binp / "mv"
        mv.write_text('#!/bin/sh\ncase "$1" in *-verified) '
                      'kill -KILL $PPID; exit 1 ;; esac\nexec /bin/mv "$@"\n')
        mv.chmod(0o755)
        r = self._migrate(inst, data)
        mv.unlink()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((data / "PG_VERSION").read_text().strip(), want)
        r = self._migrate(inst, data)
        self.assertIn("finished", r.stdout)
        self._assert_migrated(r, have, want, data)

    def test_a_system_without_the_one_step_swap_still_migrates(self):
        have, want, data, inst = self._stage()
        self._no_exchange()
        self._assert_migrated(self._migrate(inst, data), have, want, data)

    def test_nothing_it_starts_inherits_the_lock(self):
        # a container outlives a killed upgrade, and with the lock in its
        # monitor every later upgrade and backup would be refused
        have, want, data, inst = self._stage()
        self._assert_migrated(self._migrate(inst, data), have, want, data)
        self.assertFalse((self.state / "lock-inherited").exists())
        # nor when the caller holds it, as oikonome.sh does
        have, want, data, inst = self._stage()
        r = ls.bash(f'exec 9>"{inst}/.maintenance.lock"; flock 9; '
                    f'OIKONOME_MAINT_LOCK_HELD="{inst}" '
                    f'bash "{inst}/scripts/pg-major-migrate.sh" "{inst}"',
                    env=ls.run_env(self.binp, self.t / "unused",
                                   STUB_STATE=self.state, STUB_DATA=data))
        self._assert_migrated(r, have, want, data)
        self.assertFalse((self.state / "lock-inherited").exists())

    def test_a_database_container_left_over_is_removed_first(self):
        have, want, data, inst = self._stage()
        (self.state / "container").write_text("elsewhere\n")
        self._assert_migrated(
            self._migrate(inst, data, OIKONOME_PG_ENGINE_WAIT=5),
            have, want, data)

    def test_one_that_cannot_be_removed_is_named(self):
        have, want, data, inst = self._stage()
        (self.state / "container").write_text("elsewhere\n")
        r = self._migrate(inst, data, STUB_DOWN_FAILS=1)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("acme_postgres_1 is still there (device busy)", r.stderr)
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)

    def test_an_engine_that_never_answers_ends_the_upgrade(self):
        have, want, data, inst = self._stage()
        body = ENGINE.replace("    down)", "    up) exec tail -f /dev/null ;;\n"
                              "    down)")
        (self.binp / "docker").write_text(body)
        r = self._migrate(inst, data, OIKONOME_PG_ENGINE_WAIT=1)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("did not finish in 1 seconds", r.stderr)
        self.assertIn("YOUR DATABASE IS SAFE", r.stderr)
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)

    def test_a_failed_load_says_the_dump_is_kept_and_success_deletes_it(self):
        have, want, data, inst = self._stage()
        r = self._migrate(inst, data, STUB_LOAD="fail")
        self.assertIn("plain text", r.stderr)
        self.assertIn(self._dumps(data)[0], r.stderr)
        # one of the older name, and a file of somebody else's
        old = data.parent / "pg16-to-17-20250102-030405.sql"
        old.write_text("ALTER ROLE\n")
        mine = data.parent / "pg16-to-17-mine.sql"
        mine.write_text("select 1\n")
        r = self._migrate(inst, data)
        self.assertEqual(self._dumps(data), [mine.name])
        mine.unlink()
        self._assert_migrated(r, have, want, data)

    def test_an_interrupted_run_leaves_no_dump(self):
        for where in ("STUB_DUMP", "STUB_LOAD"):
            for sig in ("TERM", "HUP"):
                with self.subTest(where=where, sig=sig):
                    have, want, data, inst = self._stage()
                    r = self._migrate(inst, data, **{where: sig})
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn("interrupted", r.stderr)
                    self.assertEqual(self._dumps(data), [])
                    self._assert_migrated(self._migrate(inst, data),
                                          have, want, data)

    def test_a_dump_left_after_the_swap_is_deleted_only_beside_its_folder(self):
        _have, want, data, inst = self._stage()
        (data / "PG_VERSION").write_text(f"{want}\n")
        dump = data.parent / "postgres.pg18-to-19-20260102-030405.sql"
        dump.write_text("ALTER ROLE\n")
        r = self._migrate(inst, data)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(dump.exists(), "it may be the only copy")
        self.assertIn(dump.name, r.stdout)
        (data.parent / "postgres.pg18-20260102-030405").mkdir()
        self.assertEqual(self._migrate(inst, data).returncode, 0)
        self.assertFalse(dump.exists())

    def test_the_reader_runs_as_the_user_the_stack_runs_as(self):
        services = ("services:\n  app:\n    userns_mode: host\n"
                    "  postgres:\n    image: x\n{}  redis:\n    image: y\n")
        for mode, flag in (("    userns_mode: keep-id:uid=999,gid=999\n",
                            "--userns=keep-id:uid=999,gid=999"), ("", None)):
            with self.subTest(flag=flag):
                have, want, data, inst = self._stage()
                (self.binp / "docker").write_text("#!/bin/sh\nexit 1\n")
                r = self._migrate(inst, data,
                                  STUB_CONFIG=services.format(mode))
                self._assert_migrated(r, have, want, data)
                readers = [x for x in (self.state / "log").read_text()
                           .splitlines() if x.startswith("ARGS: run ")]
                self.assertEqual(len(readers), 4, readers)
                for x in readers:
                    self.assertEqual(re.findall(r"--userns=\S+", x),
                                     [flag] if flag else [])

    def _readers(self):
        return [x for x in (self.state / "log").read_text().splitlines()
                if x.startswith("ARGS: run ") and "oikonome.pgmig=" in x]

    def test_no_server_but_the_stacks_own_opens_the_data_folder(self):
        # nothing stops two containers from opening one folder, and an older
        # release does not know to look for a reader left on it
        have, want, data, inst = self._stage()
        self._assert_migrated(self._migrate(inst, data), have, want, data)
        for x in (self.state / "log").read_text().splitlines():
            if x.startswith("ARGS: run "):
                for mount in re.findall(rf"-v ({re.escape(str(data))}:\S+)", x):
                    self.assertTrue(mount.endswith(":ro"), x)
        self.assertEqual(len(self._readers()), 1)
        self.assertNotIn(" -d ", self._readers()[0])

    def test_the_reader_ends_with_a_killed_upgrade(self):
        have, want, data, inst = self._stage()
        r = self._migrate(inst, data, STUB_DUMP="KILL")
        self.assertNotEqual(r.returncode, 0)
        for _ in range(100):
            if (self.state / "reader-ended").exists():
                break
            time.sleep(0.05)
        self.assertTrue((self.state / "reader-ended").exists(),
                        "its input is still open, so it runs on")
        self._assert_migrated(self._migrate(inst, data), have, want, data)
        self.assertEqual(list(data.parent.glob("*-reading")), [])

    def _others(self, **mounts):
        (self.state / "others").mkdir(exist_ok=True)
        for name, mount in mounts.items():
            (self.state / "others" / name.replace("_", "-")).write_text(
                f"{mount}\n")

    def test_a_reader_left_running_is_removed_whatever_else_there_is_to_do(self):
        # the caller starts the app's server on the folder next
        for case in ("same major", "external", "to migrate"):
            with self.subTest(case):
                have, want, data, inst = self._stage()
                knobs = {}
                if case == "same major":
                    (data / "PG_VERSION").write_text(f"{want}\n")
                elif case == "external":
                    self._external(inst)
                    knobs["STUB_CONFIG"] = "  OIKONOME_MAINT_DSN: x"
                self._others(oikonome_pgmig_123=data, oikonome_pgmig_9="/else")
                r = self._migrate(inst, data, **knobs)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(
                    [p.name for p in (self.state / "others").iterdir()],
                    ["oikonome-pgmig-9"])
                self.assertNotIn("WARNING", r.stdout)

    def test_two_servers_found_on_the_folder_are_reported(self):
        _have, want, data, inst = self._stage()
        (data / "PG_VERSION").write_text(f"{want}\n")
        self._others(oikonome_pgmig_123=data, acme_postgres_1=data)
        r = self._migrate(inst, data)
        self.assertIn("WARNING", r.stdout)

    def test_a_database_open_elsewhere_is_never_called_safe(self):
        have, _want, data, inst = self._stage()
        self._others(somebody=data)
        r = self._migrate(inst, data)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("still open in: somebody", r.stderr)
        self.assertNotIn("SAFE", r.stderr)
        self.assertEqual(self._readers(), [])
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)

    def test_a_copy_the_old_server_cannot_open_is_not_called_safe(self):
        have, _want, data, inst = self._stage()
        r = self._migrate(inst, data, STUB_READER_RC=12)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("may be damaged", r.stderr)
        self.assertNotIn("SAFE", r.stderr)
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)

    def test_a_dump_without_its_end_is_not_loaded(self):
        have, _want, data, inst = self._stage()
        r = self._migrate(inst, data, STUB_DUMP_CUT=1)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cut short", r.stderr)
        self.assertNotIn("compose up", (self.state / "log").read_text())
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)

    def _image(self):
        return (self.state / "image").read_text().strip()

    def _stops_before_the_app_does(self, r, data, have, says):
        self.assertNotIn("compose build", (self.state / "log").read_text(),
                         "the new image is what the next start would use")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn(says, r.stderr)
        self.assertIn("the app still runs", r.stderr)
        log = self.state / "log"
        self.assertNotIn("compose down", log.read_text())
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)

    def test_a_folder_that_can_never_be_swapped_is_found_first(self):
        have, _want, data, inst = self._stage()
        if ls.bash("unshare -Urm true", env=ls.run_env(
                self.binp, self.t / "unused")).returncode:
            self.skipTest("no mount can be made here")
        r = ls.bash(f'unshare -Urm sh -c \'mount --bind "{data}" "{data}" && '
                    f'exec bash "{inst}/scripts/pg-major-migrate.sh" "{inst}"\'',
                    env=ls.run_env(self.binp, self.t / "unused",
                                   STUB_STATE=self.state, STUB_DATA=data))
        self._stops_before_the_app_does(r, data, have, "is mounted")

    def test_a_reboot_during_the_load_starts_nothing_on_the_copy(self):
        # an engine that starts its containers at boot stops at the first
        # one whose folder is gone, and may take the running ones with it
        for how in ("KILL", "TERM", "fail"):
            with self.subTest(how):
                have, want, data, inst = self._stage()
                r = self._migrate(inst, data, STUB_LOAD=how)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual((self.state / "restart").read_text().split(),
                                 ["no"])
                self.assertEqual((self.state / "container").exists(),
                                 how == "KILL")

    def test_a_disk_too_small_is_found_first(self):
        have, _want, data, inst = self._stage()
        r = self._migrate(inst, data, STUB_SIZE=10**13)
        self._stops_before_the_app_does(r, data, have, "not enough free space")

    def test_a_full_disk_is_not_taken_for_an_unknown_one(self):
        have, _want, data, inst = self._stage()
        df = self.binp / "df"
        df.write_text("#!/bin/sh\necho Filesystem\n"
                      "echo 'none 100 100 0 100% /'\n")
        df.chmod(0o755)
        r = self._migrate(inst, data)
        self._stops_before_the_app_does(r, data, have, "not enough free space")

    def test_what_stops_an_upgrade_leaves_the_image_the_database_needs(self):
        # `up -d`, or a reboot, starts whatever image has the stack's tag
        for knobs in ({"STUB_READER_RC": 12}, {"STUB_DUMP": "TERM"},
                      {"STUB_DUMP": "KILL"}, {"STUB_LOAD": "KILL"},
                      {"STUB_LOAD": "fail"}, {"STUB_NEW_FACTS": "x"},
                      {"STUB_TOUCHED": 1}, {"STUB_DOWN_FAILS": 1}):
            for cached in ("have", "want"):      # an earlier run's leftover
                with self.subTest(knobs=knobs, cached=cached):
                    have, want, data, inst = self._stage()
                    (self.state / "image").write_text(
                        have if cached == "have" else want)
                    if "STUB_DOWN_FAILS" in knobs:
                        (self.state / "container").write_text("x\n")
                    r = self._migrate(inst, data, **knobs)
                    self.assertNotEqual(r.returncode, 0)
                    self.assertEqual(self._image(), have)
                    if "KILL" not in knobs.values():
                        self.assertIn("up -d", r.stderr)

    def test_there_is_no_moment_when_the_old_folder_has_the_new_image(self):
        # killed at each step from the build to the swap
        lines = (ROOT / "scripts/pg-major-migrate.sh").read_text().split("\n")
        for start in ("BEFORE=", "STAMP=$(", "LOADING=1", "DB=$(stack_db",
                      "OLD_ID=$(cluster_id", "$SUDO mv \"$NEW_DIR\""):
            line = max(n for n, x in enumerate(lines, 1)
                       if x.startswith(start))
            with self.subTest(start):
                have, _want, data, inst = self._stage()
                (self.state / "image").write_text(have)
                self.assertNotEqual(
                    self._killed_at(inst, data, line).returncode, 0)
                self.assertEqual((data / "PG_VERSION").read_text().strip(),
                                 have)
                self.assertEqual(self._image(), have)

    def test_a_finished_upgrade_leaves_the_new_image(self):
        have, want, data, inst = self._stage()
        self._assert_migrated(self._migrate(inst, data), have, want, data)
        self.assertEqual(self._image(), want)

    def test_finishing_a_killed_swap_builds_the_new_image(self):
        have, want, data, inst = self._killed_between_the_renames()
        (self.state / "image").write_text(have)
        self._assert_migrated(self._migrate(inst, data), have, want, data)
        self.assertEqual(self._image(), want)

    def test_it_needs_no_python(self):
        have, want, data, inst = self._stage()
        py = self.binp / "python3"
        py.write_text("#!/bin/sh\nexit 127\n")
        py.chmod(0o755)
        self._assert_migrated(self._migrate(inst, data), have, want, data)

    def test_a_relative_folder_locks_the_install_not_its_docker_folder(self):
        have, want, data, inst = self._stage()
        r = ls.bash(f'cd "{inst}" && bash scripts/pg-major-migrate.sh .',
                    env=ls.run_env(self.binp, self.t / "unused",
                                   STUB_STATE=self.state, STUB_DATA=data))
        self._assert_migrated(r, have, want, data)
        self.assertEqual([p.name for p in (inst / "docker").glob(".maint*")],
                         [])
        self.assertTrue((inst / ".maintenance.lock").exists())

    def test_a_load_that_lost_anything_is_not_swapped_in(self):
        rows = "rows\\toikonome: public.accounts\\t{}\\n"
        rls = "row security\\toikonome: public.accounts\\ton={}\\n"
        for facts, says in (
                (rows.format(3) + rls.format("false"),
                 "row security oikonome: public.accounts: "
                 "on=true -> on=false"),
                (rows.format(3), "on=true -> missing"),
                (rows.format(2) + rls.format("true"), "3 -> 2")):
            with self.subTest(says):
                have, _want, data, inst = self._stage()
                r = self._migrate(inst, data, STUB_NEW_FACTS=facts)
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertIn(says, r.stderr)
                self.assertIn("YOUR DATABASE IS SAFE", r.stderr)
                self.assertEqual((data / "PG_VERSION").read_text().strip(),
                                 have)

    def test_a_database_written_to_meanwhile_is_not_swapped_out(self):
        have, _want, data, inst = self._stage()
        r = self._migrate(inst, data, STUB_TOUCHED=1)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("started while it was being migrated", r.stderr)
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)

    def test_a_database_mounted_from_elsewhere_is_never_loaded_over(self):
        # the operator's compose file mounts the real database, on the new
        # major already, and the default folder holds a forgotten old one
        for major in ("new", "old"):
            with self.subTest(major):
                have, want, data, inst = self._stage()
                real = self.t / "real"
                real.mkdir()
                self._cluster(real, want if major == "new" else have,
                              b"the real")
                (real / "loaded").write_text("rows\n")
                r = self._migrate(inst, data, STUB_ELSEWHERE=real)
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertFalse((self.state / "load-tried").exists())
                self.assertEqual((data / "PG_VERSION").read_text().strip(),
                                 have)
                self.assertIn("compose.override.yaml", r.stderr)
                self.assertNotIn("SAFE", r.stderr)
                self.assertNotIn("migrated", r.stdout)

    def test_a_fixed_mount_is_seen_before_anything_is_stopped(self):
        have, want, data, inst = self._stage()
        r = self._migrate(inst, data, STUB_MOUNT="/srv/ledger")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("the app still runs", r.stderr)
        self.assertNotIn("compose down", (self.state / "log").read_text())
        r = self._migrate(inst, data, STUB_MOUNT="$OIKONOME_DATA_DIR")
        self._assert_migrated(r, have, want, data)

    def test_a_new_server_with_tables_in_it_is_not_loaded(self):
        have, _want, data, inst = self._stage()
        r = self._migrate(inst, data, STUB_ROWS=1)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("already has data", r.stderr)
        self.assertFalse((self.state / "load-tried").exists())
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)

    def test_a_folder_the_reader_cannot_open_stops_nothing(self):
        have, _want, data, inst = self._stage()
        r = self._migrate(inst, data, STUB_READ_RC=1)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("the app still runs", r.stderr)
        self.assertNotIn("compose down", (self.state / "log").read_text())
        self.assertNotIn("compose stop", (self.state / "log").read_text())

    def _external(self, inst):
        env = inst / "docker" / ".env"
        env.write_text(env.read_text() + "COMPOSE_FILE="
                       "compose.yaml:compose.external-db.yaml\n")

    def test_an_overlay_compose_leaves_out_does_not_hide_the_database(self):
        have, want, data, inst = self._stage()
        self._external(inst)
        r = self._migrate(inst, data, STUB_CONFIG="  OIKONOME_ADMIN_DSN: "
                          "postgresql://postgres@postgres:5432/oikonome")
        self._assert_migrated(r, have, want, data)

    def test_a_database_in_use_elsewhere_is_left_alone(self):
        have, _want, data, inst = self._stage()
        self._external(inst)
        r = self._migrate(inst, data, STUB_CONFIG="  OIKONOME_MAINT_DSN: x")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)

    def test_a_database_nobody_can_place_is_not_passed_over(self):
        have, _want, data, inst = self._stage()
        self._external(inst)
        r = self._migrate(inst, data)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("could not be told", r.stderr)
        self.assertEqual((data / "PG_VERSION").read_text().strip(), have)


if __name__ == "__main__":
    unittest.main()
