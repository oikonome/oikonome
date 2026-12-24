"""A database or job-queue password may hold any character.

compose.yaml hands the app and worker connection URLs that carry no
password, and the passwords in variables of their own; the process puts
each one into its URL percent-encoded (oikonome.envurls). A password
pasted into a URL as typed is read as part of the address when it holds
'/', '@', '%', '#' or '?', and the app then fails at start with a host or
port error that never names the password.

A URL that already carries a password — an older compose file, an
external DSN set by hand, a test database — is used exactly as given.
"""

import os
import re
import unittest
from pathlib import Path
from unittest import mock

import psycopg
import yaml
from psycopg.conninfo import conninfo_to_dict

APP = Path(__file__).resolve().parents[2]
COMPOSE = APP / "docker" / "compose.yaml"

# every character that means something inside a URL
NASTY = "p/a@s%s#w?o:r[d] 5"

_ENV = {
    "POSTGRES_PASSWORD": "su/" + NASTY,
    "OIKONOME_APP_PASSWORD": "app/" + NASTY,
    "OIKONOME_ADMIN_PASSWORD": "adm/" + NASTY,
    "REDIS_PASSWORD": "q/" + NASTY,
    "OIKONOME_MASTER_KEY": "k",
}

_VAR = re.compile(r"\$\{(\w+)(?::?([-?])((?:[^{}]|\$\{[^}]*\})*))?\}")


def _interpolate(value: str, env: dict) -> str:
    """compose's ${VAR}, ${VAR:-default}, ${VAR:?message}."""
    def sub(m):
        name, op, arg = m.group(1), m.group(2), m.group(3)
        v = env.get(name)
        if v:
            return v
        if op == "-":
            return _interpolate(arg, env)
        if op == "?":
            raise KeyError(f"{name} required: {arg}")
        return ""
    return _VAR.sub(sub, value)


def _service_env(service: str, env: dict = _ENV) -> dict:
    doc = yaml.safe_load(COMPOSE.read_text())
    raw = doc["services"][service]["environment"]
    return {k: _interpolate(str(v), env) for k, v in raw.items()}


class HelperTests(unittest.TestCase):

    def test_a_password_round_trips_through_a_database_url(self):
        from oikonome.envurls import with_password
        url = with_password("postgresql://oikonome_app@db:5432/ledger"
                            "?sslmode=require", NASTY)
        parts = conninfo_to_dict(url)
        self.assertEqual(parts["password"], NASTY)
        self.assertEqual(parts["user"], "oikonome_app")
        self.assertEqual(parts["host"], "db")
        self.assertEqual(parts["port"], "5432")
        self.assertEqual(parts["dbname"], "ledger")
        self.assertEqual(parts["sslmode"], "require")

    def test_a_password_round_trips_through_a_redis_url(self):
        import redis
        from oikonome.envurls import with_password
        url = with_password("redis://redis:6379/0", NASTY)
        kw = redis.connection.parse_url(url)
        self.assertEqual(kw["password"], NASTY)
        self.assertEqual(kw["host"], "redis")
        self.assertEqual(kw["port"], 6379)
        self.assertEqual(kw["db"], 0)

    def test_a_url_that_already_carries_a_password_is_left_as_is(self):
        from oikonome.envurls import with_password
        for url in ("postgresql://oikonome_app:abc123@postgres:5432/oikonome",
                    "redis://:abc123@redis:6379/0",
                    # an empty password is a password: the old compose
                    # file's spelling of "no AUTH"
                    "redis://:@redis:6379/0"):
            with self.subTest(url=url):
                self.assertEqual(with_password(url, NASTY), url)

    def test_no_password_leaves_the_url_alone(self):
        from oikonome.envurls import with_password
        for pw in (None, ""):
            self.assertEqual(with_password("redis://redis:6379/0", pw),
                             "redis://redis:6379/0")

    def test_each_role_gets_its_own_password_and_no_other(self):
        from oikonome.envurls import postgres_dsn
        env = {"OIKONOME_APP_PASSWORD": "a/1", "OIKONOME_ADMIN_PASSWORD": "b@2",
               "X_DSN": "postgresql://oikonome_app@h/db"}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(conninfo_to_dict(postgres_dsn("X_DSN", ""))
                             ["password"], "a/1")
            os.environ["X_DSN"] = "postgresql://oikonome_admin@h/db"
            self.assertEqual(conninfo_to_dict(postgres_dsn("X_DSN", ""))
                             ["password"], "b@2")
            # the superuser (migrate) signs in with PGPASSWORD; the
            # runtime-admin password must never be put into its URL
            os.environ["X_DSN"] = "postgresql://postgres@h/db"
            self.assertEqual(postgres_dsn("X_DSN", ""),
                             "postgresql://postgres@h/db")
            # the default applies when the variable is unset
            del os.environ["X_DSN"]
            self.assertEqual(postgres_dsn("X_DSN", "postgresql://u:p@h/d"),
                             "postgresql://u:p@h/d")

    def test_a_keyword_dsn_gets_the_password_too(self):
        from oikonome.envurls import add_role_password
        with mock.patch.dict(os.environ, {"OIKONOME_APP_PASSWORD": NASTY}):
            dsn = add_role_password("host=db dbname=x user=oikonome_app")
        parts = conninfo_to_dict(dsn)
        self.assertEqual(parts["password"], NASTY)
        self.assertEqual(parts["host"], "db")

    def test_the_job_queue_settings_decode_the_password(self):
        # arq reads the URL's password without percent-decoding it
        from oikonome.jobs import worker
        env = {"REDIS_URL": "redis://redis:6379/0", "REDIS_PASSWORD": NASTY}
        with mock.patch.dict(os.environ, env):
            s = worker._redis_settings()
        self.assertEqual(s.password, NASTY)
        self.assertEqual(s.host, "redis")
        self.assertEqual(s.port, 6379)


class ComposeTests(unittest.TestCase):

    def test_runtime_urls_carry_no_password_and_resolve_to_it(self):
        from oikonome import envurls
        for service in ("app", "worker"):
            senv = _service_env(service)
            for key, pw in (("OIKONOME_DSN", _ENV["OIKONOME_APP_PASSWORD"]),
                            ("OIKONOME_ADMIN_DSN",
                             _ENV["OIKONOME_ADMIN_PASSWORD"])):
                with self.subTest(service=service, key=key):
                    self.assertNotIn("password", conninfo_to_dict(senv[key]))
                    with mock.patch.dict(os.environ, senv, clear=True):
                        parts = conninfo_to_dict(
                            envurls.postgres_dsn(key, ""))
                    self.assertEqual(parts["password"], pw)
                    self.assertEqual(parts["host"], "postgres")
                    self.assertEqual(parts["port"], "5432")
                    self.assertEqual(parts["dbname"], "oikonome")
            with self.subTest(service=service, key="REDIS_URL"):
                import redis
                self.assertNotIn(_ENV["REDIS_PASSWORD"], senv["REDIS_URL"])
                with mock.patch.dict(os.environ, senv, clear=True):
                    kw = redis.connection.parse_url(envurls.redis_url())
                self.assertEqual(kw["password"], _ENV["REDIS_PASSWORD"])
                self.assertEqual(kw["host"], "redis")

    def test_migrate_signs_in_as_the_superuser_through_pgpassword(self):
        from oikonome import envurls
        senv = _service_env("migrate")
        self.assertEqual(senv.get("PGPASSWORD"), _ENV["POSTGRES_PASSWORD"])
        parts = conninfo_to_dict(senv["OIKONOME_ADMIN_DSN"])
        self.assertNotIn("password", parts)
        self.assertEqual(parts["user"], "postgres")
        with mock.patch.dict(os.environ, senv, clear=True):
            self.assertEqual(envurls.postgres_dsn("OIKONOME_ADMIN_DSN", ""),
                             senv["OIKONOME_ADMIN_DSN"])

    def test_an_empty_queue_password_means_no_auth(self):
        from oikonome import envurls
        senv = _service_env("app", dict(_ENV, REDIS_PASSWORD=""))
        with mock.patch.dict(os.environ, senv, clear=True):
            self.assertEqual(envurls.redis_url(), "redis://redis:6379/0")


class LiveServerTests(unittest.TestCase):

    def test_a_server_accepts_a_role_password_with_url_characters(self):
        from oikonome.envurls import with_password
        admin = os.environ.get("OIKONOME_TEST_ADMIN_DSN",
                               "postgresql://postgres:devpass@127.0.0.1:5433")
        role = "oik_url_pw_probe"
        try:
            ctl = psycopg.connect(admin + "/postgres", autocommit=True,
                                  connect_timeout=5)
        except psycopg.OperationalError as e:
            self.skipTest(f"scratch server unreachable: {e}")
        t = conninfo_to_dict(admin + "/postgres")
        bare = f"postgresql://{role}@{t['host']}:{t.get('port', 5432)}/postgres"
        with ctl:
            ctl.execute(f"DROP ROLE IF EXISTS {role}")
            ctl.execute(f"CREATE ROLE {role} LOGIN PASSWORD "
                        + "'" + NASTY.replace("'", "''") + "'")
            try:
                with mock.patch.dict(os.environ, {"PGPASSWORD": "wrong"}):
                    with psycopg.connect(with_password(bare, NASTY),
                                         connect_timeout=5) as c:
                        self.assertEqual(c.execute(
                            "SELECT current_user").fetchone()[0], role)
                    with self.assertRaises(psycopg.OperationalError):
                        psycopg.connect(with_password(bare, NASTY + "x"),
                                        connect_timeout=5)
            finally:
                ctl.execute(f"DROP ROLE IF EXISTS {role}")


class MigrateRoleTests(unittest.TestCase):

    def test_migrate_creates_and_rotates_roles_with_any_password(self):
        """migrate sets each role's password inside a DO block: a password
        holding the block's own quote ('$$'), a lone '$', a quote or a
        backslash is still only a password, never SQL. The roles are the
        test's own (the real ones are cluster-global, every other suite
        signs in as them); the statements are migrate's with only the
        role names changed."""
        from oikonome.db import migrate

        from . import util
        try:
            util._ensure_db()
        except psycopg.OperationalError as e:
            self.skipTest(f"scratch server unreachable: {e}")
        admin_dsn = util._admin_dsn(util.TEST_DB)
        tag = os.urandom(4).hex()
        app_role, adm_role = f"oik_pw_app_{tag}", f"oik_pw_adm_{tag}"
        evil = NASTY + "$$; DROP ROLE x; $$ $ ' \\ $role$"
        host = conninfo_to_dict(admin_dsn)

        def login(role, pw):
            try:
                with psycopg.connect(host=host["host"], port=host["port"],
                                     dbname=util.TEST_DB, user=role,
                                     password=pw, connect_timeout=5) as c:
                    return c.execute("SELECT current_user").fetchone()[0]
            except psycopg.OperationalError:
                return None

        patches = [
            mock.patch.object(migrate, "APP_ROLE_SQL",
                              migrate.APP_ROLE_SQL.replace("oikonome_app",
                                                           app_role)),
            mock.patch.object(migrate, "ADMIN_ROLE_SQL",
                              migrate.ADMIN_ROLE_SQL.replace(
                                  "oikonome_admin", adm_role)),
        ]
        saved = {k: os.environ.get(k) for k in
                 ("OIKONOME_APP_PASSWORD", "OIKONOME_ADMIN_PASSWORD")}
        try:
            for p in patches:
                p.start()
            for n, (apw, dpw) in enumerate(((evil, "d" + evil),
                                            ("2" + evil, "e" + evil))):
                os.environ["OIKONOME_APP_PASSWORD"] = apw
                os.environ["OIKONOME_ADMIN_PASSWORD"] = dpw
                migrate.run(admin_dsn)    # first creates, then rotates
                with self.subTest(run=n):
                    self.assertEqual(login(app_role, apw), app_role)
                    self.assertEqual(login(adm_role, dpw), adm_role)
        finally:
            for p in patches:
                p.stop()
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            with psycopg.connect(admin_dsn, autocommit=True) as c:
                for r in (app_role, adm_role):
                    if c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s",
                                 (r,)).fetchone():
                        c.execute(f"DROP OWNED BY {r}")
                    c.execute(f"DROP ROLE IF EXISTS {r}")


if __name__ == "__main__":
    unittest.main()
