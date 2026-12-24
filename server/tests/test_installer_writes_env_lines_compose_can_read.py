"""What the installer writes into docker/.env on its own is something
compose can read and the stack can run on.

The version note is the tip commit's subject, free text: unquoted, a
subject that opens with a quotation mark ends the value early and compose
refuses the whole file, so the upgrade and every later command fail; a `#`
cuts it short and a `$` starts an interpolation.

The bundled model's memory cap follows the model: a cap below the size of
the model's own weights gets the runner killed, and the default cap is
sized for the smallest one.

The one other file it writes beside it, compose.override.yaml, is the
operator's when the installer did not generate it.
"""

import os
import re
import unittest
from pathlib import Path

from . import lifecycle_stub as ls

ROOT = Path(__file__).resolve().parents[2]
INSTALL = (ROOT / "install.sh").read_text()


def _function(name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{.*?^\}}\n", INSTALL, re.M | re.S)
    assert m, f"install.sh lost {name}"
    return m.group(0)


def _run(test, env_text: str, start: str, end: str, before: str = "",
         path_first: Path | None = None) -> str:
    """The installer's own lines from START up to END, run in a folder
    holding ENV_TEXT as .env; returns the .env they leave."""
    t = ls.tempdir(test)
    (t / ".env").write_text(env_text)
    block = INSTALL[INSTALL.index(start):]
    block = block[:block.index(end)]
    env = {k: v for k, v in os.environ.items() if k != "OLLAMA_MEM_LIMIT"}
    if path_first:
        env["PATH"] = f"{path_first}:{env['PATH']}"
    r = ls.bash('set -euo pipefail\n'
                'ok() { :; }; warn() { :; }; die() { echo "$*" >&2; exit 1; }\n'
                f'. "{ROOT}/scripts/env-file.sh"\n'
                'env_read() { dotenv_get .env "$1"; }\n'
                + _function("set_env") + before + "\n" + block, cwd=t, env=env)
    test.assertEqual(r.returncode, 0, r.stdout + r.stderr)
    return (t / ".env").read_text()


_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*\Z")


def _compose_read(text: str) -> dict:
    """docker compose's reading of an env file, for the forms used here: a
    value that opens with a quote runs to the next one, and whatever is left
    on the line has to be a comment; an unquoted one ends at ` #`, and a `$`
    in it (or inside double quotes) is an interpolation."""
    out = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, eq, v = line.partition("=")
        if not eq or not _KEY.match(key.strip()):
            raise ValueError(f"unexpected character in variable name: {line}")
        if v[:1] in ("'", '"'):
            q = v[0]
            end = v.find(q, 1)
            if end < 0:
                raise ValueError(f"unterminated quoted value: {line}")
            rest = v[end + 1:].strip()
            if rest and not rest.startswith("#"):
                raise ValueError(f"unexpected text after the value: {line}")
            v = v[1:end]
            if q == '"':
                v = re.sub(r"\$(\{[^}]*\}|\w+)", "", v)
        else:
            v = re.sub(r"\s#.*$", "", v).strip()
            v = re.sub(r"\$(\{[^}]*\}|\w+)", "", v)
        out[key.strip()] = v
    return out


SUBJECTS = [
    '"Left over" is said only when the pot\'s money is gone',
    "'Quoted' at the front",
    "A pot below $0 says so, and $HOME stays a word",
    "Fix #12 and #13",
    "An open ${ brace",
    "A back\\slash at the end\\",
    "Plain words",
]


class VersionNoteTests(unittest.TestCase):

    def _note(self, subject: str) -> str:
        t = ls.tempdir(self)
        (t / "git").write_text(
            f"#!/bin/sh\ncat '{t}/subject'\n")
        (t / "git").chmod(0o755)
        (t / "subject").write_text(subject + "\n")
        return _run(self, "OIKONOME_PORT=8042\n", "VER_NOTE=$(git log",
                    "# build the baked manifest", before="VER=1.2.3",
                    path_first=t)

    def test_any_commit_subject_leaves_a_file_compose_reads(self):
        for subject in SUBJECTS:
            with self.subTest(subject=subject):
                got = _compose_read(self._note(subject))
                self.assertEqual(got["OIKONOME_PORT"], "8042")
                self.assertEqual(got["OIKONOME_VERSION_NOTE_FOR"], "1.2.3")
                # every word of it arrives, whatever the punctuation became
                self.assertEqual(re.findall(r"\w+", got["OIKONOME_VERSION_NOTE"]),
                                 re.findall(r"\w+", subject))

    def test_the_scripts_own_reader_agrees(self):
        text = self._note(SUBJECTS[0])
        t = ls.tempdir(self)
        (t / ".env").write_text(text)
        r = ls.bash(f'. "{ROOT}/scripts/env-file.sh"\n'
                    'dotenv_get .env OIKONOME_VERSION_NOTE', cwd=t)
        self.assertEqual(r.stdout.rstrip("\n"),
                         _compose_read(text)["OIKONOME_VERSION_NOTE"])


class ModelMemoryCapTests(unittest.TestCase):

    def _cap(self, env_text: str) -> str:
        text = _run(self, env_text, "# the bundled model's memory cap",
                    "# 2a. version stamp")
        return _compose_read(text).get("OLLAMA_MEM_LIMIT", "")

    def test_the_cap_fits_the_model_the_installer_enabled(self):
        self.assertEqual(self._cap("COMPOSE_PROFILES=llm\n"
                                   "OIKONOME_LLM_MODEL=qwen2.5:7b\n"), "6g")
        self.assertEqual(self._cap("COMPOSE_PROFILES=tls,llm\n"
                                   "OIKONOME_LLM_MODEL=qwen2.5:1.5b\n"),
                         "3600m")

    def test_a_cap_already_set_is_the_operators(self):
        self.assertEqual(self._cap("COMPOSE_PROFILES=llm\n"
                                   "OIKONOME_LLM_MODEL=qwen2.5:7b\n"
                                   "OLLAMA_MEM_LIMIT=5g\n"), "5g")

    def test_no_bundled_model_sets_no_cap(self):
        self.assertEqual(self._cap("COMPOSE_PROFILES=tls\n"
                                   "OIKONOME_LLM_MODEL=qwen2.5:7b\n"), "")
        self.assertEqual(self._cap("OIKONOME_PORT=8042\n"), "")

    def _sized(self, model):
        r = ls.bash(f'set -euo pipefail\n. "{ROOT}/scripts/env-file.sh"\n'
                    f"llm_mem_limit '{model}' || echo unknown",
                    cwd=ls.tempdir(self))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_the_cap_grows_with_the_size_the_name_gives(self):
        for model, cap in (
                ("qwen2.5:0.5b", "3600m"), ("qwen2.5:1.5b", "3600m"),
                ("smollm2:135m", "3600m"), ("llama3.2:3b", "3600m"),
                ("qwen3:4b", "6g"), ("qwen2.5:7b", "6g"),
                ("llama3.1:8b", "7g"), ("llama3.1:8b-instruct-q4_K_M", "7g"),
                ("gemma3:12b", "10g"), ("qwen2.5:14b", "10g"),
                ("qwen2.5:32b", "25g"), ("qwen3:30b-a3b", "23g"),
                ("llama3.3:70b", "51g"),
                ("hf.co/example/Llama-3.2-3B-Instruct-GGUF:Q4_K_M", "3600m"),
                # a picture's tokens sit on top of the weights
                ("qwen2.5vl:3b", "6g"), ("qwen2.5vl:7b", "10g"),
                ("llama3.2-vision:11b", "14g"), ("qwen2.5vl:32b", "29g")):
            self.assertEqual(self._sized(model), cap, model)

    def test_a_name_that_gives_no_size_gets_no_cap(self):
        for model in ("mistral", "mistral:latest", "qwen2.5vl",
                      "llama3.2-vision", "gemma3n:e4b", "",
                      # weights stored wider than the usual four bits
                      "llama3.1:8b-instruct-q8_0", "qwen2.5:7b-instruct-fp16"):
            self.assertEqual(self._sized(model), "unknown", model)

    def test_the_old_blanket_cap_is_sized_to_the_model_on_an_upgrade(self):
        # an older `llm on` wrote 3600m for every model it had no size for
        for cur, model, cap in (("3600m", "llama3.1:8b", "7g"),
                                ("3600m", "qwen2.5:1.5b", "3600m"),
                                ("5g", "llama3.1:8b", "5g")):
            text = _run(self, f"COMPOSE_PROFILES=llm\nOLLAMA_MEM_LIMIT={cur}\n"
                        f"OIKONOME_LLM_MODEL={model}\n",
                        "# the bundled model's memory cap", "# 2a. version stamp")
            self.assertEqual(_compose_read(text)["OLLAMA_MEM_LIMIT"], cap)

    def test_the_installer_leaves_an_unknown_size_to_the_operator(self):
        text = _run(self, "COMPOSE_PROFILES=llm\nOIKONOME_LLM_MODEL=mistral\n",
                    "# the bundled model's memory cap", "# 2a. version stamp",
                    before='warn() { echo "SAID=$*" >> .env; }')
        self.assertNotIn("\nOLLAMA_MEM_LIMIT=", text)
        self.assertRegex(text, r"SAID=.*mistral.*OLLAMA_MEM_LIMIT")

    def _bump(self, model, env_text):
        t = ls.tempdir(self)
        (t / ".env").write_text(env_text)
        src = (ROOT / "oikonome.sh").read_text()
        fn = re.search(r"^llm_bump_mem\(\) \{.*?^\}\n", src, re.M | re.S)
        r = ls.bash('set -euo pipefail\nwarn() { echo "WARN $*"; }\n'
                    f'. "{ROOT}/scripts/env-file.sh"\n'
                    'env_get() { dotenv_get .env "$1"; }\n'
                    + _function("set_env") + fn.group(0)
                    + f"llm_bump_mem '{model}'", cwd=t)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return (_compose_read((t / ".env").read_text()).get(
            "OLLAMA_MEM_LIMIT"), r.stdout)

    def test_turning_a_model_on_raises_the_cap_or_says_it_cannot(self):
        self.assertEqual(self._bump("llama3.1:8b", "OLLAMA_MEM_LIMIT=3600m\n"),
                         ("7g", ""))
        self.assertEqual(self._bump("qwen2.5:1.5b", "OLLAMA_MEM_LIMIT=10g\n"),
                         ("10g", ""))
        # every spelling compose takes is compared, a fraction included
        for cap in ("16G", "16gb", "16GiB", "7.5g", "17179869184", "8388608k"):
            self.assertEqual(
                self._bump("qwen2.5vl:3b", f"OLLAMA_MEM_LIMIT={cap}\n"),
                (cap, ""), cap)
        self.assertEqual(self._bump("qwen2.5vl:7b", "OLLAMA_MEM_LIMIT=7.5G\n"),
                         ("10g", ""))
        # no limit at all is above any cap
        self.assertEqual(self._bump("qwen2.5vl:7b", "OLLAMA_MEM_LIMIT=0\n"),
                         ("0", ""))
        got, said = self._bump("qwen2.5vl:7b", "OLLAMA_MEM_LIMIT=lots\n")
        self.assertEqual(got, "lots")
        self.assertRegex(said, "WARN .*OLLAMA_MEM_LIMIT.*lots")
        for env_text, cap in (("OIKONOME_PORT=8042\n", None),
                              ("OLLAMA_MEM_LIMIT=6g\n", "6g")):
            got, said = self._bump("mistral", env_text)
            self.assertEqual(got, cap)
            self.assertRegex(said, "WARN .*mistral.*OLLAMA_MEM_LIMIT")

    def test_the_manager_sizes_it_by_the_same_table(self):
        for name in ("install.sh", "oikonome.sh"):
            src = (ROOT / name).read_text()
            self.assertIn("llm_mem_limit ", src, name)
            self.assertNotIn("llm_mem_limit()", src, name)


class OperatorsOverrideTests(unittest.TestCase):
    """docker/compose.override.yaml on rootless Podman, where the installer
    has one of its own to write."""

    def _install_over(self, text):
        t = ls.tempdir(self)
        if text is not None:
            (t / "compose.override.yaml").write_text(text)
        block = INSTALL[INSTALL.index("OVERRIDE_MARK="):]
        block = block[:block.index("# 4. build + start")]
        r = ls.bash('set -euo pipefail\nENGINE=podman\n'
                    'podman() { echo true; }\nok() { :; }\n'
                    'warn() { echo "WARN $*"; }\n' + block, cwd=t)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return (t / "compose.override.yaml").read_text(), r.stdout

    def test_a_file_the_operator_wrote_is_kept_and_the_gap_named(self):
        own = "services:\n  ollama:\n    mem_limit: 9g\n"
        kept, said = self._install_over(own)
        self.assertEqual(kept, own)
        self.assertIn("userns_mode: keep-id:uid=999,gid=999", said)

    def test_one_that_already_maps_the_user_needs_no_word(self):
        own = ("services:\n  postgres:\n"
               "    userns_mode: keep-id:uid=999,gid=999\n")
        self.assertEqual(self._install_over(own), (own, ""))

    def test_its_own_file_is_written_and_written_again(self):
        first, _ = self._install_over(None)
        self.assertIn("userns_mode", first)
        again, _ = self._install_over(first.splitlines()[0] + "\nstale: 1\n")
        self.assertEqual(again, first)

    def test_the_guide_says_whose_file_is_kept(self):
        page = (ROOT / "docs/reverse-proxy.md").read_text()
        said = page[page.index("Use the setting, not a compose override"):]
        said = " ".join(said[:said.index("\n## ")].split())
        self.assertNotIn("on every run", said)
        self.assertIn("a file you wrote is kept", said)
        self.assertIn("userns_mode: keep-id:uid=999,gid=999", said)


if __name__ == "__main__":
    unittest.main()
