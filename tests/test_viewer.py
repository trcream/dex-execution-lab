"""The results viewer (app.py): it starts, serves the home and scenario pages with the files' numbers, and its Run form
gives exactly the CLI's summary."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import app

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "data" / "scenarios"


def page_data(html: str) -> dict:
    """The JSON the server embedded in the page."""
    match = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
    assert match is not None
    return json.loads(match.group(1).replace("<\\/", "</"))


class Viewer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = app.make_server("127.0.0.1", 0)  # port 0: any free port
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def get(self, path: str) -> tuple[int, str]:
        try:
            with urllib.request.urlopen(self.base + path, timeout=30) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode()

    def post_run(self, **form: object) -> tuple[int, str, str]:
        data = urllib.parse.urlencode(form).encode()
        try:
            with urllib.request.urlopen(self.base + "/run", data=data, timeout=300) as resp:  # follows the 303
                return resp.status, resp.url, resp.read().decode()
        except urllib.error.HTTPError as err:
            return err.code, "", err.read().decode()

    def test_the_home_page_lists_every_scenario_with_its_numbers(self) -> None:
        status, html = self.get("/")
        self.assertEqual(status, 200)
        rows = {r["name"]: r for r in page_data(html)["scenarios"]}
        names = sorted(p.name for p in SCENARIOS.iterdir() if p.is_dir())
        self.assertEqual(sorted(rows), names)
        for name in names:
            s = json.loads((SCENARIOS / name / "summary.json").read_text())
            row = rows[name]
            self.assertEqual(row["transactions"], s["transactions"])
            self.assertEqual(row["filled"], s["by_status"].get("filled", 0))
            self.assertEqual(row["failed_min_out"], s["by_status"].get("failed_min_out", 0))
            self.assertEqual(row["expired"], s["by_status"].get("expired", 0))
            self.assertEqual(row["mean_shortfall_bps_landed"], s["mean_shortfall_bps_landed"])
        self.assertIn('method: "post", action: "/run"', html)  # the page script builds the Run form

    def test_a_scenario_page_shows_its_summary_fills_and_prices(self) -> None:
        status, html = self.get("/scenario/volatile")
        self.assertEqual(status, 200)
        data = page_data(html)
        folder = SCENARIOS / "volatile"
        summary = json.loads((folder / "summary.json").read_text())
        self.assertEqual(data["summary"], app.exact_for_js(summary))
        self.assertEqual(data["config"], app.exact_for_js(json.loads((folder / "config.json").read_text())))
        # k is far above 2**53: it reaches the page as its exact digits, not a rounded float.
        self.assertGreater(summary["k_end"], 2**53)
        self.assertEqual(data["summary"]["k_end"], str(summary["k_end"]))
        self.assertEqual(len(data["fills"]), 200)
        self.assertEqual(data["fills"][0]["tx_id"], "0")
        price_lines = (folder / "prices.csv").read_text().splitlines()[1:]
        self.assertEqual([f"{s},{p}" for s, p in data["prices"]], price_lines)
        self.assertEqual(len(data["fill_slots"]), data["summary"]["by_status"]["filled"])
        self.assertEqual(self.get("/scenario/no_such_scenario")[0], 404)
        self.assertEqual(self.get("/scenario/..%2F..%2Fapp.py")[0], 404)
        self.assertEqual(self.get("/run/999")[0], 404)

    def test_the_run_form_gives_the_same_summary_as_the_cli(self) -> None:
        status, url, html = self.post_run(seed=12, slots=80, traders=10, pool="concentrated", fee_bps=5)
        self.assertEqual(status, 200)
        self.assertRegex(url, r"/run/\d+$")
        data = page_data(html)
        with tempfile.TemporaryDirectory() as tmp:
            cmd = [sys.executable, "-m", "dexlab", "run", "--seed", "12", "--slots", "80", "--traders", "10",
                   "--pool", "concentrated", "--fee-bps", "5", "--out", str(Path(tmp) / "f.csv")]
            cli = json.loads(subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True, text=True).stdout)
        self.assertEqual(data["summary"], app.exact_for_js(cli))
        self.assertEqual(len(data["prices"]), 80)
        self.assertEqual(self.get(urllib.parse.urlparse(url).path)[0], 200)  # the run stays viewable

    def test_bad_run_settings_are_refused_with_a_message(self) -> None:
        for form in (
            {"seed": 1, "slots": 0, "traders": 5, "pool": "concentrated", "fee_bps": 30},
            {"seed": 1, "slots": 10, "traders": 5, "pool": "order_book", "fee_bps": 30},
            {"seed": 1, "slots": 10, "traders": 5, "pool": "concentrated", "fee_bps": 7},
            {"seed": "x", "slots": 10, "traders": 5, "pool": "concentrated", "fee_bps": 30},
        ):
            status, _, html = self.post_run(**form)
            self.assertEqual(status, 400, form)
            self.assertEqual(page_data(html)["view"], "error")


class StartsFromTheCommandLine(unittest.TestCase):
    def test_python_app_py_serves_the_home_page(self) -> None:
        proc = subprocess.Popen([sys.executable, "app.py", "--port", "0"], cwd=ROOT, stdout=subprocess.PIPE, text=True)
        try:
            assert proc.stdout is not None
            line = proc.stdout.readline()
            match = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
            self.assertIsNotNone(match, line)
            with urllib.request.urlopen(f"http://127.0.0.1:{match.group(1)}/", timeout=30) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("DEX lab results", resp.read().decode())
        finally:
            proc.terminate()
            proc.wait(timeout=10)

    def test_the_page_has_no_external_resources(self) -> None:
        html = (ROOT / "dexlab" / "viewer" / "index.html").read_text()
        self.assertIsNone(re.search(r"""(src|href)\s*=\s*["']https?://""", html))
        self.assertNotIn("@import", html)


if __name__ == "__main__":
    unittest.main()
