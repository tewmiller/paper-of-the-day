"""Add papers held in build/private/ to your private feed.
Usage: python tools/send_private.py PRIVATE_REPO_CLONE
The private feed's address must never appear in this public repository or its
logs, so nothing from the private repository's scripts is printed."""
import json, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
held = ROOT / "build" / "private"
repo = Path(sys.argv[1])
state_path = ROOT / "state" / "episodes.json"
state = json.loads(state_path.read_text())
sent = 0
for info_file in sorted(held.glob("*.json")) if held.exists() else []:
    info = json.loads(info_file.read_text())
    mp3 = info_file.with_suffix(".mp3")
    cmd = [sys.executable, "add_paper.py", str(mp3)]
    for k in ("title", "authors", "journal", "year", "doi"):
        cmd += [f"--{k}", info.get(k, "")]
    if info.get("date"):
        cmd += ["--date", info["date"]]
    r = subprocess.run(cmd, cwd=repo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if r.returncode != 0:
        print(f"could not add to the private feed: {info['title']}")
        continue
    for p in state.get("private", []):
        if p["doi"] == (info["doi"] or p["doi"]) and p["title"] == info["title"]:
            p["sent"] = True
    mp3.unlink()
    info_file.unlink()
    sent += 1
    print(f"added to the private feed: {info['title']}")
if sent:
    q = dict(cwd=repo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "add", "-A"], check=True, **q)
    subprocess.run(["git", "-c", "user.name=potd-bot", "-c", "user.email=potd-bot@users.noreply.github.com",
                    "commit", "-m", "Add papers"], check=True, **q)
    if subprocess.run(["git", "push", "origin", "HEAD:main"], **q).returncode != 0:
        subprocess.run(["git", "pull", "--rebase", "origin", "main"], **q)
        subprocess.run(["git", "push", "origin", "HEAD:main"], check=True, **q)
state_path.write_text(json.dumps(state, indent=2) + "\n")
print(f"{sent} paper(s) added to the private feed")
