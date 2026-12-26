import contextlib
import importlib.util
import io
import json
import os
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
            "dev-audit", "dev-comment", "dev-human", "dev-learn", "dev-plan",
            "dev-post", "dev-profile", "dev-reply", "dev-repurpose",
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


class FetchTests(unittest.TestCase):
    HEADER = (
        "| date | title | formula_id | tags | cover | canonical | series | published | "
        "views | reactions | comments | followers_at_publish | "
        "engagement_rate | comment_ratio | reach_multiple | human_score | audit_rank | first line |"
    )
    SEPARATOR = (
        "|------|-------|------------|------|-------|-----------|--------|-----------|"
        "---------|----------|----------|-------------------|"
        "-----------------|---------------|----------------|-------------|------------|------------|"
    )

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.log_path = Path(self.temp.name) / "log.md"
        self.log_path.write_text(
            "\n".join([
                "# dev.to post log",
                "",
                self.HEADER,
                self.SEPARATOR,
                "| 2026-01-01 | How I cut costs | #1 | ai | - | https://dev.to/u/how-i-cut-costs | - | yes | | | | | | | | 86 | | first |",
                "| 2026-01-02 | Already done | #2 | ai | - | - | - | yes | | | | | 5.0% | 10.0% | | 80 | | other |",
                "",
            ]) + "\n",
            encoding="utf-8",
        )
        self.old_log = dev_learn.LOG
        dev_learn.LOG = self.log_path
        self.addCleanup(setattr, dev_learn, "LOG", self.old_log)

    def test_normalize_title_drops_formula_prefix(self):
        self.assertEqual(dev_learn.normalize_title("#12 Comparison - How I cut costs!"), "how i cut costs")
        self.assertEqual(dev_learn.normalize_title("How I cut costs"), "how i cut costs")

    def test_find_article_matches_canonical_then_title(self):
        articles = [
            {"id": 1, "title": "Other", "url": "https://dev.to/u/other"},
            {"id": 2, "title": "How I cut costs", "url": "https://dev.to/u/how-i-cut-costs"},
        ]
        by_canonical = dev_learn.find_article(
            {"canonical": "https://dev.to/u/other", "title": "nope"}, articles)
        self.assertEqual(by_canonical["id"], 1)
        by_title = dev_learn.find_article(
            {"canonical": "", "title": "#12 Comparison - How I cut costs"}, articles)
        self.assertEqual(by_title["id"], 2)
        self.assertIsNone(dev_learn.find_article({"canonical": "", "title": "missing"}, articles))

    def test_compute_metrics(self):
        metrics = dev_learn.compute_metrics(10, 5, 1000)
        self.assertEqual(metrics["engagement_rate"], "1.5%")
        self.assertEqual(metrics["comment_ratio"], "50.0%")
        self.assertEqual(metrics["views"], 1000)
        self.assertIsNone(dev_learn.compute_metrics(0, 0, 0))
        self.assertNotIn("reach_multiple", metrics)

    def test_compute_metrics_fills_reach_multiple_from_followers(self):
        # GET /api/users/me exposes followers_count, so this cell is fillable.
        metrics = dev_learn.compute_metrics(10, 5, 1000, followers=250)
        self.assertEqual(metrics["reach_multiple"], "4.0x")
        self.assertEqual(metrics["engagement_rate"], "1.5%")
        # No followers means no divisor: leave the cell blank, never divide by zero.
        self.assertNotIn("reach_multiple", dev_learn.compute_metrics(10, 5, 1000, followers=0))

    def test_reach_uses_the_snapshot_not_todays_followers(self):
        # Dividing by today's count measures follower growth, not distribution.
        metrics = dev_learn.compute_metrics(10, 5, 1000, followers=250, followers_at_publish=200)
        self.assertEqual(metrics["reach_multiple"], "5.0x")
        self.assertEqual(metrics["followers_at_publish"], 200)
        # No snapshot yet: today's count is the fallback and gets stored as one.
        metrics = dev_learn.compute_metrics(10, 5, 1000, followers=250)
        self.assertEqual(metrics["reach_multiple"], "4.0x")
        self.assertEqual(metrics["followers_at_publish"], 250)

    def test_followers_at_publish_is_recovered_from_the_stored_reach(self):
        # Rows written before the snapshot column divided views by that day's
        # followers, so views / reach recovers the count.
        self.assertEqual(dev_learn.row_followers_at_publish({"reach_multiple": "4.0x"}, 1000, 999), 250)
        # A stored snapshot wins over re-derivation, so it can never drift.
        self.assertEqual(
            dev_learn.row_followers_at_publish(
                {"followers_at_publish": "180", "reach_multiple": "4.0x"}, 1000, 999),
            180,
        )
        # Nothing to recover: fall back to today's count, never divide by zero.
        self.assertEqual(dev_learn.row_followers_at_publish({}, 1000, 250), 250)
        self.assertEqual(dev_learn.row_followers_at_publish({"reach_multiple": "-"}, 1000, 250), 250)
        # Views grew since that reach was written (26/0.7 = 37 > today's 24):
        # the recovery inflates, so today's count wins instead of inventing
        # followers that never existed.
        self.assertEqual(dev_learn.row_followers_at_publish({"reach_multiple": "0.7x"}, 26, 24), 24)

    def test_rate_is_withheld_below_the_view_floor(self):
        # 3 views and 1 reaction is 33%, which would outrank a post with 24 views.
        thin = dev_learn.compute_metrics(1, 0, 3, followers=20)
        self.assertNotIn("engagement_rate", thin)
        self.assertNotIn("comment_ratio", thin)
        self.assertEqual(thin["views"], 3)
        self.assertEqual(thin["reach_multiple"], "0.1x")

    def test_api_get_retries_on_429_instead_of_losing_the_run(self):
        import urllib.error

        calls = {"n": 0}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"followers_count": 12}'

        def fake_urlopen(request, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(
                    "https://dev.to/api/users/me", 429, "Too Many Requests",
                    {"Retry-After": "0"}, io.BytesIO(b'{"error": "throttled"}'),
                )
            return FakeResponse()

        self.addCleanup(
            setattr, dev_learn.urllib.request, "urlopen", dev_learn.urllib.request.urlopen
        )
        dev_learn.urllib.request.urlopen = fake_urlopen
        with contextlib.redirect_stdout(io.StringIO()):
            data = dev_learn.api_get("/users/me")
        self.assertEqual(data, {"followers_count": 12})
        self.assertEqual(calls["n"], 2, "should retry once after a 429")

    def test_api_get_gives_up_after_the_retry_budget(self):
        import urllib.error

        calls = {"n": 0}

        def always_429(request, timeout=None):
            calls["n"] += 1
            raise urllib.error.HTTPError(
                "https://dev.to/api/users/me", 429, "Too Many Requests",
                {"Retry-After": "0"}, io.BytesIO(b'{"error": "throttled"}'),
            )

        self.addCleanup(
            setattr, dev_learn.urllib.request, "urlopen", dev_learn.urllib.request.urlopen
        )
        dev_learn.urllib.request.urlopen = always_429
        with contextlib.redirect_stdout(io.StringIO()):
            data = dev_learn.api_get("/users/me", required=False)
        self.assertIsNone(data)
        self.assertEqual(calls["n"], dev_learn.RATE_LIMIT_RETRIES + 1)

    def test_api_get_reports_an_error_that_has_no_body(self):
        # Python 3.9 raises KeyError('file') from HTTPError.read() when fp is
        # None, which used to crash the error-reporting path itself.
        import urllib.error

        def bodyless_429(request, timeout=None):
            raise urllib.error.HTTPError(
                "https://dev.to/api/users/me", 429, "Too Many Requests",
                {"Retry-After": "0"}, None,
            )

        self.addCleanup(
            setattr, dev_learn.urllib.request, "urlopen", dev_learn.urllib.request.urlopen
        )
        dev_learn.urllib.request.urlopen = bodyless_429
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            data = dev_learn.api_get("/users/me", required=False)
        self.assertIsNone(data)
        self.assertIn("HTTP 429", buffer.getvalue())

    def test_api_delay_respects_the_per_minute_cap(self):
        # Forem allows 40 keyed GETs/minute, i.e. 1.5s apart at the limit.
        self.assertGreaterEqual(dev_learn.API_DELAY, 1.5)

    def test_fetch_reads_views_from_the_article_list_and_backfills_raw_counts(self):
        calls = []

        def fake_api_get(path, params=None, required=True, retries=0):
            calls.append((path, dict(params or {})))
            if path == "/articles/me/published":
                return [
                    {
                        "id": 11,
                        "title": "How I cut costs",
                        "url": "https://dev.to/u/how-i-cut-costs",
                        "page_views_count": 1000,
                        "public_reactions_count": 10,
                        "comments_count": 5,
                    },
                    {
                        "id": 12,
                        "title": "Already done",
                        "url": "https://dev.to/u/already-done",
                        "page_views_count": 500,
                        "public_reactions_count": 50,
                        "comments_count": 5,
                    },
                ]
            if path == "/users/me":
                return {"followers_count": 250}
            raise AssertionError(f"unexpected path {path}")

        old_api_get = dev_learn.api_get
        old_sleep = dev_learn.time.sleep
        env = os.environ.get("DEVTO_API_KEY")
        dev_learn.api_get = fake_api_get
        dev_learn.time.sleep = lambda _: None
        os.environ["DEVTO_API_KEY"] = "test"
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                dev_learn.fetch(apply=True)
        finally:
            dev_learn.api_get = old_api_get
            dev_learn.time.sleep = old_sleep
            if env is None:
                os.environ.pop("DEVTO_API_KEY", None)
            else:
                os.environ["DEVTO_API_KEY"] = env

        paths = [call[0] for call in calls]
        self.assertEqual(paths.count("/articles/me/published"), 1)
        self.assertEqual(paths.count("/users/me"), 1)
        # page_views_count matched the totals endpoint exactly (26/30/13/30),
        # so the per-article totals call is gone: one endpoint, one clock.
        self.assertNotIn("/analytics/totals", paths)
        self.assertEqual(calls[0][1], {"per_page": 1000})
        text = self.log_path.read_text(encoding="utf-8")
        # raw counts and the follower snapshot fill in beside the ratios
        self.assertIn("| 1000 | 10 | 5 | 250 | 1.5% | 50.0% | 4.0x |", text)
        # a row with hand-entered rates keeps them and still gets raws + reach
        self.assertIn("| 500 | 50 | 5 | 250 | 5.0% | 10.0% | 2.0x |", text)

    def test_rewrite_log_fills_blanks_without_touching_filled_cells(self):
        updates = {
            0: {"engagement_rate": "1.5%", "comment_ratio": "50.0%", "views": 1000},
            1: {"engagement_rate": "9.9%", "comment_ratio": "99.0%"},
        }
        with contextlib.redirect_stdout(io.StringIO()):
            dev_learn.rewrite_log(updates, apply=True)
        text = self.log_path.read_text(encoding="utf-8")
        self.assertIn("| 1.5% | 50.0% |", text)
        self.assertIn("| 5.0% | 10.0% |", text)  # hand-entered metrics survive
        self.assertIn("# dev.to post log", text)

    def test_rewrite_log_refreshes_reach_multiple_on_filled_rows(self):
        updates = {
            0: {"reach_multiple": "4.0x"},
            1: {"reach_multiple": "9.9x", "engagement_rate": "9.9%"},
        }
        with contextlib.redirect_stdout(io.StringIO()):
            dev_learn.rewrite_log(updates, apply=True)
        text = self.log_path.read_text(encoding="utf-8")
        self.assertIn("| 4.0x |", text)  # derived cell refreshes on blank rows
        self.assertIn("| 9.9x |", text)  # ...and on rows metrics were filled for
        self.assertIn("| 5.0% | 10.0% |", text)  # hand-entered rates still survive

    def test_followers_snapshot_is_one_row_per_day_and_report_reads_it(self):
        path = dev_learn.followers_path()
        self.assertEqual(path, self.log_path.parent / "followers.csv")
        today = dev_learn.datetime.now(dev_learn.timezone.utc).date().isoformat()

        # Dry-run writes nothing.
        with contextlib.redirect_stdout(io.StringIO()) as out:
            dev_learn.record_followers(250, apply=False)
        self.assertFalse(path.exists())
        self.assertIn("dry-run", out.getvalue())

        # Existing history is kept; two runs the same day collapse to one row.
        path.write_text("date,followers\n2026-01-01,200\n", encoding="utf-8")
        dev_learn.record_followers(250, apply=True)
        dev_learn.record_followers(260, apply=True)
        self.assertEqual(
            path.read_text(encoding="utf-8").splitlines(),
            ["date,followers", "2026-01-01,200", f"{today},260"],
        )

        self.assertEqual(dev_learn.read_followers(), [("2026-01-01", 200), (today, 260)])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            dev_learn.report()
        text = out.getvalue()
        self.assertIn("200 on 2026-01-01 -> 260", text)
        self.assertIn("(+60)", text)

    def test_find_orphans_reports_articles_with_no_log_row(self):
        articles = [
            {"id": 11, "title": "How I cut costs", "url": "https://dev.to/u/how-i-cut-costs"},
            {"id": 12, "title": "Never logged", "url": "https://dev.to/u/never-logged"},
        ]
        rows = [{"canonical": "https://dev.to/u/how-i-cut-costs", "title": "nope"}]
        orphans = dev_learn.find_orphans(articles, rows)
        self.assertEqual([a["id"] for a in orphans], [12])
        rows.append({"canonical": "", "title": "Never logged"})
        self.assertEqual(dev_learn.find_orphans(articles, rows), [])


if __name__ == "__main__":
    unittest.main()
