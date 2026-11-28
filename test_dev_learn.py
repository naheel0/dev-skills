import contextlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SPEC = importlib.util.spec_from_file_location(
    "dev_learn", Path(__file__).parent / "skills" / "dev-learn" / "dev-learn.py"
)
dev_learn = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dev_learn)


class LearnTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.skills = Path(self.temp.name)
        (self.skills / "dev-post").mkdir()
        (self.skills / "dev-human").mkdir()
        (self.skills / "dev-profile").mkdir()
        dev_learn.SKILLS = self.skills
        self.formulas_path = self.skills / "dev-post" / "title-formulas.json"
        self.tags_path = self.skills / "dev-post" / "tag-suggestions.json"
        self.write_json(self.formulas_path, {
            "formulas": [{"id": "#1", "weight": 1.0, "uses": 0, "wins": 0}],
            "archive": [], "min_sample": 10,
        })
        self.write_json(self.tags_path, {
            "broad": [{"tag": "ai", "weight": 1.0, "uses": 0, "wins": 0}],
            "niche": [], "archive": [], "min_sample": 10,
        })

    @staticmethod
    def write_json(path, value):
        path.write_text(json.dumps(value), encoding="utf-8")

    @staticmethod
    def read_json(path):
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def post(index, engagement_rate=None):
        return {
            "date": f"2026-01-{index:02d}",
            "title": f"Post {index}",
            "formula_id": "#1",
            "tags": "ai",
            "engagement_rate": engagement_rate or "",
        }

    def test_un_audited_rows_do_not_satisfy_the_ten_post_gate(self):
        rows = [self.post(i, "10%" if i == 1 else None) for i in range(1, 11)]
        with contextlib.redirect_stdout(io.StringIO()):
            dev_learn.learn_formulas(rows, apply=True)
            dev_learn.learn_tags(rows, apply=True)

        formula = self.read_json(self.formulas_path)["formulas"][0]
        tag = self.read_json(self.tags_path)["broad"][0]
        self.assertEqual(formula["weight"], 1.0)
        self.assertEqual(tag["weight"], 1.0)

    def test_applying_the_same_audited_posts_twice_is_idempotent(self):
        rows = [self.post(i, "10%") for i in range(1, 11)]
        with contextlib.redirect_stdout(io.StringIO()):
            for _ in range(2):
                dev_learn.learn_formulas(rows, apply=True)
                dev_learn.learn_tags(rows, apply=True)

        formula = self.read_json(self.formulas_path)["formulas"][0]
        tag = self.read_json(self.tags_path)["broad"][0]
        self.assertEqual(formula["weight"], 1.1)
        self.assertEqual(formula["uses"], 10)
        self.assertEqual(formula["wins"], 1)
        self.assertEqual(tag["weight"], 1.1)
        self.assertEqual(tag["uses"], 10)
        self.assertEqual(tag["wins"], 1)

        with contextlib.redirect_stdout(io.StringIO()):
            dev_learn.learn_formulas(rows + [self.post(11, "10%")], apply=True)
            dev_learn.learn_tags(rows + [self.post(11, "10%")], apply=True)
        formula = self.read_json(self.formulas_path)["formulas"][0]
        tag = self.read_json(self.tags_path)["broad"][0]
        self.assertEqual(formula["weight"], 1.2)
        self.assertEqual(formula["uses"], 11)
        self.assertEqual(formula["wins"], 2)
        self.assertEqual(tag["weight"], 1.2)
        self.assertEqual(tag["uses"], 11)
        self.assertEqual(tag["wins"], 2)


class SkillsCliPackagingTests(unittest.TestCase):
    def test_cli_discovers_all_skills_and_the_helper_script_is_packaged(self):
        root = Path(__file__).parent
        skill_dirs = {path.parent.name for path in (root / "skills").glob("*/SKILL.md")}
        self.assertEqual(skill_dirs, {
            "dev-audit", "dev-comment", "dev-human", "dev-learn",
            "dev-post", "dev-profile", "dev-repurpose",
        })
        self.assertTrue((root / "skills" / "dev-learn" / "dev-learn.py").is_file())
        self.assertEqual(dev_learn.default_skills_dir(), root / "skills")
        self.assertIn("npx skills add naheel0/dev-skills", (root / "README.md").read_text(encoding="utf-8"))

    def test_legacy_script_entrypoint_remains_available(self):
        root = Path(__file__).parent
        result = subprocess.run(
            [sys.executable, str(root / "dev-learn.py"), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("self-improvement learn() script", result.stdout)

    def test_legacy_launcher_works_after_manual_install(self):
        root = Path(__file__).parent
        with tempfile.TemporaryDirectory() as temp_dir:
            install = Path(temp_dir)
            shutil.copyfile(root / "dev-learn.py", install / "dev-learn.py")
            shutil.copytree(root / "skills" / "dev-learn", install / "dev-learn")
            result = subprocess.run(
                [sys.executable, str(install / "dev-learn.py"), "--help"],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("self-improvement learn() script", result.stdout)


if __name__ == "__main__":
    unittest.main()
