"""The server image's moving inputs can each be fixed by the builder.

The base images are tags and the database client comes from a repository
that replaces packages in place, so the same commit built on two days can
differ. A builder who needs one exact image names each input by build
argument; a builder who passes nothing gets the build the file has always
described. And the tools that install the hashed dependency file are
themselves named by version, since nothing else pins them.
"""
import re
import unittest
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[2] / "docker" / "Dockerfile"


def _lines():
    """Instructions with continuation lines joined and comments dropped."""
    text = re.sub(r"(?m)^\s*#.*\n", "", DOCKERFILE.read_text())
    return [re.sub(r"\s+", " ", line).strip()
            for line in text.replace("\\\n", " ").splitlines() if line.strip()]


def _args(lines):
    """name -> default for every ARG that carries one."""
    out = {}
    for line in lines:
        m = re.fullmatch(r"ARG ([A-Za-z_]+)=(.*)", line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


class ImageBuildInputs(unittest.TestCase):
    def setUp(self):
        self.lines = _lines()
        self.args = _args(self.lines)

    def test_both_base_images_are_build_arguments_declared_before_any_stage(self):
        froms = [line for line in self.lines if line.startswith("FROM ")]
        self.assertEqual(froms, ["FROM ${node_image} AS webapp",
                                 "FROM ${python_image}"])
        first_from = self.lines.index(froms[0])
        declared = [line.split("=")[0] for line in self.lines[:first_from]]
        self.assertIn("ARG node_image", declared)
        self.assertIn("ARG python_image", declared)

    def test_a_build_given_no_arguments_uses_the_same_tags_as_before(self):
        self.assertEqual(self.args["node_image"], "node:22-slim")
        self.assertEqual(self.args["python_image"], "python:3.14-slim")

    def test_the_database_client_is_the_newest_unless_a_version_is_named(self):
        self.assertEqual(self.args["pg_client_version"], "")
        install = next(line for line in self.lines
                       if "postgresql-client-18" in line)
        # empty -> the bare package name; set -> name=version, apt's form
        self.assertIn(
            '"postgresql-client-18${pg_client_version:+=$pg_client_version}"',
            install)
        # an argument is visible only in the stage that declares it, and
        # only to the instructions after it
        stage = self.lines.index("FROM ${python_image}")
        declared = self.lines.index("ARG pg_client_version=")
        self.assertLess(stage, declared)
        self.assertLess(declared, self.lines.index(install))

    def test_the_install_tools_are_named_by_exact_version(self):
        for tool in ("pip", "setuptools", "wheel"):
            with self.subTest(tool=tool):
                self.assertRegex(self.args.get(f"{tool}_version", ""),
                                 r"^\d+(\.\d+)+$")
        installs = [line for line in self.lines
                    if re.search(r"pip install\b", line)]
        self.assertTrue(installs)
        for line in installs:
            self.assertNotIn("--upgrade", line)
        tools = next(line for line in installs if '"pip==' in line)
        for tool in ("pip", "setuptools", "wheel"):
            self.assertIn(f'"{tool}==${{{tool}_version}}"', tools)
        # the tools go in before the dependency file is installed with them
        self.assertLess(tools.index('"wheel=='),
                        tools.index("--require-hashes"))

    def test_the_package_build_backend_comes_from_the_hashed_build_lock(self):
        """Building ./server must not fetch its backend at whatever version
        is current: the backend is installed from a hashed file first,
        outside the image's site-packages, and the build is told to use
        it rather than resolve its own."""
        lock = DOCKERFILE.parents[1] / "server" / "requirements-build.txt"
        pins = re.findall(r"(?m)^([A-Za-z0-9_.-]+)==(\S+)", lock.read_text())
        self.assertIn("hatchling", [name for name, _ in pins])
        blocks = re.split(r"(?m)^(?=[A-Za-z])", lock.read_text())
        for block in blocks:
            if re.match(r"[A-Za-z0-9_.-]+==", block):
                self.assertIn("--hash=sha256:", block, block.split()[0])
        run = " ".join(line for line in self.lines if line.startswith("RUN "))
        backend = re.search(r"pip install --require-hashes --target (\S+) "
                            r"-r server/requirements-build\.txt", run)
        self.assertIsNotNone(backend, "backend not installed from its lock")
        build = re.search(r"PYTHONPATH=(\S+) pip install --no-deps "
                          r"--no-build-isolation \./server\b", run)
        self.assertIsNotNone(build, "./server built with a fetched backend")
        self.assertEqual(backend.group(1), build.group(1))
        self.assertLess(backend.start(), build.start())
        # every pip install of ./server is the isolated-free one
        self.assertEqual(len(re.findall(r"pip install [^&]*\./server\b", run)),
                         1)

    def test_pip_still_leaves_the_finished_image(self):
        self.assertIn("RUN python -m pip uninstall -y pip wheel >/dev/null",
                      self.lines)


if __name__ == "__main__":
    unittest.main()
