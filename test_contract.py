"""Repo contracts: docs, packaged configs and learned state must agree.

These tests fail when a SKILL.md drifts from the seed JSON, when a config key
becomes dead, or when the learning rule stops resisting pure noise.
"""
import importlib.util
import json
import math
import random
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).parent
SKILLS = ROOT / "skills"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dev_learn = load_module("dev_learn_contract", SKILLS / "dev-learn" / "dev-learn.py")
humanize = load_module("humanize_contract", SKILLS / "dev-human" / "humanize.py")
detect = load_module("detect_contract", SKILLS / "dev-human" / "detect.py")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def markdown_files():
    return [ROOT / "README.md"] + sorted(SKILLS.glob("*/SKILL.md"))


FORMULAS = read_json(SKILLS / "dev-post" / "title-formulas.json")
TAGS = read_json(SKILLS / "dev-post" / "tag-suggestions.json")
RUBRIC = read_json(SKILLS / "dev-profile" / "rubric.json")
SLOP = read_json(SKILLS / "dev-human" / "slop.json")


class ConfigContractTests(unittest.TestCase):
    def test_formula_catalog_is_the_canonical_twelve(self):
        expected = [
            ("#1", "Numbered Listicle"), ("#2", "How To"), ("#3", "Mistake"),
            ("#4", "Personal Story"), ("#5", "Contrarian / Take"),
            ("#6", "Question / Discussion"), ("#7", "Roadmap / Guide"),
            ("#8", "Announcement / Launch"), ("#9", "Comparison"),
            ("#10", "Time Anchor"), ("#11", "Year/Date"), ("#12", "List with Emoji"),
        ]
        self.assertEqual([(f["id"], f["name"]) for f in FORMULAS["formulas"]], expected)
        self.assertTrue(all(f["weight"] == 1.0 and f["uses"] == 0 and f["wins"] == 0
                            for f in FORMULAS["formulas"]))
        self.assertEqual(FORMULAS["min_sample"], 10)
        catalog = FORMULAS["formulas"]
        for raw in ("#9", "9", "#9 Comparison", "Comparison", "comparison"):
            self.assertEqual(dev_learn.resolve_formula_id(raw, catalog), "#9")
        self.assertEqual(dev_learn.resolve_formula_id("#12 Comparison", catalog), "#9")
        self.assertEqual(dev_learn.resolve_formula_id("#12 List with Emoji", catalog), "#12")

    def test_docs_only_reference_real_formula_ids_and_matching_names(self):
        first_word = {f["name"].split()[0]: f["id"] for f in FORMULAS["formulas"]}
        first_word.update({"Story": "#4", "War": "#4", "Listicle": "#1"})
        for path in markdown_files():
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"#(\d+)\b", text):
                number = int(match.group(1))
                self.assertIn(number, range(1, 13),
                              f"{path.name}: #{number} is not a formula")
            for match in re.finditer(r"#(\d+)[ \t]+([A-Za-z][A-Za-z/-]*)", text):
                word = match.group(2)
                if word in first_word:
                    self.assertEqual(f"#{match.group(1)}", first_word[word],
                                     f"{path.name}: #{match.group(1)} {word} names the wrong formula")

    def test_title_examples_and_description_guidance_fit_search_limits(self):
        # Bing flags titles over ~65 chars and descriptions under 100; seed
        # examples and both drafting skills must model the same limits.
        for f in FORMULAS["formulas"]:
            self.assertLessEqual(len(f["example"]), 65, f["id"])
            self.assertLessEqual(len(f["template"]), 65, f["id"])
        post = (SKILLS / "dev-post" / "SKILL.md").read_text(encoding="utf-8")
        repurpose = (SKILLS / "dev-repurpose" / "SKILL.md").read_text(encoding="utf-8")
        for text in (post, repurpose):
            self.assertIn("120–155", text)
            self.assertRegex(text, r"(?:<=|≤)60 chars")

    def test_every_skill_has_matching_frontmatter_and_readme_entry(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        dirs = sorted(path.parent.name for path in SKILLS.glob("*/SKILL.md"))
        self.assertEqual(len(dirs), 9)
        for name in dirs:
            text = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"), name)
            front = text.split("---", 2)[1]
            self.assertRegex(front, rf"(?m)^name:\s*{re.escape(name)}\s*$")
            self.assertRegex(front, r"(?m)^description:", name)
            self.assertIn(f"skills/{name}/SKILL.md", readme, name)
        self.assertIn("Nine skills", readme)

    def test_readme_log_header_matches_the_engine_columns(self):
        lines = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
        header = next(line for line in lines if line.startswith("| date | title |"))
        cells = [c.strip() for c in header.strip("|").split("|")]
        self.assertEqual(cells, dev_learn.COLUMNS)
        self.assertEqual(len(cells), 18)

    def test_packaged_tag_and_rubric_seeds_are_sane(self):
        seen = set()
        for group in ("broad", "niche"):
            for entry in TAGS[group]:
                tag = entry["tag"]
                self.assertEqual(tag, tag.lower())
                self.assertNotIn(" ", tag)
                self.assertNotIn("#", tag)
                self.assertNotIn(tag, seen)
                seen.add(tag)
        ids = [item["id"] for item in RUBRIC["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 13)
        self.assertEqual(RUBRIC["total"], 100)
        self.assertTrue(all(item["weight"] == 1.0 for item in RUBRIC["items"]))

    def test_human_docs_state_the_actual_lexicon_counts(self):
        text = (SKILLS / "dev-human" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn(f"{len(SLOP['replacements'])} stock words", text)
        self.assertIn(f"{len(SLOP['invisible_chars'])} invisible character", text)
        self.assertIn(f"{len(SLOP['typography'])} typographic", text)
        self.assertIn(f"{len(SLOP['structural_tells'])} structural tells", text)

    def test_every_slop_config_key_is_live(self):
        # Invisible classes: every name in slop.json has a regex mapping.
        for name in SLOP["invisible_chars"]:
            self.assertIn(name, humanize.INVISIBLE_CLASSES)
        for name in humanize.INVISIBLE_CLASSES:
            self.assertIn(name, SLOP["invisible_chars"])
        # Typography: every name has a rule, and every rule is named in slop.json.
        for name in SLOP["typography"]:
            self.assertIn(name, humanize.TYPOGRAPHY_RULES)
        for name in humanize.TYPOGRAPHY_RULES:
            self.assertIn(name, SLOP["typography"])
        # Structural tells: each has a name and either a compilable pattern or
        # the known "uniform" check; detect.py actually reads this list.
        self.assertTrue(SLOP["structural_tells"])
        for tell in SLOP["structural_tells"]:
            self.assertTrue(tell.get("name"))
            if tell.get("check") == "uniform":
                self.assertIn(tell.get("name"), [t["name"] for t in detect.SLOP["structural_tells"]])
            else:
                regex = tell["pattern"]
                re.compile(regex)
                sample = "It's not just about speed, it's about reliability. Rocket \U0001F680"
                if tell["name"].startswith("it's not just"):
                    self.assertIsNotNone(re.search(regex, sample, re.IGNORECASE))
        # A dead pattern would never fire on detect.py's own input.
        self.assertTrue(detect.structural_flags("It's not just about speed, it's about reliability."))
        self.assertTrue(detect.structural_flags("Rocket \U0001F680 launch."))

    def test_slop_overlay_merges_replacements_and_overrides_lists(self):
        import os
        import tempfile
        old_env = os.environ.get("DEVTO_HOME")
        old_slop = humanize.SLOP
        try:
            with tempfile.TemporaryDirectory() as temp:
                Path(temp, "slop.json").write_text(json.dumps({
                    "replacements": {"frobnicate": "work"},
                    "typography": [],
                }), encoding="utf-8")
                os.environ["DEVTO_HOME"] = temp
                slop = humanize.reload_slop()
                self.assertEqual(slop["replacements"]["delve"], "explore")
                self.assertEqual(slop["replacements"]["frobnicate"], "work")
                self.assertEqual(slop["typography"], [])
                self.assertEqual(slop["invisible_chars"], SLOP["invisible_chars"])
        finally:
            if old_env is None:
                os.environ.pop("DEVTO_HOME", None)
            else:
                os.environ["DEVTO_HOME"] = old_env
            humanize.SLOP = old_slop


class LearningNoiseTests(unittest.TestCase):
    @staticmethod
    def simulate(seed, posts, signal=None, multiplier=2.0, trials=300):
        rng = random.Random(seed)
        any_move = 0
        moved_total = 0
        detected = 0
        false_moves = 0
        for _ in range(trials):
            rates, tactics = [], []
            for _ in range(posts):
                tactic = rng.randrange(12)
                rate = rng.lognormvariate(math.log(5), 0.7)
                if signal is not None and tactic == signal:
                    rate *= multiplier
                rates.append(rate)
                tactics.append(tactic)
            baseline = sum(rates) / len(rates)
            moved = []
            promoted = set()
            for tactic in range(12):
                entries = [(r, 1.0) for r, t in zip(rates, tactics) if t == tactic]
                stats = dev_learn.tactic_stats(entries, baseline)
                weight = dev_learn.weight_for(stats, 1.0, True)
                if weight != 1.0:
                    moved.append(tactic)
                if weight == 1.1:
                    promoted.add(tactic)
            any_move += bool(moved)
            moved_total += len(moved)
            if signal is not None:
                detected += signal in promoted
                false_moves += len(set(moved) - {signal})
        return {
            "any_move_rate": any_move / trials,
            "moves_per_trial": moved_total / trials,
            "detection_rate": detected / trials,
            "false_moves_per_trial": false_moves / trials,
        }

    def test_pure_noise_rarely_moves_a_single_weight(self):
        noise = self.simulate(seed=7, posts=24)
        # Old top-5/bottom-5 rule moved 10 weights in every run; the gated rule
        # mostly leaves everything alone on small noisy accounts.
        self.assertLess(noise["moves_per_trial"], 1.0, noise)
        self.assertLess(noise["any_move_rate"], 0.60, noise)

    def test_a_strong_true_signal_is_detected_at_48_posts(self):
        signal = self.simulate(seed=8, posts=48, signal=0, multiplier=3.0)
        self.assertGreater(signal["detection_rate"], 0.65, signal)
        self.assertLess(signal["false_moves_per_trial"], 0.70, signal)


if __name__ == "__main__":
    unittest.main()
