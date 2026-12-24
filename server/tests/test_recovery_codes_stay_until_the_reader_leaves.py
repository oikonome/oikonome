"""The second-factor gate stays up over anything it shows only once.

The factor counts on the server the moment it is saved, so from then on
/api/me says no factor is owed, while the gate is still showing the
recovery codes that nothing will show again. The shell reads /api/me on a
timer. If that answer alone closed the gate, the codes would be gone
seconds after they appeared, and a reader who later loses the factor would
be locked out. So the gate tells the shell to hold it before it shows such
a screen, and the shell lets go only when the reader is done.

Source-shaped, like the other client-shape tests.
"""

import pathlib
import re
import unittest

import oikonome

ROOT = pathlib.Path(oikonome.__file__).parent.parent.parent


class RecoveryCodesStay(unittest.TestCase):

    def setUp(self):
        self.app = (ROOT / "webapp/src/App.tsx").read_text()
        self.gate = (ROOT / "webapp/src/components/TwoFactorGate.tsx").read_text()

    def test_every_screen_shown_once_holds_the_gate_first(self):
        for mode in ("codes", "note", "lost"):
            sets = re.findall(r'.*setMode\("%s"\).*' % mode, self.gate)
            self.assertTrue(sets, mode)
            for line in sets:
                self.assertRegex(line, r'onHold\(\);.*setMode\("%s"\)' % mode)

    def test_a_lost_answer_to_an_enrolment_leads_to_a_sheet(self):
        """The server can save the factor and the reply never arrive: the
        codes it made are then on file and unseen. Both ways of enrolling
        go through the screen that makes a set the reader does see."""
        for step in ("api.totpConfirm(", "api.passkeyRegister("):
            tail = self.gate[self.gate.index(step):]
            self.assertIn("answerLost(e)) heldLost();",
                          tail[:tail.index("finally")], step)
        lost = self.gate[self.gate.index("const recoverLost ="):]
        lost = lost[:lost.index("finally")]
        self.assertLess(lost.index("api.me()"),
                        lost.index("api.recoveryRegenerate()"))
        self.assertIn('needs_2fa', lost)
        self.assertRegex(self.gate, r'mode === "lost" \?')

    def test_every_settings_door_that_replaces_the_codes_says_so_when_lost(
            self):
        """The same loss behind a Settings button voids the saved sheet: a
        plain error there would leave its reader keeping dead codes. The
        cards are re-read too, so a first authenticator that did go on does
        not leave its enrolment form open."""
        web = (ROOT / "webapp/src/pages/Settings.tsx").read_text()
        phone = (ROOT / "mobile/src/app/security.tsx").read_text()
        for src, doors in ((web, (
                "api.totpConfirm(", "api.totpDisable(",
                "api.recoveryRegenerate(", "api.passkeyDelete(",
                "api.passkeyRegister(", "api.passwordChange(",
                "api.emailChange(")),
                (phone, (
                "client!.totpConfirm(", "client!.totpDisable(",
                "client!.recoveryRegenerate(", "client!.passwordChange(",
                "client!.emailChange("))):
            for door in doors:
                with self.subTest(door=door):
                    self.assertEqual(src.count(door), 1)
                    tail = src[src.index(door):]
                    end = tail.index("useMutation({")
                    self.assertRegex(tail[:end], r"failSheet|answerLost\(e\)")
            self.assertIn("SHEET_ANSWER_LOST", src)
            self.assertIn("enroll && !(first && enabled) ? (", src)
            # the sheet still open from before may be the dead one: it
            # does not stay up under "save these"
            for part in re.split(r"answerLost\(e\)", src)[1:]:
                self.assertRegex(part[:420], r"set(Recovery|Codes)\(null\)")

    def test_the_shell_keeps_a_held_gate_whatever_me_answers(self):
        self.assertIn("if (me.data.needs_2fa || gateHeld)", self.app)
        self.assertRegex(self.app, r"onHold=\{\(\) => setGateHeld\(true\)\}")
        self.assertEqual(self.app.count("setGateHeld(false)"), 1)
        self.assertRegex(self.app, r"onDone=\{\(\) => \{ setGateHeld\(false\)")

    def test_a_restart_does_not_reload_a_held_gate(self):
        effect = self.app[self.app.index("const restartSeen ="):
                          self.app.index("window.location.reload();")]
        self.assertIn("if (gateHeld || reloadHeld()) return;", effect)

    def test_me_is_not_read_on_a_timer_while_a_factor_is_owed(self):
        self.assertRegex(self.app, r"refetchInterval: \(q\) => q\.state\.data\?\.needs_2fa \? false")


if __name__ == "__main__":
    unittest.main()
