r"""
Automatic transcription of the team radio clips with Whisper (faster-whisper), run on your PC.
F1 does not publish radio transcripts: these are AUTOMATIC transcripts, shown as such in the app.

Usage (PowerShell, from the project folder):
    .\transcribe_radios.bat                 # every session file of type R, S, Q, SQ
    .\transcribe_radios.bat --all           # every session file
    .\transcribe_radios.bat 2026_abu_dhabi_grand_prix_r.json
Options: --model small (default, ~500 MB, downloaded once) | medium (better, slower)

Transcripts are kept in data/radio_transcripts.json (keyed by clip URL), so nothing is transcribed twice
and a later re-extraction of a session keeps them.
"""
import json
import sys
import tempfile
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
SESS = ROOT / "data" / "sessions"
STORE = ROOT / "data" / "radio_transcripts.json"
DEFAULT_CODES = {"R", "S", "Q", "SQ"}
LANGS = {"en", "it", "es", "fr", "de", "nl", "pt"}   # languages heard on F1 team radio; anything else = misdetection


def good(rec):
    return rec and rec.get("lang") in LANGS


def fetch(url):
    """Download a clip; if the connection drops, wait and retry (up to ~10 min) instead of failing every clip."""
    import time
    for attempt in range(20):
        try:
            r = requests.get(url, timeout=30)
            r.raise_for_status()
            return r
        except requests.exceptions.ConnectionError:
            if attempt == 0:
                print("  .. no connection to livetiming.formula1.com, waiting for the network to come back")
            time.sleep(30)
    raise SystemExit("Network still down after 10 minutes: run the same command again later, finished clips are kept.")


def main(argv):
    model_name = "small"
    if "--model" in argv:
        i = argv.index("--model"); model_name = argv[i + 1]; del argv[i:i + 2]
    every = "--all" in argv
    files = [SESS / a for a in argv if a.endswith(".json")] or sorted(p for p in SESS.glob("*.json") if p.name != "index.json")
    store = json.loads(STORE.read_text(encoding="utf-8")) if STORE.exists() else {}

    import av
    _open = av.open
    def _open_compat(*a, **k):     # recent PyAV removed this argument, faster-whisper still passes it
        k.pop("metadata_errors", None)
        return _open(*a, **k)
    av.open = _open_compat
    from faster_whisper import WhisperModel
    print(f"Loading Whisper '{model_name}' (first time: download)...")
    model = WhisperModel(model_name, device="cpu", compute_type="int8")

    for path in files:
        d = json.loads(path.read_text(encoding="utf-8"))
        if not every and not any(a.endswith(".json") for a in sys.argv[1:]) and d["meta"]["code"] not in DEFAULT_CODES:
            continue
        todo = [c for c in d.get("radio", []) if not good(store.get(c["url"]))]
        print(f"{path.name}: {len(d.get('radio', []))} clips, {len(todo)} to transcribe")
        for k, c in enumerate(todo, 1):
            try:
                r = fetch(c["url"])
                with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
                    f.write(r.content); tmp = f.name
                segs, info = model.transcribe(tmp, beam_size=1, vad_filter=True)
                text = " ".join(s.text.strip() for s in segs).strip()
                if info.language not in LANGS or info.language_probability < 0.5:
                    # radio noise fools the language detection: transcribe again in English
                    segs, info = model.transcribe(tmp, beam_size=1, vad_filter=True, language="en")
                    text = " ".join(s.text.strip() for s in segs).strip()
                store[c["url"]] = {"text": text, "lang": info.language}
                Path(tmp).unlink(missing_ok=True)
                print(f"  {k}/{len(todo)} {c['num']:>2}: {text[:90]}")
            except Exception as e:
                print(f"  {k}/{len(todo)} failed: {type(e).__name__}: {e}")
            if k % 10 == 0:
                STORE.write_text(json.dumps(store, ensure_ascii=False, indent=0), encoding="utf-8")
        STORE.write_text(json.dumps(store, ensure_ascii=False, indent=0), encoding="utf-8")
        changed = False
        for c in d.get("radio", []):
            if good(store.get(c["url"])) and c.get("text") != store[c["url"]]["text"]:
                c["text"] = store[c["url"]]["text"]; c["lang"] = store[c["url"]]["lang"]; changed = True
        if changed:
            path.write_text(json.dumps(d, separators=(",", ":"), allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
