r"""
Race Engineer - extract ONE F1 session (or a whole season) into a compact JSON file
that the stand-alone HTML app can load. Run it on your PC (FastF1 is blocked from the cloud).

Usage (Windows PowerShell, from the project folder):
    .\extract_session.bat --list 2026                  # list the events of a season
    .\extract_session.bat 2026 "Abu Dhabi" R           # one session
    .\extract_session.bat 2026 "Abu Dhabi" all         # every session of one weekend
    .\extract_session.bat --season 2026                # every session of the season (long; waits on the
                                                       # FastF1 limit of 500 calls/h; re-does files older than v2)
    .\extract_session.bat --index                      # rebuild index.json (home screen summaries) only
Session codes: FP1 FP2 FP3 SQ (sprint quali) S (sprint) Q (quali) R (race)

Output: data/sessions/<year>_<event>_<session>.json  + data/sessions/index.json

What is MEASURED vs DERIVED (also written in the JSON, key "notes"):
[MEASURED] laps, sector times, speed traps, positions, compounds, tyre age, pit in/out times,
           X/Y car positions (~4 Hz, resampled here to POS_HZ), weather (1/min),
           race control messages, track status (flags, SC, VSC), team radio clip links.
[MEASURED, if published] stationary pit time from the live timing stream "PitStopSeries".
[DERIVED]  pit lane time = pit out - pit in (FastF1 timestamps).
"""
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import fastf1

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "sessions"
CACHE = ROOT / "data" / "cache"
VERSION = 2
TELEMETRY_CODES = {"R", "S", "Q", "SQ"}   # telemetry stored only for these sessions (file size)
TRANSCRIPTS = Path(__file__).resolve().parent.parent / "data" / "radio_transcripts.json"
POS_HZ = 2                      # stored position rate (Hz). 2 Hz keeps a race around 5 MB
MAX_GAP_S = 3.0                 # no interpolation across holes longer than this
LIVE = "https://livetiming.formula1.com"

SESSION_CODES = {
    "Practice 1": "FP1", "Practice 2": "FP2", "Practice 3": "FP3",
    "Sprint Qualifying": "SQ", "Sprint Shootout": "SQ", "Sprint": "S",
    "Qualifying": "Q", "Race": "R",
}


# ---------------------------------------------------------------- small helpers
def slug(text):
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")


def sec(v, nd=3):
    """Timedelta / number -> seconds (float) or None."""
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return None
    if isinstance(v, pd.Timedelta):
        return round(v.total_seconds(), nd)
    try:
        return round(float(v), nd)
    except (TypeError, ValueError):
        return None


def num(v, nd=1):
    if v is None or pd.isna(v):
        return None
    return round(float(v), nd)


def txt(v):
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return None
    return str(v)


def utc_to_session(utc, t0):
    """UTC timestamp (string or datetime) -> seconds since FastF1 session time zero."""
    if utc is None or t0 is None:
        return None
    ts = pd.to_datetime(utc, utc=True, errors="coerce")
    if pd.isna(ts):
        return None
    return round((ts.tz_localize(None) - pd.Timestamp(t0)).total_seconds(), 2)


def team_color(session, team):
    try:
        from fastf1 import plotting
        c = plotting.get_team_color(team, session=session)
        return c if c.startswith("#") else "#" + c
    except Exception:
        return "#888888"


# ------------------------------------------------------------ live timing raw
def fetch_stream(session, topic):
    """Raw live timing stream (list of (stream_time_s, dict)). Empty list if unavailable."""
    path = getattr(session, "api_path", None)
    if not path:
        return []
    if not path.startswith("/static"):
        path = "/static/" + path.lstrip("/")
    url = f"{LIVE}{path}{topic}.jsonStream"
    try:
        try:
            from fastf1.req import Cache
            r = Cache.requests_get(url)
        except Exception:
            import requests
            r = requests.get(url, timeout=30)
        if r.status_code != 200:
            return []
        text = r.content.decode("utf-8-sig", errors="replace")
    except Exception:
        return []
    out = []
    for line in text.splitlines():
        i = line.find("{")
        if i < 0:
            continue
        try:
            out.append((line[:i].strip(), json.loads(line[i:])))
        except json.JSONDecodeError:
            continue
    return out


def walk(obj):
    """Yield every dict nested anywhere in obj."""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v)


def pit_stream(session):
    """Stationary times (and pit lane times) published by the live timing, keyed (num, lap)."""
    found = {}
    for topic in ("PitStopSeries", "PitLaneTimeCollection"):
        for _, payload in fetch_stream(session, topic):
            for d in walk(payload):
                n = d.get("RacingNumber")
                lap = d.get("Lap")
                if n is None or lap is None:
                    continue
                try:
                    key = (str(n), int(lap))
                except ValueError:
                    continue
                rec = found.setdefault(key, {})
                if d.get("PitStopTime") not in (None, ""):
                    rec["stationary"] = sec(d["PitStopTime"], 2)
                lane = d.get("PitLaneTime") or d.get("Duration")
                if lane not in (None, ""):
                    rec["lane_live"] = sec(lane, 2)
    return found


def local_offset(session):
    """Track local time - UTC, from the FastF1 schedule (radio file names use local time)."""
    ev = session.event
    for i in range(1, 6):
        if ev.get(f"Session{i}") == session.name:
            d = ev.get(f"Session{i}Date")
            if d is not None and pd.notna(d) and d.utcoffset() is not None:
                return d.utcoffset()
    return None


def team_radio(session, t0):
    """Clip time = recording time read in the file name (local time). The stream's Utc field is
    the publication time, sometimes minutes later, so it is kept only as a fallback."""
    off = local_offset(session)
    clips = []
    path = getattr(session, "api_path", "") or ""
    if path and not path.startswith("/static"):
        path = "/static/" + path.lstrip("/")
    for _, payload in fetch_stream(session, "TeamRadio"):
        for d in walk(payload):
            if "Path" in d and "RacingNumber" in d:
                t = None
                m = re.search(r"_(\d{8}_\d{6})\.", d["Path"])
                if m and off is not None and t0 is not None:
                    rec = pd.to_datetime(m.group(1), format="%Y%m%d_%H%M%S") - off
                    t = round((rec - pd.Timestamp(t0)).total_seconds(), 1)
                clips.append({"t": t if t is not None else utc_to_session(d.get("Utc"), t0),
                              "t_pub": utc_to_session(d.get("Utc"), t0),
                              "num": str(d["RacingNumber"]),
                              "url": f"{LIVE}{path}{d['Path']}"})
    uniq = {(c["num"], c["url"]): c for c in clips}
    return sorted(uniq.values(), key=lambda c: (c["t"] is None, c["t"] or 0))


# ------------------------------------------------------------- session blocks
def block_drivers(session):
    res = session.results
    out = []
    for _, r in res.iterrows():
        out.append({
            "num": str(r["DriverNumber"]), "abbr": txt(r["Abbreviation"]),
            "name": txt(r.get("FullName")), "team": txt(r["TeamName"]),
            "color": team_color(session, r["TeamName"]),
            "grid": num(r.get("GridPosition"), 0), "pos": num(r.get("Position"), 0),
            "status": txt(r.get("Status")), "points": num(r.get("Points"), 1),
            "time": sec(r.get("Time")),
            "q1": sec(r.get("Q1")), "q2": sec(r.get("Q2")), "q3": sec(r.get("Q3")),
        })
    return out


LAP_COLS = ["num", "lap", "t_start", "t_end", "lap_time", "s1", "s2", "s3",
            "pos", "compound", "tyre_life", "fresh", "stint", "pit_in", "pit_out",
            "track_status", "deleted", "pb", "spd_i1", "spd_i2", "spd_fl", "spd_st"]


def block_laps(session):
    rows = []
    for _, l in session.laps.iterrows():
        rows.append([
            str(l["DriverNumber"]), int(l["LapNumber"]) if pd.notna(l["LapNumber"]) else None,
            sec(l["LapStartTime"]), sec(l["Time"]), sec(l["LapTime"]),
            sec(l["Sector1Time"]), sec(l["Sector2Time"]), sec(l["Sector3Time"]),
            num(l["Position"], 0), txt(l["Compound"]), num(l["TyreLife"], 0),
            bool(l["FreshTyre"]) if pd.notna(l["FreshTyre"]) else None,
            num(l["Stint"], 0), sec(l["PitInTime"]), sec(l["PitOutTime"]),
            txt(l["TrackStatus"]),
            bool(l["Deleted"]) if pd.notna(l.get("Deleted")) else None,
            bool(l["IsPersonalBest"]) if pd.notna(l.get("IsPersonalBest")) else None,
            num(l["SpeedI1"]), num(l["SpeedI2"]), num(l["SpeedFL"]), num(l["SpeedST"]),
        ])
    return {"cols": LAP_COLS, "rows": rows}


def block_pits(session, live):
    """One record per stop: pit lane time from FastF1, stationary time if the live feed has it."""
    stops = []
    laps = session.laps
    for drv, dl in laps.groupby("DriverNumber"):
        dl = dl.sort_values("LapNumber").reset_index(drop=True)
        for i, l in dl.iterrows():
            if pd.isna(l["PitInTime"]) or i + 1 >= len(dl):
                continue
            nxt = dl.iloc[i + 1]
            t_in, t_out = sec(l["PitInTime"]), sec(nxt["PitOutTime"])
            lap = int(l["LapNumber"])
            rec = live.get((str(drv), lap)) or live.get((str(drv), lap + 1)) or {}
            stops.append({
                "num": str(drv), "lap": lap, "t_in": t_in, "t_out": t_out,
                "lane": round(t_out - t_in, 2) if t_in is not None and t_out is not None else None,
                "stationary": rec.get("stationary"), "lane_live": rec.get("lane_live"),
                "from": txt(l["Compound"]), "to": txt(nxt["Compound"]),
                "from_age": num(l["TyreLife"], 0), "track_status": txt(l["TrackStatus"]),
            })
    return stops


def block_positions(session):
    """All cars on one common time grid (POS_HZ). X/Y in decimetres (FastF1 unit), int."""
    pos = session.pos_data
    if not pos:
        return None
    t_min = min(p["SessionTime"].min() for p in pos.values()).total_seconds()
    t_max = max(p["SessionTime"].max() for p in pos.values()).total_seconds()
    laps = session.laps
    if not laps.empty:               # keep only the useful part of the session
        first = laps["LapStartTime"].min()
        last = laps["Time"].max()
        if pd.notna(first):
            t_min = max(t_min, first.total_seconds() - 120)
        if pd.notna(last):
            t_max = min(t_max, last.total_seconds() + 120)
    grid = np.arange(np.floor(t_min), np.ceil(t_max), 1.0 / POS_HZ)
    cars = {}
    for drv, p in pos.items():
        p = p.dropna(subset=["X", "Y"])
        if p.empty:
            continue
        t = p["SessionTime"].dt.total_seconds().to_numpy()
        order = np.argsort(t)
        t = t[order]
        x = p["X"].to_numpy(float)[order]
        y = p["Y"].to_numpy(float)[order]
        xi = np.interp(grid, t, x)
        yi = np.interp(grid, t, y)
        # mask grid points far from any real sample (car in garage, data hole)
        k = np.clip(np.searchsorted(t, grid), 1, len(t) - 1)
        gap = np.minimum(np.abs(grid - t[k - 1]), np.abs(t[k] - grid))
        bad = (gap > MAX_GAP_S) | (grid < t[0]) | (grid > t[-1])
        xs = [None if b else int(round(v)) for v, b in zip(xi, bad)]
        ys = [None if b else int(round(v)) for v, b in zip(yi, bad)]
        cars[str(drv)] = {"x": xs, "y": ys}
    return {"t0": round(float(grid[0]), 2), "hz": POS_HZ, "n": len(grid), "cars": cars}


def block_telemetry(session, pos):
    """Speed, throttle, brake, gear, RPM of every car on the position grid (MEASURED, ~4 Hz source).
    Battery state / ERS deployment is not published and is not stored."""
    if pos is None:
        return None
    grid = pos["t0"] + np.arange(pos["n"]) / pos["hz"]
    cars = {}
    for drv, c in session.car_data.items():
        c = c.dropna(subset=["Speed"])
        if c.empty:
            continue
        t = c["SessionTime"].dt.total_seconds().to_numpy()
        o = np.argsort(t); t = t[o]
        k = np.clip(np.searchsorted(t, grid), 1, len(t) - 1)
        gap = np.minimum(np.abs(grid - t[k - 1]), np.abs(t[k] - grid))
        bad = (gap > MAX_GAP_S) | (grid < t[0]) | (grid > t[-1])
        near = np.where(np.abs(grid - t[k - 1]) <= np.abs(t[k] - grid), k - 1, k)
        def ch(col, interp, scale=1):
            v = c[col].to_numpy(float)[o]
            v = np.interp(grid, t, v) if interp else v[near]
            return [None if b else int(round(x / scale)) for x, b in zip(v, bad)]
        cars[str(drv)] = {"spd": ch("Speed", True), "thr": ch("Throttle", True), "brk": ch("Brake", False),
                          "gear": ch("nGear", False), "rpm": ch("RPM", True, 100)}
    return {"t0": pos["t0"], "hz": pos["hz"], "n": pos["n"], "rpm_unit": 100, "cars": cars}


def load_transcripts():
    try:
        return json.loads(TRANSCRIPTS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def block_track(session):
    """Track outline from the fastest lap + corners from FastF1 circuit info."""
    out = {"x": [], "y": [], "rotation": 0, "corners": [], "marshal": [], "sector_ends": []}
    try:
        fl = session.laps.pick_fastest()
        if fl is None or (hasattr(fl, "empty") and fl.empty):     # e.g. no lap flagged as personal best
            fl = session.laps.pick_fastest(only_by_time=True)
        p = fl.get_pos_data()
        out["x"] = [int(v) for v in p["X"].to_numpy()[::2]]
        out["y"] = [int(v) for v in p["Y"].to_numpy()[::2]]
        # end of sector 1 and 2 on the outline: car position at LapStart + S1 and + S1 + S2 (measured)
        t = p["SessionTime"].dt.total_seconds().to_numpy()
        t0 = fl["LapStartTime"].total_seconds()
        for k in (["Sector1Time"], ["Sector1Time", "Sector2Time"]):
            if all(pd.notna(fl[c]) for c in k):
                te = t0 + sum(fl[c].total_seconds() for c in k)
                out["sector_ends"].append({"x": int(np.interp(te, t, p["X"].to_numpy(float))),
                                           "y": int(np.interp(te, t, p["Y"].to_numpy(float)))})
    except Exception:
        pass
    try:
        ci = session.get_circuit_info()
        out["rotation"] = float(ci.rotation)
        out["corners"] = [{"n": int(c["Number"]), "l": txt(c["Letter"]) or "",
                           "x": int(c["X"]), "y": int(c["Y"]), "angle": num(c["Angle"]),
                           "d": num(c["Distance"])}
                          for _, c in ci.corners.iterrows()]
        out["marshal"] = [{"n": int(c["Number"]), "x": int(c["X"]), "y": int(c["Y"]), "d": num(c["Distance"])}
                          for _, c in ci.marshal_sectors.iterrows()]
    except Exception:
        pass
    return out


def block_weather(session):
    w = session.weather_data
    if w is None or w.empty:
        return {"cols": [], "rows": []}
    cols = ["t", "air", "track", "humidity", "pressure", "rain", "wind_speed", "wind_dir"]
    rows = [[sec(r["Time"], 0), num(r["AirTemp"]), num(r["TrackTemp"]), num(r["Humidity"]),
             num(r["Pressure"]), bool(r["Rainfall"]), num(r["WindSpeed"]), num(r["WindDirection"], 0)]
            for _, r in w.iterrows()]
    return {"cols": cols, "rows": rows}


def block_race_control(session, t0):
    m = session.race_control_messages
    if m is None or m.empty:
        return []
    out = []
    for _, r in m.iterrows():
        out.append({"t": utc_to_session(r["Time"], t0), "lap": num(r.get("Lap"), 0),
                    "cat": txt(r.get("Category")), "flag": txt(r.get("Flag")),
                    "scope": txt(r.get("Scope")), "sector": num(r.get("Sector"), 0),
                    "num": str(int(float(r["RacingNumber"]))) if pd.notna(r.get("RacingNumber")) else None, "status": txt(r.get("Status")),
                    "msg": txt(r.get("Message"))})
    return out


def block_track_status(session):
    ts = session.track_status
    if ts is None or ts.empty:
        return []
    return [{"t": sec(r["Time"], 2), "status": txt(r["Status"]), "msg": txt(r["Message"])}
            for _, r in ts.iterrows()]


# ------------------------------------------------------------------- driver
def out_path(year, event_name, code):
    return OUT / f"{year}_{slug(event_name)}_{code.lower()}.json"


def extract(year, event, code):
    session = fastf1.get_session(year, event, code)
    session.load(laps=True, telemetry=True, weather=True, messages=True)
    t0 = getattr(session, "t0_date", None)
    ev = session.event
    print(f"  laps: {len(session.laps)}  drivers: {len(session.drivers)}")

    live = pit_stream(session)
    data = {
        "meta": {
            "year": int(year), "event": ev["EventName"], "country": ev["Country"],
            "location": ev["Location"], "round": int(ev["RoundNumber"]),
            "session": session.name, "code": code.upper(),
            "date": str(session.date), "t0_utc": str(t0) if t0 is not None else None,
            "total_laps": getattr(session, "total_laps", None),
            "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "fastf1": fastf1.__version__,
        },
        "notes": {
            "measured": "laps, sectors, speed traps, positions, compounds, tyre age, pit in/out, "
                        "X/Y positions, weather, race control, track status, team radio",
            "derived": "pit lane time = pit out - pit in",
            "stationary_source": "live timing PitStopSeries" if any(
                "stationary" in v for v in live.values()) else "not published for this session",
            "pos_unit": "X/Y in 1/10 m, resampled to %d Hz, linear interpolation" % POS_HZ,
        },
        "drivers": block_drivers(session),
        "track": block_track(session),
        "laps": block_laps(session),
        "pits": block_pits(session, live),
        "weather": block_weather(session),
        "track_status": block_track_status(session),
        "race_control": block_race_control(session, t0),
        "radio": team_radio(session, t0),
        "positions": block_positions(session),
    }
    data["meta"]["version"] = VERSION
    data["telemetry"] = block_telemetry(session, data["positions"]) if code.upper() in TELEMETRY_CODES else None
    tr = load_transcripts()                      # automatic transcripts (src/transcribe_radios.py), if any
    for c in data["radio"]:
        if c["url"] in tr:
            c["text"] = tr[c["url"]].get("text"); c["lang"] = tr[c["url"]].get("lang")
    path = out_path(year, ev["EventName"], code)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    print(f"  -> {path.name}  ({path.stat().st_size / 1e6:.1f} MB)  stops: {len(data['pits'])}"
          f"  stationary: {data['notes']['stationary_source']}  radio clips: {len(data['radio'])}")
    return path


def file_version(path):
    if not path.exists():
        return 0
    try:
        head = path.open(encoding="utf-8").read(4000)
        m = re.search(r'"version":(\d+)', head)
        return int(m.group(1)) if m else 1
    except Exception:
        return 0


def summary(d):
    """Headline facts of a session for the home screen (all from the file: measured or simple counts)."""
    drv = {x["num"]: x for x in d["drivers"]}
    ab = lambda n: drv.get(n, {}).get("abbr", n)
    cols = d["laps"]["cols"]; ix = {c: i for i, c in enumerate(cols)}
    rows = [r for r in d["laps"]["rows"] if r[ix["lap_time"]] is not None and not r[ix["deleted"]]]
    out = {}
    fin = sorted([x for x in d["drivers"] if x.get("pos")], key=lambda x: x["pos"])
    if fin:
        out["top3"] = [x["abbr"] for x in fin[:3]]
    if rows:
        fl = min(rows, key=lambda r: r[ix["lap_time"]])
        out["fastest"] = {"abbr": ab(fl[ix["num"]]), "time": fl[ix["lap_time"]], "lap": fl[ix["lap"]]}
    if d["meta"]["code"] in ("R", "S"):
        movers = [x for x in fin if x.get("grid")]
        if movers:
            m = max(movers, key=lambda x: x["grid"] - x["pos"])
            out["mover"] = {"abbr": m["abbr"], "from": m["grid"], "to": m["pos"]}
        st = [p for p in d["pits"] if p.get("stationary")]
        if st:
            p = min(st, key=lambda p: p["stationary"])
            out["best_stop"] = {"abbr": ab(p["num"]), "time": p["stationary"]}
        out["stops"] = len(d["pits"])
        codes = "".join(x["status"] or "" for x in d["track_status"])
        out["sc"] = codes.count("4"); out["vsc"] = codes.count("6"); out["red"] = codes.count("5")
    w = d["weather"]["rows"]
    if w:
        out["rain"] = any(r[5] for r in w)
        tt = [r[2] for r in w if r[2]]
        if tt:
            out["track_temp"] = [min(tt), max(tt)]
    out["radios"] = len(d["radio"])
    return out


def write_index():
    items = []
    for p in sorted(OUT.glob("*.json")):
        if p.name == "index.json":
            continue
        try:
            with p.open(encoding="utf-8") as f:
                full = json.load(f)
            head = full["meta"]
            summ = summary(full)
        except Exception:
            continue
        items.append({"file": p.name, "year": head["year"], "round": head["round"],
                      "event": head["event"], "session": head["session"], "code": head["code"],
                      "country": head.get("country"), "location": head.get("location"), "date": head.get("date"),
                      "version": head.get("version", 1), "summary": summ})
    items.sort(key=lambda i: (i["year"], i["round"], i["code"]))
    (OUT / "index.json").write_text(json.dumps(items, indent=1), encoding="utf-8")


def schedule(year):
    return fastf1.get_event_schedule(year, include_testing=False)


def weekend_codes(ev):
    codes = []
    for i in range(1, 6):
        name = ev.get(f"Session{i}")
        code = SESSION_CODES.get(name)
        date = ev.get(f"Session{i}DateUtc")
        if code and pd.notna(date) and date < datetime.now(timezone.utc).replace(tzinfo=None):
            codes.append(code)
    return codes


def run_one(year, event, code, skip_existing=False):
    try:
        if skip_existing:
            ev = fastf1.get_event(year, event)
            if file_version(out_path(year, ev["EventName"], code)) >= VERSION:
                print(f"{year} {ev['EventName']} {code}: already extracted, skipped")
                return
        print(f"{year} {event} {code}")
        extract(year, event, code)
    except Exception as e:
        if "RateLimit" in type(e).__name__ and not getattr(run_one, "_waiting", False):
            # FastF1 allows 500 API calls per hour: wait, then retry this session once
            import time
            print(f"  .. FastF1 limit of 500 calls/h reached at {datetime.now():%H:%M}, waiting 61 min then resuming")
            time.sleep(61 * 60)
            run_one._waiting = True
            try:
                run_one(year, event, code, skip_existing)
            finally:
                run_one._waiting = False
            return
        print(f"  !! failed: {type(e).__name__}: {e}")


def main(argv):
    CACHE.mkdir(parents=True, exist_ok=True)
    fastf1.Cache.enable_cache(str(CACHE))
    if argv and argv[0] == "--index":           # rebuild data/sessions/index.json only (no download)
        write_index()
        return
    if argv and argv[0] == "--list":
        year = int(argv[1]) if len(argv) > 1 else 2026
        for _, ev in schedule(year).iterrows():
            print(f"{int(ev['RoundNumber']):>2}  {ev['EventName']:<32} {ev['EventFormat']}")
        return
    if argv and argv[0] == "--season":
        year = int(argv[1]) if len(argv) > 1 else 2026
        for _, ev in schedule(year).iterrows():
            for code in weekend_codes(ev):
                run_one(year, ev["EventName"], code, skip_existing=True)
        write_index()
        return
    if len(argv) < 3:
        sys.exit(__doc__)
    year, event, code = int(argv[0]), argv[1], argv[2].upper()
    if code == "ALL":
        ev = fastf1.get_event(year, event)
        for c in weekend_codes(ev):
            run_one(year, ev["EventName"], c)
    else:
        run_one(year, event, code)
    write_index()


if __name__ == "__main__":
    main(sys.argv[1:])
