"""A live link token never reaches a log or the terminal.

Whoever holds one can open the session it names at the bank feed. The queue
logs what a job returns, and the reset command prints what it could not hand
back, so neither may carry the token."""

import asyncio
import contextlib
import io
import logging
import unittest
import uuid
from unittest import mock

from oikonome.db import reset
from oikonome.jobs import plaid_links, worker


class LinkTokensStayPrivateTests(unittest.TestCase):
    def setUp(self):
        self.tokens = [f"link-sandbox-{uuid.uuid4()}" for _ in range(3)]

    def test_the_sweeps_result_counts_outcomes_and_names_no_session(self):
        found = dict(zip(self.tokens, ("open", "open", "error")))
        with mock.patch.object(plaid_links, "sweep", lambda: found):
            out = asyncio.run(worker.plaid_link_sweep({}))
        self.assertEqual(out, {"open": 2, "error": 1})

    def test_the_reset_command_names_a_session_by_its_hash(self):
        lt, tid = self.tokens[0], str(uuid.uuid4())
        err, said = io.StringIO(), io.StringIO()
        handler = logging.StreamHandler(said)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        with mock.patch.object(plaid_links, "hand_back_open_sessions",
                               lambda t: {lt: "busy"}), \
                contextlib.redirect_stderr(err):
            reset.hand_back_open_links(tid)
        self.assertIn("(busy)", err.getvalue())
        self.assertIn(plaid_links.token_key(lt)[:12], err.getvalue())
        self.assertNotIn(lt, err.getvalue() + said.getvalue())


if __name__ == "__main__":
    unittest.main()
