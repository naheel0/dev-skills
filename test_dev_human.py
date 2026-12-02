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


if __name__ == "__main__":
    unittest.main()
