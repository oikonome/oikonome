"""A restored setting out of shape costs that entry, never the restore.

Each settings cleaner holds a restored value to the shape its door writes.
A cleaner that touches an answer (hashing it, say) before checking its shape
would raise on an answer that is a list or an object (only a hand-edited
archive holds one) and fail the whole restore, which is one transaction. Every cleaner is run here over JSON-shaped
garbage: it drops what it cannot read, with a note, and never raises.
"""

import random
import unittest

from oikonome.engine import budget, paychecks
from oikonome.sync import restore

from .test_a_restore_replaces_household_named_maps_whole import _settings_zip
from .util import make_db, write_config


def _garbage(rng: random.Random, depth: int = 0):
    kinds = ["int", "float", "str", "bool", "none"]
    if depth < 3:
        kinds += ["list", "dict", "list", "dict"]
    k = rng.choice(kinds)
    if k == "int":
        return rng.choice([0, -1, 1, 7, 21, 10 ** 20, -(10 ** 30)])
    if k == "float":
        return rng.choice([0.5, -2.25, 1e308, float("inf"), float("nan")])
    if k == "str":
        return rng.choice(["", "x", "primary", "no", "f:abc", "2026-01-01",
                           "t" + "a" * 40, "MONTHLY", "é"])
    if k == "bool":
        return rng.choice([True, False])
    if k == "none":
        return None
    if k == "list":
        return [_garbage(rng, depth + 1) for _ in range(rng.randint(0, 25))]
    return {rng.choice(["answer", "acct", "who", "t" + "b" * 40, "x", "1",
                        "plan", "milestone", "day"]): _garbage(rng, depth + 1)
            for _ in range(rng.randint(0, 6))}


class MalformedSettingsAreDroppedNotRaised(unittest.TestCase):
    def test_an_unhashable_paycheck_answer_drops_its_key_with_a_note(self):
        key = paychecks.CURRENT + "a" * 40
        for answer in (["x"], {}, {"a": 1}):
            with self.subTest(answer=answer):
                cfg = {"paycheck_ss_withheld": {key: [
                    {"answer": answer, "acct": "a", "who": "f:x"}] * 21}}
                notes = restore.clean_config_shapes(cfg)
                self.assertEqual(cfg.get("paycheck_ss_withheld"), {})
                self.assertTrue(notes)

    def test_a_real_restore_with_an_unhashable_answer_lands_the_rest(self):
        conn = make_db()
        try:
            write_config(conn)
            key = paychecks.CURRENT + "e" * 40
            restore.restore_zip(conn, _settings_zip({
                "theme": "dark",
                "paycheck_ss_withheld": {key: [
                    {"answer": ["x"], "acct": "a", "who": "f:x"}] * 21}}))
            cfg = budget.load_config(conn)
        finally:
            conn.close()
        self.assertEqual(cfg.get("theme"), "dark")
        self.assertNotIn(key, cfg.get("paycheck_ss_withheld") or {})

    def test_agreeing_answers_past_the_cap_still_keep_the_first(self):
        key = paychecks.CURRENT + "c" * 40
        rows = [{"answer": "primary", "acct": "a", "who": "f:x"}] * 21
        cfg = {"paycheck_ss_withheld": {key: rows}}
        restore.clean_config_shapes(cfg)
        kept = cfg["paycheck_ss_withheld"].get(key)
        self.assertEqual(len(kept or []), paychecks.ANSWERS_PER_KEY)

    def test_every_settings_cleaner_survives_json_garbage(self):
        rng = random.Random(4417)
        for key in restore._CONFIG_SHAPES:
            for _ in range(60):
                v = _garbage(rng)
                if rng.random() < 0.5:
                    v = {paychecks.CURRENT + "d" * 40: v, "x": v}
                with self.subTest(key=key, value=repr(v)[:120]):
                    cfg = {key: v}
                    notes = restore.clean_config_shapes(cfg)
                    self.assertIsInstance(notes, list)


if __name__ == "__main__":
    unittest.main()
