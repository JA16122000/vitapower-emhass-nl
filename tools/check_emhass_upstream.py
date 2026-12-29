"""Exercise the VitaPower planner against the official EMHASS release container."""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path


def stable_version(value):
    value = value.removeprefix("v")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise argparse.ArgumentTypeError("Verwacht een stabiele EMHASS-versie, bijvoorbeeld 0.19.0")
    return value


def test_states(now, planner):
    day = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    start = int(day.timestamp())
    end = int((day + timedelta(days=2)).timestamp())
    prices = []
    tariffs = (0.12, 0.27, 0.48)
    for t in range(start, end, planner.STEP):
        band = ((t - start) // (4 * planner.STEP)) % len(tariffs)
        prices.append({"start": planner.iso(t), "end": planner.iso(t + planner.STEP), "price": tariffs[band]})
    return {
        "/api/states/sensor.solcast_proef": {
            "state": "1", "attributes": {"detailedForecast": [
                {"period_start": planner.iso(t), "pv_estimate": 0.15 if 9 <= (t // 3600) % 24 < 15 else 0}
                for t in range(start, end, 1800)]}},
        "/api/config": {"time_zone": "UTC", "currency": "EUR"},
        "/api/states/input_text.vp_plan_session": {"state": planner.iso(now - 10)},
        "/api/states/input_boolean.vp_control_enabled": {"state": "off"},
        "/api/states/input_select.vp_strategy": {"state": "Prijsbanden"},
        "/api/states/input_number.vp_avondbuffer_kwh": {"state": "0.5"},
        "/api/states/input_select.vp_price_source": {"state": "Proef"},
        "/api/states/sensor.vp_soc": {"state": "50", "attributes": {"source_reported_ts": now}},
        "/api/states/sensor.vp_prices": {
            "state": str(len(prices)), "last_updated": planner.iso(now - 2),
            "attributes": {"source": "Proef", "status": "ok", "interval_minutes": 15, "slots": prices},
        },
    }


class ReadOnlyHomeAssistant(BaseHTTPRequestHandler):
    """Only the listed synthetic readings exist. No services or writable endpoints."""

    def do_GET(self):
        if self.path not in self.server.states:
            self.send_error(404)
            return
        body = json.dumps(self.server.states[self.path]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def wait_for_server(process):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"EMHASS stopte bij het starten (code {process.returncode})")
        try:
            with socket.create_connection(("127.0.0.1", 5000), timeout=1):
                return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError("EMHASS kwam niet binnen twee minuten beschikbaar")


def check_partial_quarters(service, planner):
    """Compare actual HTTP solves to a five-minute reference for the same energy horizon."""
    model = dict(capacity_wh=8000, charge_w=2000, discharge_w=2200, grid_w=5635,
                 soc_min=10, soc_max=95, charge_efficiency=.92, discharge_efficiency=.92)
    cases = [
        ("goedkoop laden", [.10, .6, .5, .4], [500, 1500, 1500, 1500], [0]*4, 10),
        ("duur ontladen", [.9, .3, .2, .4], [1800, 500, 500, 500], [0]*4, 20),
        ("zonnestroom", [.3, .6, .5, .4], [500, 1500, 1500, 1500], [3500, 0, 0, 0], 10),
        ("negatief tarief", [-.2, .6, .5, .4], [500, 1500, 1500, 1500], [0]*4, 94),
        ("nabij ondergrens", [.9, .4, .3, .2], [1800, 500, 500, 500], [0]*4, 10.8),
        ("nabij bovengrens", [.05, .6, .5, .4], [500, 1500, 1500, 1500], [0]*4, 94.6),
    ]
    for label, prices, loads, solar, soc in cases:
        # The MPC HTTP wrapper requires at least five timesteps. A final
        # zero-load row changes neither this comparison's demand nor tariffs.
        prices, loads, solar = prices + [prices[-1]], loads + [0], solar + [0]
        started = time.time()
        first = int(started // planner.STEP) * planner.STEP
        rows = [dict(t=first+i*900, price=p, sell=.04, load_w=loads[i], pv_w=solar[i],
                     cooking_w=0, band="high") for i, p in enumerate(prices)]
        partial = planner.solve_body(rows, model, soc, True, first_step_fraction=1/3)
        partial["lp_solver_mip_rel_gap"] = 0  # Compare optima, not allowed relative MIP gaps.
        response = service.request("/api/v1/dry-run/" + planner.ACTION, partial, timeout=45)
        validated = planner.validate(response, rows, partial, started, time.time(), True,
                                     physical_model=model, first_step_fraction=1/3)
        reference = planner.solve_body(rows, model, soc, True)
        # Undo the adapter's virtual power normalization: use the original
        # full-step power constraints on real five-minute reference steps.
        reference["battery_availability"] = [a/model["charge_efficiency"] for a in reference["battery_availability"]]
        reference["battery_discharge_power_max"] *= model["charge_efficiency"]
        for key in ("load_power_forecast", "pv_power_forecast", "maximum_power_from_grid", "maximum_power_to_grid",
                    "load_cost_forecast", "prod_price_forecast", "battery_availability",
                    "battery_discharge_availability", "weight_battery_discharge"):
            reference[key] = [value for i, value in enumerate(reference[key]) for _ in range(1 if i == 0 else 3)]
        reference.update(prediction_horizon=1+3*(len(rows)-1), optimization_time_step=5, lp_solver_mip_rel_gap=0)
        expected = service.request("/api/v1/dry-run/" + planner.ACTION, reference, timeout=45)
        if expected.get("status") != "ok" or len(expected.get("plan") or []) != reference["prediction_horizon"]:
            raise RuntimeError("De vijfminutenreferentie mislukte: " + label)
        actual_rows, expected_rows = response["plan"], expected["plan"]
        def cost(items, hours):
            return sum((max(0, r["P_grid"]) * r["unit_load_cost"]
                        + min(0, r["P_grid"]) * r["unit_prod_price"]) * hours / 1000 for r in items)
        checks = [
            abs(actual_rows[0]["P_batt"]*3-expected_rows[0]["P_batt"]) <= 1,
            abs(actual_rows[0]["SOC_opt"]-expected_rows[0]["SOC_opt"]) <= .00001,
            abs(actual_rows[-1]["SOC_opt"]-expected_rows[-1]["SOC_opt"]) <= .00001,
            abs(cost(actual_rows, .25)-cost(expected_rows, 1/12)) <= .00001,
            -model["discharge_w"] <= validated["slots"][0]["power_w"] <= model["charge_w"],
        ]
        if not all(checks):
            raise RuntimeError("De resterende vijf minuten wijken af van de echte referentie: " + label)
    print("Resterend kwartier: zes HTTP-dry-runs stemmen overeen met een echte vijfminutenreferentie.")


def check_service(expected):
    # This path contains just the read-only production planner mounted by the outer process.
    sys.path.insert(0, "/vitapower")
    import emhass_plan as planner

    installed = version("emhass")
    if installed != expected:
        raise RuntimeError(f"Container gebruikt EMHASS {installed}, verwacht {expected}")
    with tempfile.TemporaryDirectory() as work, ThreadingHTTPServer(("127.0.0.1", 0), ReadOnlyHomeAssistant) as ha:
        work = Path(work)
        ha_url = f"http://127.0.0.1:{ha.server_port}"
        ha.states = test_states(time.time(), planner)
        token = secrets.token_urlsafe(32)
        server_conf = work / "emhass.json"
        server_conf.write_text(json.dumps({
            "optimization_time_step": 15, "use_websocket": False, "logging_level": "WARNING",
            # Deliberately incompatible defaults must be overridden by this
            # adapter's explicit linear model, without altering saved settings.
            "costfun": "self-consumption", "set_battery_dynamic": True,
            "set_battery_first_priority": True, "set_total_pv_sell": True,
            "compute_curtailment": True, "set_use_adjusted_pv": True, "battery_stress_cost": 2,
            "battery_soc_deficit_cost": 3, "battery_soc_surplus_cost": 4,
            "capacity_cost_per_kw": 5, "battery_charge_power_derating": [[.4, .1]]}))
        local = work / "vitapower.json"
        local.write_text(json.dumps({
            "ha_url": ha_url, "ha_token": "synthetic-home-assistant", "emhass_token": token,
            "emhass_url": "http://127.0.0.1:5000", "model": {
                "installation_profile": "plug_4", "capacity_wh": 4000, "charge_w": 800,
                "discharge_w": 800, "grid_w": 4000, "soc_min": 10, "soc_max": 95,
                "charge_efficiency": 0.95, "discharge_efficiency": 0.95},
            "load": {"mode": "hourly_profile", "hourly_w": [400] * 24},
            "pv": {"mode": "solcast", "entities": ["sensor.solcast_proef"]}, "export_price": {"mode": "fixed", "eur_kwh": 0.04},
        }))
        thread = threading.Thread(target=ha.serve_forever, daemon=True)
        thread.start()
        try:
            env = dict(os.environ, DATA_PATH=str(work), CONFIG_PATH=str(server_conf), TIME_ZONE="UTC",
                       EMHASS_API_TOKEN=token, EMHASS_URL=ha_url + "/", EMHASS_KEY="synthetic-home-assistant")
            with subprocess.Popen([sys.executable, "-m", "uvicorn", "emhass.web_server:app",
                                   "--host", "127.0.0.1", "--port", "5000"], env=env) as process:
                try:
                    wait_for_server(process)
                    # The production planner rejects a solve crossing a quarter boundary.
                    remaining = planner.STEP - time.time() % planner.STEP
                    if remaining < 50:
                        time.sleep(remaining + 0.2)
                    ha.states = test_states(time.time(), planner)
                    answer = planner.run(local)
                    if not answer["valid"] or not answer["slots"]:
                        raise RuntimeError("De planner accepteerde geen bruikbaar kwartierplan")
                    slots = answer["slots"]
                    if not (any(s["band"] == "low" and s["power_w"] > 1 for s in slots)
                            and any(s["band"] == "high" and s["power_w"] < -1 for s in slots)):
                        raise RuntimeError("De voordelige en dure testuren leverden geen laad- en ontlaadplan op")
                    # Deliberately label the valley "middle" between two peaks. The old band controller cannot refill here.
                    started = time.time()
                    first = int(started // planner.STEP) * planner.STEP
                    rates = [1.2] * 2 + [0.18] * 4 + [0.85] * 8
                    rows = [dict(t=first + i * planner.STEP, price=rate, sell=0.04, load_w=800, pv_w=0,
                                 cooking_w=0, band="middle" if rate == 0.18 else "high") for i, rate in enumerate(rates)]
                    config = json.loads(local.read_text())
                    body = planner.solve_body(rows, config["model"], 25, lookahead=True)
                    service = planner.Client(config["emhass_url"], token, "EMHASS")
                    result = service.request("/api/v1/dry-run/" + planner.ACTION, body, timeout=45)
                    profile = planner.validate(result, rows, body, started, time.time(), lookahead=True, physical_model=config["model"])["slots"]
                    if not (any(s["power_w"] < 0 for s in profile[:2]) and any(s["power_w"] > 0 for s in profile[2:6])
                            and any(s["power_w"] < 0 for s in profile[6:])):
                        raise RuntimeError("Het tussenkwartier leverde geen herlading tussen twee ontlaadpieken op")
                    check_partial_quarters(service, planner)
                    print(f"EMHASS {installed}: {len(answer['slots'])} kwartieren door de VitaPower-planner goedgekeurd.")
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
        finally:
            ha.shutdown()
            thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", type=stable_version)
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        check_service(args.version)
        return
    script = Path(__file__).resolve()
    planner = script.parents[1] / "planner" / "emhass_plan.py"
    subprocess.run([
        "docker", "run", "--rm", "--pull=always", "--network=none", "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--mount", f"type=bind,src={script},dst=/vitapower/check.py,readonly",
        "--mount", f"type=bind,src={planner},dst=/vitapower/emhass_plan.py,readonly",
        "--mount", f"type=bind,src={planner.with_name('appliance_forecast.py')},dst=/vitapower/appliance_forecast.py,readonly",
        "--mount", f"type=bind,src={planner.with_name('plan_shadow.py')},dst=/vitapower/plan_shadow.py,readonly",
        "--mount", f"type=bind,src={planner.with_name('resume_shadow.py')},dst=/vitapower/resume_shadow.py,readonly",
        "--mount", f"type=bind,src={planner.with_name('queue_shadow.py')},dst=/vitapower/queue_shadow.py,readonly",
        "--entrypoint", "/app/.venv/bin/python", f"ghcr.io/davidusb-geek/emhass:v{args.version}",
        "/vitapower/check.py", args.version, "--inside",
    ], check=True)


if __name__ == "__main__":
    main()
