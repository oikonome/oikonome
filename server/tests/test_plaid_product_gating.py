"""Which Plaid products a link attaches, and the never-refresh rule.

An aggregator bills Liabilities and Investments per Item, so a HOSTED link
requests ["transactions"] only unless OIKONOME_PLAID_PRODUCTS_EXTRA adds
more. A self-hosted link asks for both by default, because that is what
`sync_products` pulls there: the two must agree, or every Item answers
ADDITIONAL_CONSENT_REQUIRED to a product nothing ever asked consent for.
Setting the variable empty opts out of both halves. /transactions/refresh
is billed per request: the client must have NO code path that touches it."""

import inspect
import json
import os
import unittest

import httpx

from oikonome.sync import plaid

from .util import make_db, write_config


def _capture_transport(captured: dict, inst_products=None, fail=()):
    def handler(request):
        path = request.url.path
        captured[path] = json.loads(request.content.decode() or "{}")
        if path in fail:
            return httpx.Response(500, text=json.dumps(
                {"error_code": "INTERNAL_SERVER_ERROR",
                 "error_type": "API_ERROR",
                 "error_message": "unexpected"}))
        if path == "/link/token/create":
            return httpx.Response(200, text=json.dumps(
                {"link_token": "lt-1",
                 "hosted_link_url": "https://hosted.plaid.com/x"}))
        if path == "/item/get":
            return httpx.Response(200, text=json.dumps(
                {"item": {"institution_id": "ins_x"}}))
        if path == "/institutions/get_by_id":
            return httpx.Response(200, text=json.dumps(
                {"institution": {"products": inst_products
                                 if inst_products is not None
                                 else ["transactions", "liabilities",
                                       "investments"]}}))
        return httpx.Response(404, text="{}")
    return httpx.MockTransport(handler)


class EnvMixin:
    _KEYS = ("OIKONOME_PLAID_PRODUCTS_EXTRA", "OIKONOME_HOSTED")

    def setUp(self):
        super().setUp()
        self._env = {k: os.environ.get(k) for k in self._KEYS}
        for k in self._KEYS:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()


class LinkTokenProductTests(EnvMixin, unittest.TestCase):
    def _create(self, inst_products=None, fail=(), **kw) -> dict:
        captured: dict = {}
        client = plaid.Client(
            "cid", "sec", plaid.ENV_URLS["sandbox"],
            transport=_capture_transport(captured, inst_products, fail))
        client.create_hosted_link("tenant-1", client_name="Oikonome", **kw)
        return captured["/link/token/create"]

    def test_hosted_default_is_transactions_only(self):
        os.environ["OIKONOME_HOSTED"] = "1"
        body = self._create()
        self.assertEqual(body["products"], ["transactions"])
        self.assertNotIn("required_if_supported_products", body)
        self.assertEqual(body["transactions"],
                         {"days_requested": plaid.DAYS_REQUESTED})

    def test_self_host_asks_consent_for_what_its_sync_will_pull(self):
        """Off-hosted `sync_products` pulls liabilities and holdings on the
        owner's own Plaid account, so the link must ask for them. Linking
        without the consent and then requesting the product daily earns
        ADDITIONAL_CONSENT_REQUIRED on every Item, which the Accounts page
        reports as a "not shared" pill beside a grant button that carried
        the same empty list and so could never satisfy it."""
        body = self._create()
        self.assertEqual(body["products"], ["transactions"])
        self.assertEqual(body["required_if_supported_products"],
                         ["liabilities", "investments"])

    def test_self_host_opt_out_asks_for_nothing(self):
        """The opt-out is explicit and silences BOTH halves — see
        HostedProductsPullGateTests for the sync side."""
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "none"
        body = self._create()
        self.assertNotIn("required_if_supported_products", body)

    def test_extra_products_env_attaches(self):
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "liabilities"
        body = self._create()
        self.assertEqual(body["products"], ["transactions"])
        self.assertEqual(body["required_if_supported_products"],
                         ["liabilities"])

    def test_extra_products_comma_list(self):
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = \
            " liabilities , investments "
        self.assertEqual(plaid.extra_products(),
                         ["liabilities", "investments"])
        body = self._create()
        self.assertEqual(body["required_if_supported_products"],
                         ["liabilities", "investments"])

    def test_a_list_naming_no_product_asks_for_nothing(self):
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = " , "
        body = self._create()
        self.assertNotIn("required_if_supported_products", body)

    def test_update_mode_sends_no_products(self):
        os.environ["OIKONOME_HOSTED"] = "1"
        body = self._create(access_token="access-x")
        self.assertNotIn("products", body)
        self.assertNotIn("required_if_supported_products", body)

    def test_update_mode_requests_missing_consent(self):
        # An Item linked before an extra product was enabled answers
        # ADDITIONAL_CONSENT_REQUIRED to that product forever; update mode
        # is the only door that can add the consent, so the update-mode
        # link token must ask for the configured extra products.
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "liabilities,investments"
        body = self._create(access_token="access-x")
        self.assertEqual(body.get("additional_consented_products"),
                         ["liabilities", "investments"])

    def test_update_mode_consent_filtered_to_institution_support(self):
        # Unlike required_if_supported_products at link creation, update
        # mode HARD-REJECTS an unsupported product (INVALID_FIELD:
        # "investments not supported by <institution>"), so the request must
        # intersect with the institution's own product list.
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "liabilities,investments"
        body = self._create(access_token="access-x",
                            inst_products=["transactions", "liabilities"])
        self.assertEqual(body.get("additional_consented_products"),
                         ["liabilities"])

    def test_update_mode_no_supported_extra_omits_the_field(self):
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "investments"
        body = self._create(access_token="access-x",
                            inst_products=["transactions"])
        self.assertNotIn("additional_consented_products", body)

    def test_a_failed_item_lookup_still_asks_for_the_full_consent(self):
        """The filter needs two Plaid calls, and either can fail on a
        hiccup, a rate limit, or a shape we did not expect. Dropping the
        consent request then would mean the repair door quietly stops
        repairing the missing consent — forever, since only update mode
        can add it. The deliberate choice is the opposite: send the full
        list and let Link name the unsupported product, which at worst
        fails the same repair that was already failing."""
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "liabilities,investments"
        body = self._create(access_token="access-x", fail=("/item/get",))
        self.assertEqual(body.get("additional_consented_products"),
                         ["liabilities", "investments"])

    def test_a_failed_institution_lookup_still_asks_for_the_full_consent(self):
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "liabilities,investments"
        body = self._create(access_token="access-x",
                            fail=("/institutions/get_by_id",))
        self.assertEqual(body.get("additional_consented_products"),
                         ["liabilities", "investments"])

    def test_update_mode_no_extra_no_consent_key(self):
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "none"
        body = self._create(access_token="access-x")
        self.assertNotIn("additional_consented_products", body)


class ContainerEnvironmentTests(EnvMixin, unittest.TestCase):
    """The knob has to work in the shape a container actually delivers.

    compose materialises every key it declares, so "the variable left
    commented out" — the documented self-host default — reaches the app as
    an empty string. A test that deletes the key from os.environ measures a
    state no containerized install can reach, and would stay green while the
    default is dead in the standard deployment path."""

    def test_an_empty_forwarded_value_keeps_the_self_host_default(self):
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = ""
        self.assertEqual(plaid.extra_products(),
                         ["liabilities", "investments"])

    def test_whitespace_is_the_same_as_empty(self):
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "   "
        self.assertEqual(plaid.extra_products(),
                         ["liabilities", "investments"])

    def test_an_empty_forwarded_value_attaches_nothing_on_hosted(self):
        os.environ["OIKONOME_HOSTED"] = "1"
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = ""
        self.assertEqual(plaid.extra_products(), [])

    def test_the_opt_out_is_a_value_an_operator_can_write_in_a_file(self):
        for spelling in ("none", "None", " NONE "):
            os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = spelling
            self.assertEqual(plaid.extra_products(), [], spelling)

    def test_the_words_other_settings_are_switched_off_with_opt_out_too(self):
        for spelling in ("off", "0", "False", "no"):
            os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = spelling
            self.assertEqual(plaid.extra_products(), [], spelling)
            for product in plaid.BILLED_PRODUCTS + plaid.BILLED_PER_REQUEST:
                self.assertFalse(plaid.plaid_product_allowed(None, product),
                                 (spelling, product))

    def test_only_names_the_code_knows_reach_plaid(self):
        """Plaid refuses a link token naming an unknown product, which
        would close every new bank link over a typo in this setting."""
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "Liabilities, investmnts"
        plaid._products_warned.clear()
        with self.assertLogs(plaid.log, "WARNING") as logs:
            self.assertEqual(plaid.extra_products(), ["liabilities"])
            plaid.extra_products()
        self.assertEqual(len(logs.output), 1)       # said once, not per sync
        self.assertIn("OIKONOME_PLAID_PRODUCTS_EXTRA", logs.output[0])
        self.assertIn("investmnts", logs.output[0])

    def test_the_example_env_documents_the_opt_out_the_code_honours(self):
        """`.env.example` is the contract an operator reads. If it names a
        spelling the code does not honour, the operator's opt-out silently
        becomes a product list."""
        from pathlib import Path
        example = (Path(__file__).resolve().parents[2]
                   / "docker" / ".env.example").read_text()
        self.assertIn(f"OIKONOME_PLAID_PRODUCTS_EXTRA={plaid.PRODUCTS_OPT_OUT}",
                      example)

    def test_the_example_env_offers_only_environments_the_code_knows(self):
        """An environment the code does not know falls back to production,
        so a documented choice missing from the code sends sandbox keys to
        production and every link fails with no error naming the value."""
        from pathlib import Path
        example = (Path(__file__).resolve().parents[2]
                   / "docker" / ".env.example").read_text()
        line = next(ln for ln in example.splitlines()
                    if "OIKONOME_PLAID_ENV=" in ln and "#" in ln[1:])
        choices = line.split("#")[-1].split("(")[0]
        offered = {c.strip() for c in choices.split("|") if c.strip()}
        self.assertTrue(offered, line)
        self.assertEqual(offered, set(plaid.ENV_URLS), line)


class NeverRefreshTests(unittest.TestCase):
    def test_no_code_path_hits_transactions_refresh(self):
        """Hard rule: /transactions/refresh is billed per request.
        No string constant in the connector's CODE may name the endpoint
        (docstrings — which document the prohibition — are exempt); if
        this fails, someone added a refresh call: use /transactions/sync."""
        import ast
        tree = ast.parse(inspect.getsource(plaid))
        bad = "/transactions/" + "refresh"
        for node in ast.walk(tree):
            if isinstance(node, ast.Expr) and \
                    isinstance(node.value, ast.Constant):
                continue                         # docstring statement
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.Constant) and \
                        isinstance(child.value, str):
                    self.assertNotIn(bad, child.value)
        self.assertNotIn("refresh", [m for m in dir(plaid.Client)
                                     if not m.startswith("_")])


class HostedProductsPullGateTests(EnvMixin, unittest.TestCase):
    """sync_products on HOSTED must not touch /liabilities/get or
    /investments/holdings/get unless configuration enables them —
    requesting the endpoint can ATTACH the billed product to the Item."""

    def setUp(self):
        super().setUp()
        self.conn = make_db()
        write_config(self.conn, plaid_client_id="cid", plaid_secret="sec",
                     plaid_env="sandbox")

    def tearDown(self):
        self.conn.close()
        super().tearDown()

    def _run(self) -> list[str]:
        from oikonome.sync import base as sync_base
        sync_base.upsert_item(self.conn, "it-gate", "plaid", "Demo", "tok")
        hit: list[str] = []

        def handler(request):
            hit.append(request.url.path)
            return httpx.Response(200, text=json.dumps(
                {"liabilities": {"credit": [], "mortgage": [], "student": []},
                 "accounts": [], "securities": [], "holdings": []}))
        r = plaid.sync_products(self.conn, "it-gate",
                                transport=httpx.MockTransport(handler))
        self.assertEqual(r, {"liabilities": 0, "holdings": 0})
        return hit

    def test_hosted_ledger_skips_billed_products(self):
        os.environ["OIKONOME_HOSTED"] = "1"
        self.assertEqual(self._run(), [])

    def test_hosted_with_extra_pulls_liabilities_only(self):
        os.environ["OIKONOME_HOSTED"] = "1"
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "liabilities"
        hit = self._run()
        self.assertIn("/liabilities/get", hit)
        self.assertNotIn("/investments/holdings/get", hit)

    def test_self_host_pulls_by_default(self):
        hit = self._run()
        self.assertIn("/liabilities/get", hit)
        # holdings endpoint is only queried when an investment account
        # exists (existing behavior) — no investment account seeded here
        self.assertNotIn("/investments/holdings/get", hit)

    def test_self_host_opt_out_pulls_nothing(self):
        """The opt-out reaches the sync too: off-hosted this method honours
        the variable, or it would spend the owner's money on a product their
        links never consented to."""
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "none"
        self.assertEqual(self._run(), [])

    def test_self_host_pulls_by_default_under_a_container_environment(self):
        """The variable an operator never set is PRESENT and empty in a
        container, because compose declares every key it forwards. That is
        the only shape a containerized install can produce for the
        documented default, and it must pull both products — reading it as
        the opt-out would take liability detail and holdings away from every
        self-host that follows the docs."""
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = ""
        self.assertIn("/liabilities/get", self._run())


class EveryBilledEndpointAsksOnePredicate(EnvMixin, unittest.TestCase):
    """Every Plaid endpoint the connector calls is either included with the
    Transactions product or billed on its own, and every billed one asks
    ``plaid_product_allowed`` before it is called. The operator's opt-out
    (``OIKONOME_PLAID_PRODUCTS_EXTRA=none``) promises nothing billed beyond
    transactions; a billed call that reads its own gate instead of the one
    predicate keeps charging the operator after they said no."""

    # endpoint -> the product name the predicate is asked about
    BILLED = {
        "/liabilities/get": "liabilities",
        "/investments/holdings/get": "investments",
        "/transactions/recurring/get": "recurring",
        "/transactions/enrich": "enrich",
    }
    # included with Transactions, or not a data product at all
    INCLUDED = {
        "/item/public_token/exchange", "/item/get", "/item/remove",
        "/item/webhook/update", "/accounts/get", "/transactions/sync",
        "/link/token/create", "/link/token/get", "/institutions/get_by_id",
        # the history by date range: the Transactions product's own read
        "/transactions/get",
    }

    def _posted_endpoints(self) -> set:
        import ast
        tree = ast.parse(inspect.getsource(plaid))
        out = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and \
                    isinstance(node.func, ast.Attribute) and \
                    node.func.attr == "post" and node.args and \
                    isinstance(node.args[0], ast.Constant) and \
                    isinstance(node.args[0].value, str):
                out.add(node.args[0].value)
        return out

    def test_every_endpoint_called_is_classified(self):
        """A new call site fails here until someone decides whether it is
        billed — and, if it is, gates it."""
        self.assertEqual(self._posted_endpoints(),
                         set(self.BILLED) | self.INCLUDED)

    def test_the_opt_out_refuses_every_billed_product(self):
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "none"
        for product in self.BILLED.values():
            self.assertFalse(plaid.plaid_product_allowed(None, product),
                             product)

    def test_the_self_host_default_allows_every_billed_product(self):
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = ""
        for product in self.BILLED.values():
            self.assertTrue(plaid.plaid_product_allowed(None, product),
                            product)

    def test_an_unknown_product_is_a_programming_error(self):
        with self.assertRaises(ValueError):
            plaid.plaid_product_allowed(None, "balance")

    def _hits(self, call) -> list:
        conn = make_db()
        try:
            write_config(conn, plaid_client_id="cid", plaid_secret="sec",
                         plaid_env="sandbox")
            from oikonome.sync import base as sync_base
            sync_base.upsert_item(conn, "it-billed", "plaid", "Demo", "tok")
            hit: list = []

            def handler(request):
                hit.append(request.url.path)
                return httpx.Response(200, text=json.dumps(
                    {"outflow_streams": [], "inflow_streams": [],
                     "enriched_transactions": []}))
            call(conn, httpx.MockTransport(handler))
            return hit
        finally:
            conn.close()

    def test_the_opt_out_reaches_recurring_streams(self):
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "none"
        self.assertEqual(self._hits(
            lambda c, t: plaid.recurring_streams(c, "it-billed",
                                                 transport=t)), [])

    def test_recurring_streams_still_runs_by_default(self):
        self.assertEqual(self._hits(
            lambda c, t: plaid.recurring_streams(c, "it-billed",
                                                 transport=t)),
            ["/transactions/recurring/get"])

    def test_the_opt_out_reaches_enrich(self):
        import datetime as dt
        from .util import add_txn
        os.environ["OIKONOME_PLAID_PRODUCTS_EXTRA"] = "none"
        out = {}

        def call(c, t):
            add_txn(c, dt.date.today(), 12.0, "MYSTERY SHOP", account="chk")
            out.update(plaid.enrich_rows(c, limit=10, transport=t))
        self.assertEqual(self._hits(call), [])
        self.assertEqual(out["sent"], 0)
        self.assertTrue(out["error"])


if __name__ == "__main__":
    unittest.main()


class TheOptOutReachesTheClients(unittest.TestCase):
    def test_me_turns_the_billed_controls_off_on_any_instance(self):
        """/api/me tells the clients the recurring cross-check and Enrich
        are off under the operator's `none`, self-host included, so their
        controls hide instead of answering a refusal on every press."""
        import os
        import uuid
        from unittest import mock

        from fastapi.testclient import TestClient

        from .util import _ensure_db
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        client = TestClient(appmod.app)
        client.post("/api/signup", data={
            "email": f"optout-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery-staple"})
        with mock.patch.dict(os.environ,
                             {"OIKONOME_PLAID_PRODUCTS_EXTRA": "none"}):
            f = client.get("/api/me").json().get("features") or {}
        self.assertIs(f.get("plaid_recurring"), False)
        self.assertIs(f.get("enrich"), False)
        with mock.patch.dict(os.environ,
                             {"OIKONOME_PLAID_PRODUCTS_EXTRA": ""}):
            f = client.get("/api/me").json().get("features") or {}
        self.assertIsNot(f.get("enrich"), False)
