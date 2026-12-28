"""Re-voice episodes already in the public feed, one at a time, so a morning run
that starts meanwhile is never overwritten. New file names and guids make
podcast apps download the new audio.
Usage: python tools/redo_batch.py TAG DOI [DOI ...]"""
import json, re, shutil, subprocess, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import potd_podcast as p

REPO = "tewmiller/paper-of-the-day"
REMOTE = f"https://github.com/{REPO}"
BOT = ["-c", "user.name=potd-bot", "-c", "user.email=potd-bot@users.noreply.github.com"]


def sh(*a, cwd=ROOT, check=True):
    return subprocess.run(a, cwd=cwd, check=check, capture_output=True, text=True).stdout


def daily_busy():
    out = sh("gh", "api", f"repos/{REPO}/actions/workflows/466065282/runs?per_page=1",
             "--jq", ".workflow_runs[0]|[.status,.created_at]|@tsv", check=False).split()
    return out


def wait_idle():
    while True:
        st = daily_busy()
        if not st or st[0] == "completed":
            return st[1] if len(st) > 1 else ""
        print("  morning run in progress; waiting", flush=True)
        time.sleep(120)


tag, dois = sys.argv[1], sys.argv[2:]
for doi in dois:
    wait_idle()
    sh("git", "pull", "-q", "--rebase")
    state = p.load_state()
    ep = next(e for e in state["episodes"] if e["doi"] == doi)
    slug = re.sub(r"[^a-z0-9]+", "-", doi.lower())[:80].strip("-")
    text = (ROOT / "build" / "scripts" / f"{slug}.txt").read_text()
    new = re.sub(r"(-v\w+)?(-r\d+)?\.mp3$", "", ep["file"]) + f"-v{p.TTS_ENGINE}-{tag}.mp3"
    mp3 = ROOT / "build" / new
    mp3.parent.mkdir(parents=True, exist_ok=True)
    secs = p.tts(text, mp3)
    # Publish against the newest state and site, in case a morning run happened meanwhile.
    wait_idle()
    sh("git", "pull", "-q", "--rebase")
    state = p.load_state()
    ep = next(e for e in state["episodes"] if e["doi"] == doi)
    shutil.rmtree(ROOT / "site", ignore_errors=True)
    sh("git", "clone", "-q", "--depth", "1", "--branch", "gh-pages", REMOTE, "site")
    shutil.rmtree(ROOT / "site" / ".git")
    pub = p.Publisher()
    old = ep["file"]
    pub.put(new, mp3, "audio/mpeg")
    if old != new:
        pub.delete(old)
    ep.update(file=new, bytes=mp3.stat().st_size, seconds=secs,
              guid=re.sub(r"-r\d+$", "", ep["guid"]) + f"-{tag}")
    p.save_state(state)
    p.publish_feed(state, pub, ROOT / "build")
    site = ROOT / "site"
    (site / ".nojekyll").touch()
    sh("git", "init", "-q", "-b", "gh-pages", cwd=site)
    sh("git", "add", "-A", cwd=site)
    sh("git", *BOT, "commit", "-qm", f"Re-voice {doi}", cwd=site)
    subprocess.run(["git", "push", "-qf", REMOTE, "gh-pages"], cwd=site, capture_output=True)
    subprocess.run(["tools/verify_pages.sh", "site", REMOTE], cwd=ROOT)
    sh("git", "add", "state")
    sh("git", *BOT, "commit", "-qm", f"Re-voice {doi} (pronunciation fixes)")
    sh("git", "pull", "-q", "--rebase")
    sh("git", "push", "-q")
    print(f"re-voiced {doi}: {secs / 60:.0f} min -> {new}", flush=True)
print("BATCHDONE")
