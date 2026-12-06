"""A console step-up ticket goes to the server once, never twice.

The operator's passkey confirmation is traded for a single-use ticket that
rides the form in a hidden field. The server deletes the ticket when it
redeems it, so a form that sends the same one again is always refused.
The page outlives its own submit more often than it looks: an export
answers with a download and the page stays, a form can post into another
tab, and Back brings the page back with the field still filled.

So every submit collects its own confirmation, and the field never keeps a
ticket that has been sent: it is emptied after the submit and again when
the page is shown.

The page script is run in node against a small stand-in for the form (this
suite has no browser); the test is skipped where node is not installed.
"""

import pathlib
import shutil
import subprocess
import unittest

import oikonome

_PAGES_JS = (pathlib.Path(oikonome.__file__).parent / "web" / "static"
             / "pages.js")


def _console_passkey_block(src: str) -> str:
    """The self-contained block of pages.js that drives the console's
    passkey sign-in, enrolment and step-up forms."""
    anchor = src.index(
        'var loginBtn = document.querySelector("[data-admin-passkey-login]")')
    start = src.rindex("(function () {", 0, anchor)
    loop = src.index("}(stepupForms[i]));", anchor)
    end = src.index("}());", loop) + len("}());")
    return src[start:end]


_HARNESS = r"""
const sent = [];           // the ticket each submit carried to the server
const shown = [];          // window "pageshow" listeners
let minted = 0;
let ceremonies = 0;
const field = { value: "" };
const button = { disabled: false };
const listeners = [];
const form = {
  addEventListener(kind, fn) { if (kind === "submit") listeners.push(fn); },
  querySelector(sel) {
    if (sel === "[name=stepup]") return field;
    if (sel === "button") return button;
    return null;
  },
  parentElement: null,
  // form.submit() sends the fields as they are and fires no submit event
  submit() { sent.push(field.value); },
};
globalThis.window = {
  addEventListener(kind, fn) { if (kind === "pageshow") shown.push(fn); },
  alert() {},
};
globalThis.document = {
  querySelector() { return null; },
  querySelectorAll(sel) {
    return sel === "form[data-admin-stepup]" ? [form] : [];
  },
};
globalThis.location = { assign() {} };
const reply = (body) => Promise.resolve({
  ok: true, text: () => Promise.resolve(JSON.stringify(body)),
});
globalThis.fetch = (url) => {
  if (url.endsWith("/stepup/options")) {
    return reply({ challenge_id: "c", options: { challenge: "AAAA" } });
  }
  minted += 1;
  return reply({ stepup_ticket: "ticket-" + minted });
};
Object.defineProperty(globalThis, "navigator", {
  configurable: true,
  value: { credentials: { get() {
    ceremonies += 1;
    const b = new Uint8Array([1, 2, 3]).buffer;
    return Promise.resolve({ rawId: b, type: "public-key", response: {
      authenticatorData: b, clientDataJSON: b, signature: b } });
  } } },
});

%s

const settle = () => new Promise((r) => setTimeout(r, 20));
// The operator presses the button: the listeners run, and a submit nobody
// prevented goes out natively with whatever the field holds.
async function press() {
  const e = { defaultPrevented: false,
              preventDefault() { this.defaultPrevented = true; } };
  for (const fn of listeners) fn(e);
  if (!e.defaultPrevented) sent.push(field.value);
  await settle();
}

(async () => {
  const failed = [];
  await press();
  if (sent.length !== 1 || sent[0] !== "ticket-1") {
    failed.push("first submit carried " + JSON.stringify(sent));
  }
  if (field.value !== "") {
    failed.push("the sent ticket stayed in the field: " + field.value);
  }

  // the page is still standing (a download, a post into another tab)
  await press();
  if (sent.length !== 2 || sent[1] !== "ticket-2") {
    failed.push("second submit carried " + JSON.stringify(sent));
  }
  if (ceremonies !== 2) {
    failed.push("confirmations asked for: " + ceremonies + ", wanted 2");
  }

  // Back restores the page with the field as the browser remembers it
  field.value = "ticket-2";
  for (const fn of shown) fn({ persisted: true });
  if (field.value !== "") {
    failed.push("a restored page kept its spent ticket: " + field.value);
  }

  // and even a field something refilled is not sent as it stands
  field.value = "ticket-2";
  await press();
  if (sent[2] !== "ticket-3") {
    failed.push("third submit carried " + JSON.stringify(sent));
  }
  if (new Set(sent).size !== sent.length) {
    failed.push("a ticket was sent twice: " + JSON.stringify(sent));
  }
  if (failed.length) { console.error(failed.join("\n")); process.exit(1); }
})();
"""


class ConsoleStepUpTicketIsNeverSentTwiceTests(unittest.TestCase):
    def test_every_submit_carries_its_own_fresh_ticket(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        script = _HARNESS % _console_passkey_block(_PAGES_JS.read_text())
        r = subprocess.run([node, "-e", script], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)


if __name__ == "__main__":
    unittest.main()
