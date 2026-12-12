"""Synthetic public feeds only. Never read credentials, contact a board, or submit a job."""
from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import discover
import jobs


def opening(id=1, **fields):
    item = dict(title="Process Engineer", company="Plant Works", url=f"https://example.org/job?id={id}",
                location="Halifax, Canada", remote=False, source="local")
    return dict(item, **fields)


class Discovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.campaign = Path(tmp.name)
        self.cfg = {"queries": ["Process Engineer"], "days": 0}

    def run_cli(self, records, *flags, code=0):
        (self.campaign / "search.json").write_text(json.dumps(self.cfg))
        (self.campaign / "alerts.json").write_text(json.dumps(records))
        result = subprocess.run([sys.executable, str(SCRIPTS / "discover.py"), "--input", "alerts.json", *flags],
                                capture_output=True, text=True, cwd=self.campaign, timeout=10)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def test_eligibility_regions_and_spa_job_identifiers(self):
        posting = {"@type": "JobPosting", "applicantLocationRequirements": [
            {"@type": "Country", "name": "United States"},
            {"@type": "AdministrativeArea", "name": "Massachusetts"}],
            "jobLocation": {"address": {"addressLocality": "Boston", "addressCountry": {"name": "US"}}}}
        result = jobs.job_posting([json.dumps(posting)])
        self.assertEqual(result["applicant_locations"], ["United States", "Massachusetts"])
        self.assertEqual(result["locations"], ["Boston, US"])
        root = "https://careers.example/"
        self.assertEqual(self.run_cli([opening(url=root + path) for path in
                                       ("#/job/2", "#/job/3", "#!/job/4", "#apply", "")])["count"], 4)

    def test_title_preference_location_exclusions_and_limit(self):
        self.cfg.update(locations=["Canada", "Ontario"], prefer=["water treatment"], exclude=["unpaid"])
        out = self.run_cli([
            opening(1, title="Technician", description="Work as a Process Engineer here"),
            opening(2, description="Water-Treatment"),
            opening(3, title="Process Engineer, unpaid"),
            opening(4, location="London, UK"),
            opening(5, description="Commission only"),
            opening(6, title="Process Engineering"),
            opening(7),
        ], "--limit", "2")
        self.assertEqual(out["dropped"], dict(exclude=1, location=1, commission_only=1, query=1))
        self.assertEqual(out["available"], 3)
        a, b = out["jobs"]
        self.assertEqual(a["url"], opening(2)["url"])
        self.assertIn("preferred: water treatment", a["reasons"])
        self.assertGreater(a["score"], b["score"])
        self.assertFalse((self.campaign / "applications.csv").exists())

    def test_tracker_and_current_pass_duplicates(self):
        tracker = self.campaign / "applications.csv"
        with tracker.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["id", "status", "company", "role", "url"])
            writer.writerow(["A1", "WAITING", "Plant Works", "Process Engineer", opening(1)["url"]])
        original = tracker.read_bytes()
        rows = [opening(url=opening(1)["url"] + "&utm_campaign=alert"), opening(2),
                opening(url=opening(2)["url"] + "&source=referral"), opening(3)]
        out = self.run_cli({"jobs": rows})
        self.assertEqual(out["count"], 2)
        self.assertEqual(out["dropped"], dict(tracked=1, duplicate=1))
        self.assertTrue(all(j["possible_duplicate"] for j in out["jobs"]))
        self.assertEqual(self.run_cli(rows), out)
        self.assertEqual(tracker.read_bytes(), original)

    def test_remote_and_age(self):
        self.cfg.update(remote=True, days=14, level="entry", where="uk")
        record = opening(remote=True, location="United Kingdom")
        out = self.run_cli([record, dict(record, remote=False), dict(record, location="USA"),
                            dict(record, posted="2015-03-04"), dict(record, title="Senior Process Engineer"),
                            dict(record, remote=None, url="https://example.org/2", snippet="Work from home")])
        self.assertEqual(out["dropped"], dict(remote=1, location=1, age=1, level=1))
        self.assertEqual(out["count"], 2)
        self.assertTrue(any("remote wording, verify terms" in job["reasons"] for job in out["jobs"]))

    def test_unusable_listings_do_not_hide_good_results(self):
        out = self.run_cli([None, {}, opening(company=""), opening(url="javascript:123"),
                            opening(url="https://[bad-url"), opening(remote="false"),
                            opening(url="https://secret@host.test"), opening()])
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["dropped"], {"invalid": 7})

    def test_malformed_input_and_plan_are_errors(self):
        self.assertIn("error", self.run_cli({}, code=2))
        self.assertIn("error", self.run_cli([], "--limit", "0", code=2))
        for changes in (dict(queries=[]), dict(pages=False), dict(boards=["lever:example/../bad"]),
                        dict(sources=["unknown"]), dict(remote="yes"), dict(typo="london")):
            with self.subTest(changes):
                with self.assertRaises(ValueError):
                    discover.plan({**self.cfg, **changes})

    def test_live_stop_before_network(self):
        # Even if the stop guard regresses, an empty source list prevents network calls.
        (self.campaign / "search.json").write_text(json.dumps(dict(self.cfg, sources=[])))
        for state in ("PAUSED by owner", "OFFER Example", "broken"):
            with self.subTest(state):
                (self.campaign / "STATE.md").write_text("STATUS: " + state)
                run = subprocess.run([sys.executable, str(SCRIPTS / "discover.py")], capture_output=True,
                                     text=True, cwd=self.campaign, timeout=10)
                self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
                self.assertIn("cannot start a live search", json.loads(run.stdout)["error"])

    def test_board_and_feed_outage_isolation(self):
        calls = []

        def broken(*args):
            raise OSError("private URL with credentials")

        def board(token, queries):
            calls.append((token, queries))
            return [jobs.job("Process Engineer", "Employer", "Toronto", False, "https://example.org/1",
                             None, "lever", desc="Water treatment")]

        with patch.object(jobs, "load_keys"), patch.dict(jobs.SOURCES, {"down": (broken, "once", ())}), \
                patch.dict(jobs.BOARDS, {"lever": board}), patch.object(jobs, "tracked", return_value=(set(), set())):
            config = discover.plan(dict(self.cfg, sources=["down"], boards=["lever:acme"]))
            rows, fetched, errors, off = discover.live(config)
            self.assertEqual(fetched, {"lever:acme": 1})
            self.assertEqual(errors, [{"source": "down", "error": "OSError"}])
            self.assertEqual(calls, [("acme", self.cfg["queries"])])
            self.assertFalse(off)
            self.assertEqual(discover.shortlist(rows, config, 10)["jobs"][0]["snippet"], "Water treatment")

    def test_api_records_and_selected_boards(self):
        def fake_fetch(url):
            if "greenhouse.io" in url:
                return {"jobs": [{"title": "Design Engineer", "company_name": "Acme", "location": {"name": "UK"},
                                  "absolute_url": "https://example.org/1", "content": "&lt;p&gt;CAD tools&lt;/p&gt;"}]}
            if "jobicy.com" in url:
                return {"jobs": [{"jobTitle": "Design Engineer", "companyName": "Bailey", "jobGeo": "UK",
                                  "url": "https://example.org/2", "jobDescription": "<p>Example</p>"}]}
            raise AssertionError("unexpected provider")

        with patch.object(jobs, "load_keys"), patch.object(jobs, "fetch", side_effect=fake_fetch), \
                patch.object(jobs, "tracked", return_value=(set(), set())):
            cfg = discover.plan(dict(queries=["design engineer"], where="uk", prefer=["CAD"],
                                     sources=["jobicy"], boards=["greenhouse:acme"]))
            rows, counts, errors, _ = discover.live(cfg)
            self.assertFalse(errors)
            self.assertEqual(counts, {"greenhouse:acme": 1, "jobicy": 1})
            ranked = discover.shortlist(rows, cfg, 10)
            self.assertEqual([j["snippet"] for j in ranked["jobs"]], ["CAD tools", "Example"])

    def test_all_sources_failed_cli(self):
        config = self.campaign / "search.json"
        config.write_text(json.dumps(dict(self.cfg, sources=["jobicy"])))
        stream = io.StringIO()
        with patch.object(jobs, "load_keys"), patch.object(jobs, "fetch", side_effect=TimeoutError), \
                patch.object(jobs, "tracked", return_value=(set(), set())), \
                patch.object(discover.track, "read_rows", return_value=[]), \
                patch.object(discover.track, "campaign_status", return_value="APPLYING"), \
                patch.object(sys, "argv", ["discover.py", "--config", str(config)]), \
                redirect_stdout(stream), self.assertRaises(SystemExit) as exc:
            discover.main()
        self.assertEqual(exc.exception.code, 1)
        self.assertEqual(json.loads(stream.getvalue())["errors"], [{"source": "jobicy", "error": "TimeoutError"}])

    def test_selected_sources_fan_out_without_duplicate_queries(self):
        def paged(query, config, page):
            return [query] if page <= 2 else []

        def once():
            return ["single"]

        sources = {"paged": (paged, "page", ()), "feed": (once, "once", ())}
        with patch.object(jobs, "load_keys"), patch.dict(jobs.SOURCES, sources):
            cfg = discover.plan(dict(queries=["Nurse", "RN", "RN"], sources=["paged", "feed"], pages=4))
            rows, counts, errors, off = discover.live(cfg)
            self.assertEqual(rows, ["Nurse", "Nurse", "RN", "RN", "single"])
            self.assertEqual(counts, {"paged": 4, "feed": 1})
            self.assertFalse(errors or off)


if __name__ == "__main__":
    unittest.main()
