"""A local results viewer for the DEX lab: `.venv/bin/python app.py`, then open http://127.0.0.1:8765.

- `/` lists every scenario in data/scenarios with its summary numbers, and has a form to run the simulator.
- `/scenario/<name>` shows one scenario: its summary, config, the first 200 transactions and a chart of the pool price
  over slots, with a mark where each fill landed.
- The Run form runs the CLI (`python -m dexlab run ... --prices-out ...`) into a temporary folder and shows that run the
  same way, at `/run/<n>`.

The viewer computes nothing itself: every number comes from the files the simulator wrote. It shows results only; the
execution analyzer (cost breakdown, depth, slot timeline) is a later milestone. Standard library only, and it serves
one HTML page (dexlab/viewer/index.html) with the page's data embedded as JSON.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote

from dexlab.amm import FEE_TIERS_BPS
from dexlab.sim import POOL_TYPES

ROOT = Path(__file__).resolve().parent
SCENARIOS = ROOT / "data" / "scenarios"
PAGE = ROOT / "dexlab" / "viewer" / "index.html"
FILLS_SHOWN = 200
LIMITS = {"seed": (0, 2**63 - 1), "slots": (1, 2_000), "traders": (1, 200)}


def read_run(folder: Path, name: str, config: dict[str, object]) -> dict[str, object]:
    """Everything a run page shows, read from the files the CLI wrote in `folder`."""
    rows = list(csv.DictReader(io.StringIO((folder / "fills.csv").read_text())))
    prices = [line.split(",") for line in (folder / "prices.csv").read_text().splitlines()[1:]]
    return {
        "view": "run",
        "name": name,
        "config": config,
        "summary": json.loads((folder / "summary.json").read_text()),
        "fills": rows[:FILLS_SHOWN],
        "fills_total": len(rows),
        "fill_slots": [int(r["landing_slot"]) for r in rows if r["status"] == "filled"],
        "prices": [[int(slot), price] for slot, price in prices],
    }


def scenario_names() -> list[str]:
    return sorted(p.name for p in SCENARIOS.iterdir() if (p / "summary.json").is_file())


def home_data() -> dict[str, object]:
    rows = []
    for name in scenario_names():
        s = json.loads((SCENARIOS / name / "summary.json").read_text())
        by = s["by_status"]
        rows.append(
            {
                "name": name,
                "transactions": s["transactions"],
                "filled": by.get("filled", 0),
                "failed_min_out": by.get("failed_min_out", 0),
                "expired": by.get("expired", 0),
                "mean_shortfall_bps_landed": s["mean_shortfall_bps_landed"],
                "mean_shortfall_bps_filled": s["mean_shortfall_bps_filled"],
            }
        )
    return {"view": "home", "scenarios": rows, "pool_types": list(POOL_TYPES), "fee_tiers": list(FEE_TIERS_BPS)}


JS_SAFE_INT = 2**53 - 1


def exact_for_js(value: object) -> object:
    """Integers JavaScript can't hold exactly (above 2**53, like k) become strings of their digits, so the page shows
    the simulator's exact value rather than a rounded float."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and abs(value) > JS_SAFE_INT:
        return str(value)
    if isinstance(value, dict):
        return {k: exact_for_js(v) for k, v in value.items()}
    if isinstance(value, list):
        return [exact_for_js(v) for v in value]
    return value


def render(data: dict[str, object]) -> bytes:
    """The page with its data embedded. `</` is escaped so no value can close the script tag."""
    payload = json.dumps(exact_for_js(data)).replace("</", "<\\/")
    return PAGE.read_text().replace("__PAGE_DATA__", payload).encode()


def parse_run_form(body: str) -> dict[str, object]:
    """Validate the Run form. Raises ValueError with a message for the page."""
    form = {k: v[0] for k, v in parse_qs(body).items()}
    params: dict[str, object] = {}
    for key, (lo, hi) in LIMITS.items():
        try:
            value = int(form.get(key, ""))
        except ValueError:
            raise ValueError(f"{key} must be a whole number") from None
        if not lo <= value <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        params[key] = value
    if form.get("pool") not in POOL_TYPES:
        raise ValueError(f"pool must be one of {', '.join(POOL_TYPES)}")
    params["pool"] = form["pool"]
    try:
        params["fee_bps"] = int(form.get("fee_bps", ""))
    except ValueError:
        raise ValueError("fee_bps must be a whole number") from None
    if params["fee_bps"] not in FEE_TIERS_BPS:
        raise ValueError(f"fee_bps must be one of {', '.join(map(str, FEE_TIERS_BPS))}")
    return params


def run_cli(params: dict[str, object], folder: Path) -> None:
    """Run the simulator's own CLI into `folder`: fills.csv, prices.csv and summary.json."""
    cmd = [
        sys.executable, "-m", "dexlab", "run",
        "--seed", str(params["seed"]), "--slots", str(params["slots"]), "--traders", str(params["traders"]),
        "--pool", str(params["pool"]), "--fee-bps", str(params["fee_bps"]),
        "--out", str(folder / "fills.csv"), "--prices-out", str(folder / "prices.csv"),
    ]  # fmt: skip
    done = subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True, text=True, timeout=300)
    (folder / "summary.json").write_text(done.stdout)


class Viewer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int]) -> None:
        super().__init__(address, Handler)
        self.runs_dir = Path(tempfile.mkdtemp(prefix="dexlab-viewer-"))
        self.runs: dict[int, dict[str, object]] = {}
        self.lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server: Viewer

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base class's name
        pass  # keep the terminal quiet

    def send_page(self, status: int, data: dict[str, object]) -> None:
        body = render(data)
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def not_found(self) -> None:
        self.send_page(404, {"view": "error", "message": f"Nothing at {self.path}"})

    def do_GET(self) -> None:  # noqa: N802 - the base class's name
        path = unquote(self.path.split("?", 1)[0])
        if path == "/":
            self.send_page(200, home_data())
        elif path.startswith("/scenario/"):
            name = path.removeprefix("/scenario/")
            if name not in scenario_names():
                return self.not_found()
            config = json.loads((SCENARIOS / name / "config.json").read_text())
            self.send_page(200, read_run(SCENARIOS / name, name, config))
        elif path.startswith("/run/") and path.removeprefix("/run/").isdigit():
            run = self.server.runs.get(int(path.removeprefix("/run/")))
            if run is None:
                return self.not_found()
            self.send_page(200, run)
        else:
            self.not_found()

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/run":
            return self.not_found()
        body = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
        try:
            params = parse_run_form(body)
        except ValueError as err:
            return self.send_page(400, {"view": "error", "message": str(err)})
        with self.server.lock:
            run_id = len(self.server.runs) + 1
            folder = self.server.runs_dir / str(run_id)
            folder.mkdir()
            try:
                run_cli(params, folder)
            except (subprocess.SubprocessError, OSError) as err:
                return self.send_page(500, {"view": "error", "message": f"The run failed: {err}"})
            name = f"run {run_id}: seed {params['seed']}, {params['slots']} slots, {params['traders']} traders"
            self.server.runs[run_id] = read_run(folder, name, params)
        self.send_response(303)
        self.send_header("Location", f"/run/{run_id}")
        self.send_header("Content-Length", "0")
        self.end_headers()


def make_server(host: str = "127.0.0.1", port: int = 8765) -> Viewer:
    return Viewer((host, port))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765, help="0 picks a free port")
    args = parser.parse_args(argv)
    server = make_server(args.host, args.port)
    host, port = server.server_address[:2]
    print(f"DEX lab viewer on http://{host}:{port}/  (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
