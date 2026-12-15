"""data/ is exactly what scripts/make_data.py writes: every file regenerates byte for byte, and the CLI replays each one."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SCENARIOS = DATA / "scenarios"


def files_under(folder: Path) -> set[Path]:
    return {p.relative_to(folder) for p in folder.rglob("*") if p.is_file()}


class GeneratedData(unittest.TestCase):
    def test_every_scenario_file_regenerates_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(
                [sys.executable, "scripts/make_data.py", "--out-dir", tmp], cwd=ROOT, check=True, capture_output=True
            )
            fresh = files_under(Path(tmp))
            self.assertEqual(fresh, files_under(SCENARIOS))  # no file missing, none left over
            self.assertEqual(len(fresh), 24)
            for rel in sorted(fresh):
                self.assertEqual((Path(tmp) / rel).read_bytes(), (SCENARIOS / rel).read_bytes(), rel)

    def test_the_cli_replays_each_scenario_from_its_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for folder in sorted(p for p in SCENARIOS.iterdir() if p.is_dir()):
                out = Path(tmp) / f"{folder.name}.csv"
                prices = Path(tmp) / f"{folder.name}_prices.csv"
                cmd = [sys.executable, "-m", "dexlab", "run", "--config", str(folder / "config.json"), "--out", str(out),
                       "--prices-out", str(prices)]
                done = subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True)
                self.assertEqual(prices.read_bytes(), (folder / "prices.csv").read_bytes(), folder.name)
                self.assertEqual(out.read_bytes(), (folder / "fills.csv").read_bytes(), folder.name)
                self.assertEqual(done.stdout, (folder / "summary.json").read_bytes(), folder.name)

    def test_data_stays_under_50_mb(self) -> None:
        total = sum(p.stat().st_size for p in DATA.rglob("*") if p.is_file())
        self.assertLess(total, 50 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
