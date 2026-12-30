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


ROOT = Path(__file__).parent
SPEC = importlib.util.spec_from_file_location(
    "dev_learn", ROOT / "skills" / "dev-learn" / "dev-learn.py"
)
dev_learn = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dev_learn)


class EnvTestCase(unittest.TestCase):
    """Give each test an isolated DEVTO_HOME and DEVTO_SKILLS_DIR."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.skills = self.root / "skills"
        self.home.mkdir()
        self.skills.mkdir()
        self.set_env("DEVTO_HOME", str(self.home))
        self.set_env("DEVTO_SKILLS_DIR", str(self.skills))

    def set_env(self, key, value):
        old = os.environ.get(key)
        os.environ[key] = value

        def restore():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old

        self.addCleanup(restore)

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def read_json(self, path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def write_formula_config(self, extra=None):
        formulas = [
            {"id": "#1", "name": "Numbered Listicle", "weight": 1.0, "uses": 0, "wins": 0},
            {"id": "#2", "name": "How To", "weight": 1.0, "uses": 0, "wins": 0},
            {"id": "#3", "name": "Mistake", "weight": 1.0, "uses": 0, "wins": 0},
        ]
        if extra:
            formulas = extra
        self.write_json(self.skills / "dev-post" / "title-formulas.json",
                        {"formulas": formulas, "min_sample": 10})
        self.write_json(self.skills / "dev-post" / "tag-suggestions.json", {
            "broad": [{"tag": "ai", "weight": 1.0, "uses": 0, "wins": 0},
                      {"tag": "python", "weight": 1.0, "uses": 0, "wins": 0}],
            "niche": [], "min_sample": 10, "max": 4,
        })
        self.write_json(self.skills / "dev-profile" / "rubric.json", {
            "items": [{"id": "bio", "points": 10, "weight": 1.0},
                      {"id": "avatar", "points": 10, "weight": 1.0}],
            "min_sample": 10, "total": 100,
        })

    @staticmethod
    def post(index, engagement_rate=None, formula="#1", tags="ai"):
        return {
            "date": f"2026-01-{index:02d}",
            "title": f"Post {index}",
            "formula_id": formula,
            "tags": tags,
            "engagement_rate": engagement_rate or "",
        }


class LearnTests(EnvTestCase):
    def setUp(self):
        super().setUp()
        self.write_formula_config()

    def audit(self, rows, apply=True):
        dev_learn.write_log(rows)
        with contextlib.redirect_stdout(io.StringIO()):
            return dev_learn.run_audit(apply=apply, as_json=False)

    def weight(self, kind, key):
        doc = self.read_json(dev_learn.weights_path())
        if kind == "formula":
            return next(f for f in doc["formulas"] if f["id"] == key)
        return next(t for t in doc["tags"]["broad"] if t["tag"] == key)

    def test_un_audited_rows_do_not_satisfy_the_ten_post_gate(self):
        rows = [self.post(i, "10%" if i == 1 else None) for i in range(1, 11)]
        self.audit(rows)
        self.assertEqual(self.weight("formula", "#1")["weight"], 1.0)
        self.assertEqual(self.weight("tag", "ai")["weight"], 1.0)

    def test_gate_needs_ten_audited_posts_not_ten_rows(self):
        rows = [self.post(i, "10%") for i in range(1, 10)]
        rows += [self.post(10), self.post(11)]
        self.audit(rows)
        self.assertEqual(self.weight("formula", "#1")["weight"], 1.0)
        self.assertFalse(self.read_json(dev_learn.weights_path())["gate_open"])

    def test_applying_the_same_audited_posts_twice_is_idempotent(self):
        # 6 winning posts on #1/ai and 4 weaker posts on #2/python.
        rows = [self.post(i, "20%", formula="#1", tags="ai") for i in range(1, 7)]
        rows += [self.post(i, "5%", formula="#2", tags="python") for i in range(7, 11)]
        self.audit(rows)
        self.audit(rows)
        formula = self.weight("formula", "#1")
        self.assertEqual((formula["weight"], formula["uses"], formula["wins"]), (1.1, 6, 6))
        tag = self.weight("tag", "ai")
        self.assertEqual((tag["weight"], tag["uses"]), (1.1, 6))

        # A new post re-runs the rule from the evidence, it does not add +0.1.
        self.audit(rows + [self.post(11, "20%", formula="#1", tags="ai")])
        formula = self.weight("formula", "#1")
        self.assertEqual((formula["weight"], formula["uses"]), (1.1, 7))

    def test_calibrated_rule_promotes_demotes_and_holds_against_the_account_baseline(self):
        rows = []
        for i in range(1, 5):
            rows.append(self.post(i, "20%", formula="#1"))
        for i in range(5, 9):
            rows.append(self.post(i, "0%", formula="#2"))
        for i in range(9, 13):
            rows.append(self.post(i, "10%", formula="#3"))
        for row in rows:  # same date so recency decay cancels out
            row["date"] = "2026-01-01"
        self.audit(rows)
        self.assertEqual(self.weight("formula", "#1")["weight"], 1.1)
        self.assertEqual(self.weight("formula", "#1")["verdict"], "promote")
        self.assertEqual(self.weight("formula", "#2")["weight"], 0.9)
        self.assertEqual(self.weight("formula", "#2")["verdict"], "demote")
        self.assertEqual(self.weight("formula", "#3")["weight"], 1.0)
        self.assertEqual(self.weight("formula", "#3")["verdict"], "hold")

    def test_a_tactic_with_fewer_than_three_uses_keeps_its_prior_weight(self):
        rows = [self.post(i, "5%", formula="#2") for i in range(1, 11)]
        rows[0]["engagement_rate"] = "40%"
        rows[0]["formula_id"] = "#1"
        rows[1]["engagement_rate"] = "40%"
        rows[1]["formula_id"] = "#1"
        self.audit(rows)
        self.assertEqual(self.weight("formula", "#1")["weight"], 1.0)
        self.assertEqual(self.weight("formula", "#1")["verdict"], "insufficient")

    def test_tags_match_exact_tokens_never_substrings(self):
        rows = [self.post(i, "10%", formula="#3", tags="email, google, django, ai-tools")
                for i in range(1, 11)]
        self.audit(rows)
        self.assertEqual(self.weight("tag", "ai")["uses"], 0)
        self.assertEqual(self.weight("tag", "ai")["weight"], 1.0)

    def test_partial_install_applies_even_when_sibling_skills_are_missing(self):
        shutil.rmtree(self.skills / "dev-profile")
        (self.skills / "dev-post" / "tag-suggestions.json").unlink()
        rows = [self.post(i, "20%", formula="#1") for i in range(1, 7)]
        rows += [self.post(i, "5%", formula="#2") for i in range(7, 11)]
        self.audit(rows)
        self.assertEqual(self.weight("formula", "#1")["weight"], 1.1)
        self.assertTrue(dev_learn.weights_path().is_file())

    def test_unknown_formula_ids_are_reported_not_silently_dropped(self):
        rows = [self.post(i, "10%", formula="#99 Mystery") for i in range(1, 11)]
        result = self.audit(rows)
        self.assertEqual(result["unrecognized_formulas"], {"#99 Mystery": 10})
        self.assertTrue(all(f["weight"] == 1.0 for f in result["formulas"]))

    def test_formula_id_variants_normalise_to_canonical_ids(self):
        catalog = self.read_json(ROOT / "skills" / "dev-post" / "title-formulas.json")["formulas"]
        for raw in ("#9", "9", "#9 Comparison", "Comparison", "comparison"):
            self.assertEqual(dev_learn.resolve_formula_id(raw, catalog), "#9", raw)
        self.assertEqual(dev_learn.resolve_formula_id("#12 Comparison", catalog), "#9")
        self.assertEqual(dev_learn.resolve_formula_id("#12 List with Emoji", catalog), "#12")
        self.assertEqual(dev_learn.resolve_formula_id("no such formula", catalog), None)
        self.assertEqual(dev_learn.canonical_formula_cell("#12 Comparison", catalog), "#9")

    def test_evidence_ledger_and_descriptive_levers_are_written(self):
        rows = [self.post(i, "10%" if i % 2 else "4%") for i in range(1, 13)]
        for i, row in enumerate(rows):
            row["cover"] = "https://example.com/c.png" if i % 2 else "-"
        result = self.audit(rows)
        self.assertTrue(result["applied"])
        with contextlib.closing(dev_learn.connect()) as conn:
            kinds = {r["kind"] for r in conn.execute("SELECT kind FROM evidence")}
            self.assertEqual(kinds, {"formula", "tag", "lever"})
            self.assertEqual(dev_learn.meta_get(conn, "last_audit"), result["generated_at"])
        doc = self.read_json(dev_learn.weights_path())
        self.assertEqual(doc["schema"], int(dev_learn.SCHEMA_VERSION))
        self.assertEqual(doc["n_audited"], 12)


class LogTests(EnvTestCase):
    def test_escaped_pipes_short_rows_and_unknown_columns_survive_a_round_trip(self):
        header = "| " + " | ".join(dev_learn.COLUMNS + ["notes"]) + " |"
        sep = "|" + "|".join("------" for _ in dev_learn.COLUMNS + ["notes"]) + "|"
        dev_learn.log_path().write_text(
            "# dev.to post log\n\n" + header + "\n" + sep + "\n"
            "| 2026-01-01 | A \\| B | #9 | ai | - | - | - | yes |\n"
            "| 2026-01-02 | Short | #2 | ai | 1 | 2 |\n\n## notes\nkeep this section\n",
            encoding="utf-8",
        )
        rows = dev_learn.parse_log()
        self.assertEqual(rows[0]["title"], "A | B")
        self.assertEqual(len(rows), 2)
        dev_learn.write_log(rows)
        text = dev_learn.log_path().read_text(encoding="utf-8")
        self.assertIn("A \\| B", text)
        self.assertIn("notes", text)
        self.assertIn("## notes\nkeep this section", text)
        self.assertEqual(len(dev_learn.parse_log()), 2)
        self.assertEqual(dev_learn.parse_log()[1]["title"], "Short")

    def test_a_row_with_extra_cells_fails_loudly_instead_of_dropping_data(self):
        dev_learn.log_path().write_text(
            "| date | title |\n|---|---|\n| 2026-01-01 | a | extra |\n",
            encoding="utf-8",
        )
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            dev_learn.parse_log()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("line 3", err.getvalue())

    def test_load_env_handles_bom_export_quotes_and_existing_env(self):
        env_path = dev_learn.devto_home() / ".env"
        env_path.write_text(
            "\ufeff# comment\nexport DEVTO_TEST_KEY=\"quoted value\"\n"
            "DEVTO_TEST_OTHER='single'\nDEVTO_TEST_KEEP=file\n",
            encoding="utf-8",
        )
        old = {k: os.environ.get(k) for k in
               ("DEVTO_TEST_KEY", "DEVTO_TEST_OTHER", "DEVTO_TEST_KEEP")}
        os.environ["DEVTO_TEST_KEEP"] = "real-env"
        try:
            dev_learn.load_env()
            self.assertEqual(os.environ["DEVTO_TEST_KEY"], "quoted value")
            self.assertEqual(os.environ["DEVTO_TEST_OTHER"], "single")
            self.assertEqual(os.environ["DEVTO_TEST_KEEP"], "real-env")
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


class SkillsCliPackagingTests(unittest.TestCase):
    def test_cli_discovers_all_skills_and_the_helper_script_is_packaged(self):
        skill_dirs = {path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md")}
        self.assertEqual(skill_dirs, {
            "dev-audit", "dev-comment", "dev-human", "dev-learn", "dev-plan",
            "dev-post", "dev-profile", "dev-reply", "dev-repurpose",
        })
        self.assertTrue((ROOT / "skills" / "dev-learn" / "dev-learn.py").is_file())
        self.assertEqual(dev_learn.default_skills_dir(), ROOT / "skills")
        self.assertIn("npx skills add naheel0/dev-skills", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_legacy_script_entrypoint_remains_available(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "dev-learn.py"), "--help"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("self-improvement learn() script", result.stdout)

    def test_legacy_launcher_works_after_manual_install(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            install = Path(temp_dir)
            shutil.copyfile(ROOT / "dev-learn.py", install / "dev-learn.py")
            shutil.copytree(ROOT / "skills" / "dev-learn", install / "dev-learn")
            result = subprocess.run(
                [sys.executable, str(install / "dev-learn.py"), "--help"],
                capture_output=True, text=True, check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("self-improvement learn() script", result.stdout)


class FetchTests(EnvTestCase):
    def setUp(self):
        super().setUp()
        dev_learn.write_log([
            {
                "date": "2026-01-01", "title": "How I cut costs", "formula_id": "#1",
                "tags": "ai", "canonical": "https://dev.to/u/how-i-cut-costs", "published": "yes",
                "human_score": "86", "first line": "first",
            },
            {
                "date": "2026-01-02", "title": "Already done", "formula_id": "#2",
                "tags": "ai", "published": "yes", "engagement_rate": "5.0%",
                "comment_ratio": "10.0%", "human_score": "80", "first line": "other",
            },
        ])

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
        metrics = dev_learn.compute_metrics(10, 5, 1000, followers=250)
        self.assertEqual(metrics["reach_multiple"], "4.0x")
        self.assertEqual(metrics["engagement_rate"], "1.5%")
        self.assertNotIn("reach_multiple", dev_learn.compute_metrics(10, 5, 1000, followers=0))

    def test_reach_uses_the_snapshot_not_todays_followers(self):
        metrics = dev_learn.compute_metrics(10, 5, 1000, followers=250, followers_at_publish=200)
        self.assertEqual(metrics["reach_multiple"], "5.0x")
        self.assertEqual(metrics["followers_at_publish"], 200)
        metrics = dev_learn.compute_metrics(10, 5, 1000, followers=250)
        self.assertEqual(metrics["reach_multiple"], "4.0x")
        self.assertEqual(metrics["followers_at_publish"], 250)

    def test_followers_at_publish_is_recovered_from_the_stored_reach(self):
        self.assertEqual(dev_learn.row_followers_at_publish({"reach_multiple": "4.0x"}, 1000, 999), 250)
        self.assertEqual(
            dev_learn.row_followers_at_publish(
                {"followers_at_publish": "180", "reach_multiple": "4.0x"}, 1000, 999),
            180,
        )
        self.assertEqual(dev_learn.row_followers_at_publish({}, 1000, 250), 250)
        self.assertEqual(dev_learn.row_followers_at_publish({"reach_multiple": "-"}, 1000, 250), 250)
        self.assertEqual(dev_learn.row_followers_at_publish({"reach_multiple": "0.7x"}, 26, 24), 24)

    def test_rate_is_withheld_below_the_view_floor(self):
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

        self.addCleanup(setattr, dev_learn.urllib.request, "urlopen", dev_learn.urllib.request.urlopen)
        dev_learn.urllib.request.urlopen = fake_urlopen
        old_sleep = dev_learn.time.sleep
        dev_learn.time.sleep = lambda _: None
        self.addCleanup(setattr, dev_learn.time, "sleep", old_sleep)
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

        self.addCleanup(setattr, dev_learn.urllib.request, "urlopen", dev_learn.urllib.request.urlopen)
        dev_learn.urllib.request.urlopen = always_429
        old_sleep = dev_learn.time.sleep
        dev_learn.time.sleep = lambda _: None
        self.addCleanup(setattr, dev_learn.time, "sleep", old_sleep)
        with contextlib.redirect_stdout(io.StringIO()):
            data = dev_learn.api_get("/users/me", required=False)
        self.assertIsNone(data)
        self.assertEqual(calls["n"], dev_learn.RATE_LIMIT_RETRIES + 1)

    def test_api_get_reports_an_error_that_has_no_body(self):
        import urllib.error

        def bodyless_429(request, timeout=None):
            raise urllib.error.HTTPError(
                "https://dev.to/api/users/me", 429, "Too Many Requests",
                {"Retry-After": "0"}, None,
            )

        self.addCleanup(setattr, dev_learn.urllib.request, "urlopen", dev_learn.urllib.request.urlopen)
        dev_learn.urllib.request.urlopen = bodyless_429
        old_sleep = dev_learn.time.sleep
        dev_learn.time.sleep = lambda _: None
        self.addCleanup(setattr, dev_learn.time, "sleep", old_sleep)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(io.StringIO()):
            data = dev_learn.api_get("/users/me", required=False)
        self.assertIsNone(data)
        self.assertIn("HTTP 429", buffer.getvalue())

    def test_api_delay_respects_the_per_minute_cap(self):
        self.assertGreaterEqual(dev_learn.API_DELAY, 1.5)

    def test_fetch_reads_views_from_the_article_list_and_backfills_raw_counts(self):
        calls = []

        def fake_api_get(path, params=None, required=True, retries=0):
            calls.append((path, dict(params or {})))
            if path == "/articles/me/published":
                return [
                    {"id": 11, "title": "How I cut costs", "url": "https://dev.to/u/how-i-cut-costs",
                     "page_views_count": 1000, "public_reactions_count": 10, "comments_count": 5},
                    {"id": 12, "title": "Already done", "url": "https://dev.to/u/already-done",
                     "page_views_count": 500, "public_reactions_count": 50, "comments_count": 5},
                ]
            if path == "/users/me":
                return {"followers_count": 250}
            raise AssertionError(f"unexpected path {path}")

        old_api_get = dev_learn.api_get
        old_sleep = dev_learn.time.sleep
        dev_learn.api_get = fake_api_get
        dev_learn.time.sleep = lambda _: None
        self.set_env("DEVTO_API_KEY", "test")
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                dev_learn.fetch(apply=True)
        finally:
            dev_learn.api_get = old_api_get
            dev_learn.time.sleep = old_sleep

        paths = [call[0] for call in calls]
        self.assertEqual(paths.count("/articles/me/published"), 1)
        self.assertEqual(paths.count("/users/me"), 1)
        self.assertNotIn("/analytics/totals", paths)
        self.assertEqual(calls[0][1], {"per_page": 1000})
        text = dev_learn.log_path().read_text(encoding="utf-8")
        self.assertIn("| 1000 | 10 | 5 | 250 | 1.5% | 50.0% | 4.0x |", text)
        self.assertIn("| 500 | 50 | 5 | 250 | 5.0% | 10.0% | 2.0x |", text)
        # The database and the markdown mirror agree.
        with contextlib.closing(dev_learn.connect()) as conn:
            self.assertEqual(len(dev_learn.db_posts(conn)), 2)

    def test_followers_snapshot_is_one_row_per_day_and_report_reads_it(self):
        path = dev_learn.followers_path()
        self.assertEqual(path, dev_learn.log_path().parent / "followers.csv")
        today = dev_learn.datetime.now(dev_learn.timezone.utc).date().isoformat()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            dev_learn.record_followers(250, apply=False)
        self.assertFalse(path.exists())
        self.assertIn("dry-run", out.getvalue())

        path.write_text("date,followers\n2026-01-01,200\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            dev_learn.record_followers(250, apply=True)
            dev_learn.record_followers(260, apply=True)
        self.assertEqual(
            path.read_text(encoding="utf-8").splitlines(),
            ["date,followers", "2026-01-01,200", f"{today},260"],
        )
        self.assertEqual(dev_learn.read_followers(), [("2026-01-01", 200), (today, 260)])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            dev_learn.report()
        self.assertIn("200 on 2026-01-01 -> 260", out.getvalue())
        self.assertIn("(+60)", out.getvalue())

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


class ImportAndEventTests(EnvTestCase):
    def setUp(self):
        super().setUp()
        self.write_formula_config()

    def test_import_articles_dry_run_then_apply(self):
        articles = [
            {"id": 1, "title": "How to automate proposals", "published_at": "2026-01-05T10:00:00Z",
             "tag_list": ["Python", "webdev"], "canonical_url": "https://example.com/post",
             "url": "https://dev.to/u/how-to", "cover_image": None, "series": "cli"},
            {"id": 2, "title": "My 2026 in review", "published_at": "2026-01-06T10:00:00Z",
             "tags": "career, webdev", "canonical_url": "https://dev.to/u/review",
             "url": "https://dev.to/u/review", "cover_image": "https://x/c.png"},
        ]
        old = dev_learn.api_get
        dev_learn.api_get = lambda *a, **k: articles
        self.set_env("DEVTO_API_KEY", "test")
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                dev_learn.import_articles(apply=False, as_json=True)
            data = json.loads(buf.getvalue())
            self.assertEqual((data["would_add"], data["added"]), (2, 0))
            self.assertFalse(dev_learn.log_path().exists())

            with contextlib.redirect_stdout(io.StringIO()):
                dev_learn.import_articles(apply=True, as_json=False)
        finally:
            dev_learn.api_get = old
        rows = dev_learn.parse_log()
        self.assertEqual(len(rows), 2)
        first = rows[0]
        self.assertEqual(first["formula_id"], "#2")
        self.assertEqual(first["tags"], "python, webdev")
        self.assertEqual(first["canonical"], "https://example.com/post")
        self.assertEqual(first["series"], "cli")
        self.assertEqual(rows[1]["canonical"], "-")
        self.assertEqual(rows[1]["cover"], "https://x/c.png")

    def test_log_event_validates_profile_items_and_counts_toward_rubric(self):
        def args(kind, target="", note="", post=""):
            return type("Args", (), {"kind": kind, "target": target, "note": note, "post": post})()

        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                dev_learn.log_event_cmd(args("profile", "not-an-item", "fix"))
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                dev_learn.log_event_cmd(args("profile", "bio", "maybe"))
        with contextlib.redirect_stdout(io.StringIO()):
            dev_learn.log_event_cmd(args("profile", "bio", "fix"))
            dev_learn.log_event_cmd(args("profile", "bio", "skip"))
            dev_learn.log_event_cmd(args("comment", "follow-up", "posted", "Post 1"))
        with contextlib.redirect_stdout(io.StringIO()):
            result = dev_learn.run_audit(apply=True, as_json=True)
        bio = next(item for item in result["rubric"] if item["id"] == "bio")
        self.assertEqual((bio["fixes"], bio["skips"]), (1, 1))

    def test_legacy_log_and_learned_json_weights_migrate_without_losing_state(self):
        # Old 14-column log + a learned weight sitting in the packaged JSON.
        old_header = ("| date | title | formula_id | tags | cover | canonical | series | published | "
                      "engagement_rate | comment_ratio | reach_multiple | human_score | audit_rank | first line |")
        old_sep = "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"
        lines = ["# dev.to post log", "", old_header, old_sep]
        for i in range(1, 4):
            lines.append(f"| 2026-01-0{i} | Post {i} | #1 | ai | - | - | - | yes | 10.0% | 5.0% | 1.0x | 80 | 1 | first |")
        dev_learn.log_path().write_text("\n".join(lines) + "\n", encoding="utf-8")
        formulas = self.read_json(self.skills / "dev-post" / "title-formulas.json")
        formulas["formulas"][0]["weight"] = 1.1
        self.write_json(self.skills / "dev-post" / "title-formulas.json", formulas)

        with contextlib.redirect_stdout(io.StringIO()):
            dev_learn.migrate_cmd()
        rows = dev_learn.parse_log()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["views"], "")  # new column added as blank, old data kept
        doc = self.read_json(dev_learn.weights_path())
        formula = next(f for f in doc["formulas"] if f["id"] == "#1")
        self.assertEqual(formula["weight"], 1.1)
        self.assertFalse(doc["gate_open"])

    def test_cli_init_demo_audit_doctor_round_trip(self):
        env = dict(os.environ)
        env["DEVTO_HOME"] = str(self.root / "cli-home")
        env["DEVTO_SKILLS_DIR"] = str(ROOT / "skills")
        env["PYTHONIOENCODING"] = "cp1252"  # must not crash printing weights
        script = str(ROOT / "skills" / "dev-learn" / "dev-learn.py")
        init = subprocess.run([sys.executable, script, "init", "--demo"],
                              capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(init.returncode, 0, init.stderr)
        self.assertIn("Loaded 13 demo posts", init.stdout)
        self.assertTrue((Path(env["DEVTO_HOME"]) / "log.md").is_file())

        audit = subprocess.run([sys.executable, script, "audit", "--json"],
                               capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(audit.returncode, 0, audit.stderr)
        result = json.loads(audit.stdout)
        promoted = [f for f in result["formulas"] if f["verdict"] == "promote"]
        self.assertEqual([f["id"] for f in promoted], ["#9"])
        doctor = subprocess.run([sys.executable, script, "doctor"],
                                capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(doctor.returncode, 0, doctor.stdout + doctor.stderr)
        self.assertIn("no blocking problems", doctor.stdout)


if __name__ == "__main__":
    unittest.main()
