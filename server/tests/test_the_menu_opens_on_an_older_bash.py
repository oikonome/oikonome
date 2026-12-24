"""macOS ships bash 3.2, where expanding an empty array under `set -u` ends
the script. The menu must open there before any instance exists, and every
list in the lifecycle scripts that can be empty needs the same care."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# lists checked to hold something before the line that expands them
CHECKED = {"oikonome.sh": {"DUMPS", "dirs"}, "uninstall.sh": {"BK_IN"},
           "scripts/env-file.sh": {"segs"}}


class EmptyListTests(unittest.TestCase):

    def test_a_list_that_can_be_empty_is_expanded_guarded(self):
        for name in ("oikonome.sh", "install.sh", "uninstall.sh",
                     "scripts/env-file.sh", "scripts/backup.sh"):
            text = (ROOT / name).read_text()
            for m in re.finditer(r'"\$\{(\w+)\[@\]\}"', text):
                guard = "${%s[@]+" % m.group(1)
                if text[:m.start()].endswith(guard):
                    continue
                line = text.count("\n", 0, m.start()) + 1
                self.assertIn(m.group(1), CHECKED.get(name, set()),
                              f"{name}:{line} expands a list that may be empty")

    def test_no_sed_script_uses_an_alternation_only_gnu_sed_reads(self):
        # BSD sed takes \\| for a plain bar, so the pattern never matches
        for f in [ROOT / "oikonome.sh", ROOT / "install.sh",
                  ROOT / "uninstall.sh", *(ROOT / "scripts").glob("*.sh")]:
            for n, line in enumerate(f.read_text().splitlines(), 1):
                if re.search(r"\bsed\b(?! -n?E)[^|]*'[^']*\\\|", line):
                    self.fail(f"{f.name}:{n} {line.strip()}")


if __name__ == "__main__":
    unittest.main()
