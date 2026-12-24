"""Add chapters to episodes made before chapters existed. Start times are
estimated from the script's text and snapped to the nearest pause in the audio.
Usage: python tools/retro_chapters.py SITE_DIR SCRIPTS_DIR"""
import json, re, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chapters import sections, write_chapters

site, scripts = Path(sys.argv[1]), Path(sys.argv[2])
state_path = Path(__file__).resolve().parents[1] / "state" / "episodes.json"
state = json.loads(state_path.read_text())


def silences(mp3: Path) -> list[float]:
    err = subprocess.run(["ffmpeg", "-i", str(mp3), "-af", "silencedetect=noise=-35dB:d=0.2",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", err)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", err)]
    return [(a + b) / 2 for a, b in zip(starts, ends)]


for ep in state["episodes"]:
    slug = re.sub(r"[^a-z0-9]+", "-", ep["doi"].lower())[:80].strip("-")
    mp3, txt = site / ep["file"], scripts / f"{slug}.txt"
    if not (mp3.exists() and txt.exists()):
        print("skip", ep["file"])
        continue
    secs = sections(txt.read_text())
    if len(secs) < 2:
        continue
    weight = lambda s: len(s) + 18 * len(re.findall(r"[.!?](\s|$)", s))  # pauses count as text
    total_w = sum(weight(b) for _, b in secs)
    gaps = silences(mp3)
    marks, w = [], 0
    for title, body in secs:
        est = ep["seconds"] * w / total_w
        near = min(gaps, key=lambda g: abs(g - est), default=est) if w else 0.0
        marks.append((near if abs(near - est) < 20 else est, title))
        w += weight(body)
    write_chapters(mp3, marks, ep["seconds"])
    ep["bytes"] = mp3.stat().st_size
    print(f"{len(marks)} chapters: {ep['file']}")
state_path.write_text(json.dumps(state, indent=2))
