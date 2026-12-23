# Race Engineer — F1 2026 session replay, strategy and analysis

[![live demo](https://img.shields.io/badge/live-demo-e10600?style=flat-square)](https://skypold.github.io/f1-race-engineer/) ![MIT](https://img.shields.io/badge/licence-MIT-blue?style=flat-square) ![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white) [![FastF1](https://img.shields.io/badge/data-FastF1-ff8000?style=flat-square)](https://github.com/theOehrly/Fast-F1) ![No build](https://img.shields.io/badge/HTML-single%20file%2C%20no%20build-555?style=flat-square)

Play race engineer on any 2026 Formula 1 session: watch the cars move on the track map, follow the live classification, check every pit stop and why it was slow, compare the real race with the optimal strategy, rewrite a driver's strategy from any lap and let a rule-based analyst explain the overtakes and undercuts.

> Learning project. Every number in the app is tagged **measured** (F1 live timing through FastF1), **estimated** (derived by a model shown in the app) or **assumption** (order of magnitude chosen for teaching). Nothing here is team data.

**[Open the app](https://skypold.github.io/f1-race-engineer/)** · stand-alone HTML, no framework, no build.

![Home](docs/home.png)

![Replay](docs/replay.png)

## What it does

| Panel | Content | Source |
|---|---|---|
| Home | season figures, races worth watching, winners, clickable calendar with podium, pole, SC/VSC/red flags, rain | computed from the extracted sessions |
| Track map | 22 cars on the circuit outline, corner numbers, timing sectors S1/S2/S3, marshal sectors lit yellow / double yellow from race control, whole track tinted under SC/VSC/red flag, replay ×1 to ×64 | X/Y positions measured (~4 Hz, stored at 2 Hz); flags measured (race control) |
| Driver card | follows the selected car: speed, gear, throttle, brake, RPM, current-lap sectors, last and best lap, tyre, gap | car telemetry measured (~4 Hz), races, sprints and qualifying. Battery / ERS state is not published and not shown |
| Classification | columns to choose: gap, interval, last / best lap, current-lap sectors in purple / green / yellow, best sectors, ideal lap, improvement on previous best, speed trap, tyre, stops, places gained | timing measured; order and gaps between two timing lines estimated from positions |
| Flag strip | yellow, SC, VSC, red flag periods; pit stops and team radio ticks | track status, measured |
| Weather | track and air temperature, wind speed and direction, humidity, pressure, rain | measured, 1 sample/min |
| Race control & radio | filtered race control feed; team radio played automatically at the moment it was recorded, with a TV-style caption | clips measured; captions are **automatic transcripts** (Whisper, run locally), not official: 867 of 939 clips transcribed, errors possible |
| Pit stops | stationary time and pit lane time, total loss, net loss vs rivals, likely reason | times measured; losses estimated; reasons inferred |
| Stints & pace | tyre stints, median lap and degradation per stint | lap times measured; fuel effect is an editable assumption |
| Simulator | optimal plan vs real (SC/VSC unknown or with hindsight), "my strategy" from lap N | model below |
| Analyst | overtakes, undercuts, notable stops, incidents, per-driver summary | rules below |

### Pit stops: what is measured, what is inferred
The stationary time comes from the live timing stream `PitStopSeries` (published for 2026 sessions); the pit lane time from FastF1 pit in/out timestamps. The **reason** of a slow stop is never published, so it is inferred:
- a time penalty is served at the first stop after race control issues it, confirmed by the later "PENALTY SERVED" message;
- stationary time more than 2 s above the field median: problem on the stop (wheel, gun, jack, or car held);
- teammate stopped less than 40 s earlier: double stack;
- stop under VSC/SC: the cars that stayed out were slowed in the same time window, so the net loss is smaller.

Example, Abu Dhabi 2026: Gasly's 8.8 s, Stroll's 8.1 s and Albon's 9.3 s stops are 5 s penalties served; under the lap-37 VSC, Alonso and Leclerc lost ~10 s net instead of ~21 s.

![Pit stops](docs/pit_stops.png)

### Simulator
Same lap-time model as my Pit Wall Strategy simulator, refitted in the browser on the loaded session:

`lap time = driver level + compound offset + compound wear × tyre age + slope × lap (fuel + track) + warm-up on the first flying lap`

- Regularised least squares on clean green laps (no pit lap, no lapped car, not within 1 s of the car ahead), outliers removed in a second pass. Priors (assumptions): Medium +0.5 s, Hard +0.9 s vs Soft; wear 0.08 / 0.05 / 0.03 s per lap; fuel 0.03 s/kg for 100 kg.
- Pit loss = median measured green-flag stop. SC/VSC laps are replayed at the field's measured lap time; a stop costs 60 % of a green stop under VSC and 50 % under SC (assumptions).
- **Optimal vs real**: every 1-, 2- and 3-stop plan with two dry compounds; the plan picked without knowing the neutralisations, then raced through them, and the plan picked with hindsight. Gains compare model with model, so the model error cancels out.
- **My strategy**: from the end of lap N, change a driver's stops. The other cars replay their real race (they do not react). Traffic: held 0.3 s behind a car unless 0.8 s/lap faster, +0.2 s per lap in dirty air (assumptions).

Limits: the model is fitted on clean-air laps, so it is optimistic for midfield cars (model error shown per driver); a compound with fewer than 30 clean laps uses its prior values and is not offered to the optimiser.

![Simulator](docs/simulator_optimal.png)

### Analyst (rules, no AI)
- **Overtake**: the progress order of two cars flips and stays flipped for 6 s with a 15 m margin, both cars moving, none in a pit window, no SC/VSC, not a lapped car. Shown with corner, pace difference over 3 laps, tyres, and whether the gap at the previous line was below 1 s (2026 Overtake mode likely available; its use is not published).
- **Undercut**: a car within 3 s behind stops 1 to 6 laps before the car ahead; result read at the line two laps after the second stop.
- **Traffic**: extra time on laps run within 1 s of the car ahead, vs the driver's own clean-air laps.
- Positions are stored at 2 Hz: a pass and re-pass within 6 s is not detected.

![Analyst](docs/analyst_undercuts.png)

## Run it on your PC
1. Python environment with FastF1 (the scripts reuse `..\PitWall Strategy\.venv`; otherwise `pip install -r requirements.txt`).
2. Extract sessions (FastF1 downloads from the F1 live timing, cached in `data/cache/`):
   ```
   .\extract_session.bat --list 2026
   .\extract_session.bat 2026 "Abu Dhabi" R      # one session (FP1 FP2 FP3 SQ S Q R, or all)
   .\extract_session.bat --season 2026           # every session, skips those already done
   ```
   Output: `data/sessions/<year>_<event>_<session>.json` (≈2-3 MB each) and `data/sessions/index.json`.
3. Optional: `.\transcribe_radios.bat` transcribes the team radio clips with faster-whisper (own Python 3.12 environment, created once with uv). Transcripts are kept in `data/radio_transcripts.json`.
4. `replay.bat` starts a local server and opens the app. The app also opens a JSON file directly (button or drag and drop).

## Data
F1 live timing through [FastF1](https://github.com/theOehrly/Fast-F1). Team radio clips are links to the official live timing files. This project is not affiliated with Formula 1, the FIA or any team.

MIT License.

<!-- portfolio -->
## Other F1 projects

- [Pit Wall Strategy](https://github.com/Skypold/pit-wall-strategy) · race strategy simulator calibrated on the 2026 season
- [Prediction from free practice](https://github.com/Skypold/f1-prediction-essais-libres) · qualifying and race prediction from FP1–FP3 (in French)
- [Braking Lab](https://github.com/Skypold/f1-braking-lab) · two drivers' braking compared corner by corner
- [Twin Garage](https://github.com/Skypold/f1-twin-garage) · 3D garage for an F1 2026 digital twin
- [Ride Height vs Plank Wear](https://github.com/Skypold/f1-ride-height-plank) · ground effect, ride height and plank wear model
- [PU Thermal Efficiency](https://github.com/Skypold/f1-pu-thermal-efficiency) · what one point of ICE efficiency is worth
- [Le Muret](https://github.com/Skypold/le-muret-releases) · simracing telemetry and strategy app (formerly Pit Wall Télémétrie) for AC EVO, F1 25, Forza Horizon 6 and F1 Manager 2024

**Author:** Paul-Émile Ducatel, industrial engineer (EILCO), working towards race strategy and performance engineering in Formula 1.
