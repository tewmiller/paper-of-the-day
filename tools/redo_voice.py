"""Re-voice one episode already in the feed with the current voice, keeping its
guid and date (so podcast apps update it rather than add a duplicate).
Usage: python tools/redo_voice.py DOI SCRIPTS_DIR [TAG]   (site/ holds the Pages files)
With TAG, the file and guid get a new suffix, so podcast apps download it again."""
import re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import potd_podcast as p

doi, scripts = sys.argv[1], Path(sys.argv[2])
tag = sys.argv[3] if len(sys.argv) > 3 else None
state, pub = p.load_state(), p.Publisher()
ep = next(e for e in state["episodes"] if e["doi"] == doi)
slug = re.sub(r"[^a-z0-9]+", "-", doi.lower())[:80].strip("-")
text = (scripts / f"{slug}.txt").read_text()
old = ep["file"]
new = re.sub(r"(-v\w+)?\.mp3$", "", old) + f"-v{p.TTS_ENGINE}" + (f"-{tag}" if tag else "") + ".mp3"
if tag:
    ep["guid"] = re.sub(r"-r\d+$", "", ep["guid"]) + f"-{tag}"
mp3 = p.ROOT / "build" / new
ep["seconds"] = p.tts(text, mp3)
pub.put(new, mp3, "audio/mpeg")
ep["file"], ep["bytes"] = new, mp3.stat().st_size
if old != new:
    pub.delete(old)
p.save_state(state)
p.publish_feed(state, pub, p.ROOT / "build")
print(f"re-voiced {doi}: {ep['seconds'] / 60:.0f} min")
