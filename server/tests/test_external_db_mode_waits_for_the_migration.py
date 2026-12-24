"""With an external database the app and worker still wait for `migrate`.

The external-database overlay switches the bundled postgres off, and
compose's `!reset` removes the key it is put on whatever value follows it.
An overlay that "resets" the app's depends_on to a shorter list therefore
leaves it with none: the new code starts beside the migration instead of
after it, and an `up` whose migration fails still reports success, which is
what an upgrade and a restore judge themselves by.
"""

import unittest
from pathlib import Path

import yaml

DOCKER = Path(__file__).resolve().parents[2] / "docker"
_REMOVED = object()


class _Loader(yaml.SafeLoader):
    """SafeLoader reading `!reset` as compose does: the key goes."""


_Loader.add_constructor("!reset", lambda loader, node: _REMOVED)


def _load(name: str) -> dict:
    return yaml.load((DOCKER / name).read_text(), Loader=_Loader)


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if v is _REMOVED:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class ExternalDatabaseStartOrderTests(unittest.TestCase):

    def setUp(self):
        self.base = _load("compose.yaml")["services"]
        self.merged = _merge(
            self.base, _load("compose.external-db.yaml")["services"])

    def test_app_and_worker_wait_for_a_migration_that_succeeded(self):
        for services in (self.base, self.merged):
            for name in ("app", "worker"):
                with self.subTest(service=name,
                                  external=services is self.merged):
                    self.assertEqual(
                        services[name].get("depends_on", {}).get("migrate"),
                        {"condition": "service_completed_successfully"})
                    self.assertIn("redis", services[name]["depends_on"])

    def test_nothing_waits_for_the_postgres_that_is_switched_off(self):
        self.assertTrue(self.merged["postgres"].get("profiles"))
        for name, svc in self.merged.items():
            self.assertNotIn("postgres", svc.get("depends_on", {}), name)

    def test_the_bundled_postgres_is_healthy_before_the_migration(self):
        self.assertEqual(self.base["migrate"]["depends_on"]["postgres"],
                         {"condition": "service_healthy"})


if __name__ == "__main__":
    unittest.main()
