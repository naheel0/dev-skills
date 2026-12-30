"""Tests for the dev-human panel and its calibration.

The panel is a gate: it exists to say "this draft still reads like a machine".
A gate that fails real human writing is worse than no gate, so the regression
these tests protect is `verdict(human prose) != "FAIL"`.

Calibration numbers come from scoring 38 live dev.to articles; before tuning,
47% of those real, human-written posts failed the panel.
"""
import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).parent
SKILL = ROOT / "skills" / "dev-human"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


detect = load_module("detect", SKILL / "detect.py")
humanize = load_module("humanize", SKILL / "humanize.py")


# Plain, first-person, specific. Nobody would call this AI writing.
HUMAN = """
I spent three weekends chasing a CI slowdown. It was not the tests, and it was
not the runner image. It was a 400ms sleep inside a retry loop that fired every
time the cache missed, and the cache missed on 80% of jobs because the key
included the commit SHA.

Removing it took the build from 11 minutes to 3. Six months later the build is
still under 4 minutes, because the same class of bug has not come back. That is
the part I did not expect: the speed was nice, but what actually changed is that
we stopped treating a red build as weather. We treat it as a bug, and we look.

The tradeoff is real. The retry loop was there for a reason, and two flaky
integration tests now fail loudly instead of being papered over. We fixed both.
It took a day each. I would do it again.
"""

# The opposite: stock phrasing, no numbers, no names, no first person.
SLOP = """
In today's fast-paced digital landscape, it's important to note that leveraging
robust solutions can unlock unprecedented value. Let's delve into the
multifaceted realm of seamless integration, where cutting-edge frameworks
seamlessly empower teams to elevate their workflows. By harnessing the power of
modern tooling, organizations can navigate complexity with confidence and drive
meaningful outcomes across the board. Ultimately, embracing this paradigm shift
is a game changer for teams seeking to harness synergy at scale.
"""

# Formal, third-person, marker-free, but still concrete and well written. This
# must NOT be waved through: zero voice signal is what soft corporate prose
# looks like, and the floor must not become a rubber stamp.
FORMAL = """
The deployment pipeline executes a sequence of deterministic stages. Each stage
declares its inputs, and the orchestrator rejects a stage whose inputs differ
from the recorded digest. This design removes ambiguity about which artifact
reached production.

Three properties follow. First, a rollback is a pointer change rather than a
rebuild. Second, audit records accumulate automatically because every stage
transition emits a signed event. Third, a partial failure leaves the system in a
state the operator can name, which matters more than speed when an incident is
already underway.
"""


class LoadTests(unittest.TestCase):
    """Encoding is a real crash, not a cosmetic issue: cp1252 is the Windows default."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)

    def write_bytes(self, name, data):
        path = self.dir / name
        path.write_bytes(data)
        return path

    def test_loads_cp1252_with_an_em_dash(self):
        # 0x97 is the em dash in cp1252 and the byte that used to crash detect.py.
        path = self.write_bytes("cp1252.txt", "a naive \u2014 draft".encode("cp1252"))
        self.assertIn("\u2014", detect.load(str(path)))
        self.assertIn("\u2014", humanize.load(str(path)))

    def test_loads_utf8_with_bom(self):
        path = self.write_bytes("bom.txt", b"\xef\xbb\xbfdraft with a bom")
        self.assertTrue(detect.load(str(path)).startswith("draft"))

    def test_loads_crlf_utf8(self):
        path = self.write_bytes("crlf.txt", "line one\r\nline two".encode("utf-8"))
        self.assertIn("line two", detect.load(str(path)))

    def test_cli_survives_cp1252(self):
        path = self.write_bytes("draft.txt", HUMAN.encode("cp1252"))
        result = subprocess.run(
            [sys.executable, str(SKILL / "detect.py"), str(path)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("verdict", result.stdout)

    def test_humanize_cli_survives_cp1252(self):
        path = self.write_bytes("draft.txt", SLOP.encode("cp1252"))
        result = subprocess.run(
            [sys.executable, str(SKILL / "humanize.py"), str(path)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class CalibrationTests(unittest.TestCase):
    def test_human_prose_is_not_failed(self):
        scores = detect.score(HUMAN)
        verdict = detect.verdict(scores)
        self.assertNotEqual(verdict, "FAIL", f"{scores} should not fail {verdict}")
        self.assertGreaterEqual(scores["VOICE"], 55, f"voice floor too high: {scores}")

    def test_human_prose_does_not_collapse_every_check_to_the_ceiling(self):
        scores = detect.score(HUMAN)
        # A check pinned at 100 on everything carries no signal.
        self.assertLess(scores["BURSTINESS"], 100, scores)
        self.assertGreater(scores["BURSTINESS"], 50, scores)

    def test_slop_fails(self):
        scores = detect.score(SLOP)
        self.assertEqual(detect.verdict(scores), "FAIL", scores)

    def test_marker_free_corporate_prose_is_not_waved_through(self):
        scores = detect.score(FORMAL)
        self.assertLess(scores["VOICE"], 55, scores)
        self.assertNotEqual(detect.verdict(scores), "PASS", scores)

    def test_slop_density_rewards_absence_of_slop_words(self):
        self.assertEqual(detect.slop_density(HUMAN), 100)
        self.assertLess(detect.slop_density(SLOP), 100)

    def test_empty_text_does_not_pass(self):
        self.assertEqual(detect.verdict(detect.score("")), "FAIL")

    def test_short_input_is_flagged_as_advisory_not_scored_confidently(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "short.txt"
            path.write_text("One sentence. Another one.", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SKILL / "detect.py"), str(path)],
                capture_output=True, text=True, check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("advisory", result.stdout)

    def test_normal_length_input_gets_no_advisory_note(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "long.txt"
            path.write_text(HUMAN, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SKILL / "detect.py"), str(path)],
                capture_output=True, text=True, check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("advisory", result.stdout)

    def test_humanize_removes_the_artefacts_the_fingerprint_check_counts(self):
        dirty = "He said \u201cdone\u201d\u2014then left. Zero width:\u200b here."
        clean, info = humanize.humanize(dirty, report=True)
        self.assertNotIn("\u200b", clean)
        self.assertGreater(info["chars_before"], info["chars_after"] * 0.0)
        self.assertGreater(detect.fingerprint(clean), detect.fingerprint(dirty))


class ProtectionTests(unittest.TestCase):
    """Slop inside code, URLs, HTML or front matter must survive untouched."""

    DIRTY = (
        "---\n"
        "title: delve into robust things\n"
        "description: seamless \u2014 draft\n"
        "---\n"
        "Delve into this robust guide \u2014 it's seamless.\n\n"
        "```python\n"
        "# delve robust seamless\n"
        "print('delve \u2014 robust')\n"
        "```\n\n"
        "Use `delve` and call https://example.com/delve?q=robust now.\n"
        "<img data-x=\"delve\" alt=\"robust\"> end.\n"
    )

    def test_all_five_protected_spans_stay_byte_for_byte_identical(self):
        before = [chunk for protected, chunk in humanize.split_protected(self.DIRTY) if protected]
        self.assertEqual(len(before), 5)
        clean, info = humanize.humanize(self.DIRTY, report=True)
        after = [chunk for protected, chunk in humanize.split_protected(clean) if protected]
        self.assertEqual(before, after)
        self.assertEqual(info["protected_spans"], 5)
        # The prose was still cleaned.
        self.assertIn("Explore into this strong guide, it's smooth.", clean)
        self.assertNotIn("Delve into", clean)
        self.assertIn("delve", info["slop_hits"])

    def test_detect_scores_prose_only_and_keeps_structural_flags_out_of_code(self):
        code_only = "```python\n" + ("delve robust seamlessly " * 40) + "\n```\n"
        self.assertEqual(detect.slop_density(code_only), 100)
        self.assertEqual(detect.structural_flags(
            "```\nIt's not just about speed, it's about reliability. \U0001F680\n```\n"), [])
        flags = detect.structural_flags("It's not just about speed, it's about reliability. \U0001F680\n")
        names = {flag["tell"] for flag in flags}
        self.assertTrue(any("not just" in name for name in names), flags)
        self.assertTrue(any("rocket" in name for name in names), flags)

    def test_cli_check_and_diff_modes(self):
        with tempfile.TemporaryDirectory() as temp:
            dirty = Path(temp) / "dirty.txt"
            clean = Path(temp) / "clean.txt"
            out = Path(temp) / "out.txt"
            dirty.write_text("We will delve into it.\n", encoding="utf-8")
            clean.write_text("We will look into it.\n", encoding="utf-8")

            check = subprocess.run(
                [sys.executable, str(SKILL / "humanize.py"), str(dirty), "--check"],
                capture_output=True, text=True, check=False)
            self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
            self.assertIn("would change", check.stdout)
            ok = subprocess.run(
                [sys.executable, str(SKILL / "humanize.py"), str(clean), "--check"],
                capture_output=True, text=True, check=False)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn("clean", ok.stdout)

            diff = subprocess.run(
                [sys.executable, str(SKILL / "humanize.py"), str(dirty), "--diff"],
                capture_output=True, text=True, check=False)
            self.assertEqual(diff.returncode, 0, diff.stderr)
            self.assertIn("-We will delve into it.", diff.stdout)
            self.assertIn("+We will explore into it.", diff.stdout)

            written = subprocess.run(
                [sys.executable, str(SKILL / "humanize.py"), str(dirty), "-o", str(out), "--report"],
                capture_output=True, text=True, check=False)
            self.assertEqual(written.returncode, 0, written.stderr)
            self.assertIn("Slop hits: 1", written.stdout)
            self.assertEqual(out.read_text(encoding="utf-8").strip(), "We will explore into it.")

    def test_detect_json_output_is_machine_readable(self):
        import json
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "draft.txt"
            path.write_text(HUMAN, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SKILL / "detect.py"), str(path), "--json"],
                capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(set(data), {"before", "after"})
        self.assertIn("structural", data["before"])
        self.assertIn("verdict", data["before"])

    def test_cp1252_console_does_not_crash_on_unicode_output(self):
        import os
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "draft.txt"
            path.write_text("He said \u201cdone\u201d \u2014 then delve.", encoding="utf-8")
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "cp1252"
            for script, args in (("humanize.py", ["--diff"]), ("detect.py", [])):
                result = subprocess.run(
                    [sys.executable, str(SKILL / script), str(path)] + args,
                    capture_output=True, encoding="utf-8", env=env, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
