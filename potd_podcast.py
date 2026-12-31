#!/usr/bin/env python3
"""Turn Critical Care Reviews' Paper of the Day into a private podcast episode.

Daily flow (run by GitHub Actions):
  1. Read https://criticalcarereviews.com/latest-evidence/paper-of-the-day and
     take the newest DOI that has not been made into an episode yet.
  2. Find a full-text PDF: a PDF you dropped in inbox/, then Europe PMC (open
     access), then Unpaywall. If none exists, fall back to the abstract.
  3. Ask Claude to turn the PDF into a read-aloud script: the full text,
     word for word, with spoken descriptions of every figure and table.
  4. Synthesize speech with Microsoft Edge neural voices (edge-tts).
  5. Upload the MP3 and an updated RSS feed (S3-compatible bucket such as
     Cloudflare R2, or a local folder for GitHub Pages).

Usage:
  python potd_podcast.py run            # normal daily run
  python potd_podcast.py run --doi X    # force one paper
  python potd_podcast.py script --pdf paper.pdf --out script.txt   # test step 3
  python potd_podcast.py tts --text script.txt --out ep.mp3        # test step 4
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import shutil
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.sax.saxutils import escape

import requests

ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "state" / "episodes.json"
INBOX = ROOT / "inbox"
POTD_URL = "https://criticalcarereviews.com/latest-evidence/paper-of-the-day"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

MODEL = os.environ.get("POTD_MODEL", "claude-opus-5-5")
VOICE = os.environ.get("POTD_VOICE", "en-US-AndrewMultilingualNeural")
KEEP_EPISODES = int(os.environ.get("POTD_KEEP_EPISODES", "40"))
KEEP_EXTRAS = int(os.environ.get("POTD_KEEP_EXTRAS", "25"))
CONTACT_EMAIL = os.environ.get("POTD_CONTACT_EMAIL") or "potd-podcast@example.com"

session = requests.Session()
session.headers["User-Agent"] = UA


# --------------------------------------------------------------------------- state

def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"episodes": []}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n")


def norm_doi(doi: str) -> str:
    doi = doi.strip()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi, flags=re.I)
    return doi.rstrip(".").lower()


# --------------------------------------------------------------- 1. find the paper

def pmcid_to_doi(pmcid: str) -> str | None:
    try:
        r = session.get("https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/",
                        params={"ids": pmcid, "format": "json", "tool": "potd-podcast"}, timeout=30)
        doi = (r.json().get("records") or [{}])[0].get("doi")
        return norm_doi(doi) if doi else None
    except Exception as e:
        print(f"  could not find the DOI for {pmcid}: {e}")
        return None


def doi_from_citation(text: str) -> str | None:
    """DOI for a citation such as "Smith. Title. Journal 2026;16:3339", via Crossref.
    Used when the Paper of the Day links to a publisher page instead of a DOI."""
    import difflib
    try:
        r = session.get("https://api.crossref.org/works",
                        params={"query.bibliographic": text, "rows": 3}, timeout=60)
        r.raise_for_status()
        items = r.json()["message"]["items"]
    except Exception as e:
        print(f"  crossref citation lookup failed: {e}")
        return None
    norm = lambda x: re.sub(r"[^a-z0-9]+", " ", html.unescape(x).lower()).strip()
    cite = norm(text)
    for it in items:
        title = norm((it.get("title") or [""])[0])
        if len(title) > 15 and (title in cite or difflib.SequenceMatcher(None, title, cite).find_longest_match(
                0, len(title), 0, len(cite)).size >= 0.9 * len(title)):
            return norm_doi(it["DOI"])
    return None


def latest_potd_dois(limit: int = 7) -> list[str]:
    """DOIs on the Paper of the Day page, newest first. A paper may be linked by
    its DOI, straight to PubMed Central (turned into a DOI), or to the publisher's
    page (the DOI is then looked up from the citation)."""
    r = session.get(POTD_URL, timeout=60)
    r.raise_for_status()
    link = re.compile(r'href="(https?://(?:dx\.)?doi\.org/[^"]+|https?://(?:pmc\.ncbi\.nlm\.nih\.gov|www\.ncbi\.nlm\.nih\.gov/pmc)/articles/(PMC\d+)[^"]*)"', re.I)
    found: list[str] = []
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, re.S)
    for row in rows or [r.text]:
        m = link.search(row)
        if m:
            d = pmcid_to_doi(m.group(2)) if m.group(2) else norm_doi(html.unescape(m.group(1)))
        elif rows and 'href="' in row:
            cite = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", row))).strip()
            cite = re.sub(r"^\d+(st|nd|rd|th)\s+\S+\s+", "", cite)  # day and topic columns
            d = doi_from_citation(cite)
            print(f"  publisher link; citation lookup gave {d}: {cite[:90]}")
        else:
            continue
        if not d:
            print(f"  skipped a paper with no DOI: {row[:120]}")
            continue
        if d not in found:
            found.append(d)
        if len(found) >= limit:
            break
    if not found:
        raise RuntimeError("No DOI links found on the Paper of the Day page; the page layout may have changed.")
    return found


def license_from_urls(urls: list[str]) -> dict | None:
    """{"name", "url"} for a Creative Commons licence among the given URLs."""
    for u in urls:
        m = re.search(r"creativecommons\.org/licenses/([a-z-]+)/(\d\.\d)", u, re.I)
        if m:
            return {"name": f"CC {m.group(1).upper()} {m.group(2)}",
                    "url": f"https://creativecommons.org/licenses/{m.group(1).lower()}/{m.group(2)}/"}
    return None


def jats_license(xml: bytes) -> dict | None:
    """Licence stated in PMC full text: Creative Commons, or free to read only."""
    x = xml.decode("utf-8", "replace")
    cc = license_from_urls(re.findall(r'href="([^"]*creativecommons[^"]*)"', x))
    if cc:
        return cc
    if re.search(r"<license", x) or 'manuscript' in x[:5000].lower():
        return {"name": "Free to read in PubMed Central (author manuscript); not openly licensed"}
    return None


def license_from_name(name: str | None) -> dict | None:
    """Europe PMC style names such as "cc by-nc-nd"."""
    m = re.fullmatch(r"cc[ -](by(?:-nc)?(?:-nd|-sa)?)", (name or "").strip(), re.I)
    if not m:
        return None
    kind = m.group(1).lower()
    return {"name": f"CC {kind.upper()} 4.0", "url": f"https://creativecommons.org/licenses/{kind}/4.0/"}


def crossref_meta(doi: str) -> dict:
    meta = {"doi": doi, "title": doi, "authors": "", "journal": "", "year": ""}
    try:
        for attempt in range(4):
            r = session.get(f"https://api.crossref.org/works/{doi}", timeout=60)
            if r.status_code != 429:
                break
            time.sleep(5 * (attempt + 1))
        r.raise_for_status()
        m = r.json()["message"]
        meta["title"] = html.unescape(re.sub(r"<[^>]+>", "", html.unescape((m.get("title") or [doi])[0]))).strip()
        names = [f"{a.get('given', '')} {a.get('family', '')}".strip() for a in m.get("author", [])]
        meta["authors"] = ", ".join(names[:3]) + (" et al." if len(names) > 3 else "")
        meta["journal"] = (m.get("container-title") or [""])[0]
        parts = (m.get("issued") or {}).get("date-parts") or [[""]]
        meta["year"] = str(parts[0][0])
        if m.get("abstract"):
            meta["abstract"] = re.sub(r"<[^>]+>", " ", m["abstract"]).strip()
        meta["license"] = license_from_urls([l.get("URL", "") for l in m.get("license", [])])
        # Full-text links the publisher registered (open-access journals often
        # list their PDF here, e.g. on their own OJS site).
        meta["links"] = [l["URL"] for l in m.get("link", [])
                         if l.get("content-type") in ("application/pdf", "unspecified")
                         and l.get("intended-application") != "similarity-checking"]
    except Exception as e:  # metadata is nice-to-have
        print(f"crossref lookup failed: {e}", file=sys.stderr)
    return meta


# ----------------------------------------------------------- 2. find a full text

def is_pdf(content: bytes) -> bool:
    return content[:5] == b"%PDF-"


def try_pdf(url: str) -> bytes | None:
    try:
        r = session.get(url, timeout=90, allow_redirects=True,
                        headers={"Accept": "application/pdf,*/*"})
        if r.ok and is_pdf(r.content):
            print(f"  got PDF from {url}")
            return r.content
        print(f"  no PDF at {url} (HTTP {r.status_code})")
    except Exception as e:
        print(f"  failed {url}: {e}")
    return None


def inbox_pdf(doi: str) -> Path | None:
    """A PDF you uploaded yourself to inbox/. Name it with the DOI suffix
    (slashes replaced by _) to target a paper, or give it any name and it is
    used for the most recent abstract-only episode."""
    if not INBOX.exists():
        return None
    key = doi.split("/", 1)[-1].replace("/", "_").lower()
    for p in sorted(INBOX.glob("*.pdf")):
        if key in p.name.lower():
            return p
    return None


def unmatched_inbox_pdfs() -> list[Path]:
    return sorted(INBOX.glob("*.pdf")) if INBOX.exists() else []


def retire_inbox_pdf(p: Path) -> None:
    # Deleted after use: the repository may be public.
    p.unlink(missing_ok=True)


def pmc_cloud_files(pmcid: str, ext: str) -> list[str]:
    """Files in the PMC Open Access dataset on AWS (public bucket pmc-oa-opendata),
    newest version first. ext is "pdf" or "xml"."""
    try:
        r = session.get("https://pmc-oa-opendata.s3.amazonaws.com/",
                        params={"list-type": "2", "prefix": f"{pmcid}.", "max-keys": "200"}, timeout=60)
        keys = re.findall(r"<Key>([^<]+)</Key>", r.text)
        hits = [k for k in keys if re.fullmatch(rf"{pmcid}\.\d+/{pmcid}\.\d+\.{ext}", k)]
        hits.sort(key=lambda k: int(k.split("/")[0].split(".")[1]), reverse=True)
        return [f"https://pmc-oa-opendata.s3.amazonaws.com/{k}" for k in hits]
    except Exception as e:
        print(f"  pmc cloud lookup failed: {e}")
        return []


def find_full_text(doi: str | None, meta: dict, forced_pdf: Path | None = None) -> tuple[bytes | None, str]:
    """Returns (pdf bytes or None, source). Also stores PMC JATS XML, when there
    is one, in meta["jats"] for the free script builder (it reads more cleanly
    than any PDF, so it is used even when you supplied the PDF)."""
    p = forced_pdf or (inbox_pdf(doi) if doi else None)
    if p:
        data = p.read_bytes()
        if INBOX in p.resolve().parents:
            retire_inbox_pdf(p)
        if doi:
            find_full_text(doi, meta)  # only to pick up open-access JATS text, if any
        return data, f"your upload ({p.name})"

    candidates: list[str] = []
    pmcid = None
    try:
        r = session.get("https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/",
                        params={"ids": doi, "format": "json", "tool": "potd-podcast",
                                "email": CONTACT_EMAIL}, timeout=30)
        pmcid = (r.json().get("records") or [{}])[0].get("pmcid")
    except Exception as e:
        print(f"  ncbi id lookup failed: {e}")

    hit = {}
    for attempt in range(2):
        try:
            r = session.get("https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                            params={"query": f'DOI:"{doi}"', "format": "json", "resultType": "core"},
                            timeout=30)
            hit = (r.json().get("resultList", {}).get("result") or [{}])[0]
            break
        except Exception as e:
            print(f"  europe pmc lookup failed: {e}")
            time.sleep(5)
    if not meta.get("license"):
        meta["license"] = license_from_name(hit.get("license"))
    if hit.get("abstractText") and "abstract" not in meta:
        meta["abstract"] = re.sub(r"<[^>]+>", " ", hit["abstractText"]).strip()
    pmcid = pmcid or hit.get("pmcid")
    if pmcid:
        candidates += pmc_cloud_files(pmcid, "pdf")
        for url in pmc_cloud_files(pmcid, "xml")[:1]:
            try:
                x = session.get(url, timeout=60)
                if x.ok and b"<article" in x.content[:5000]:
                    meta["jats"] = x.content
                    meta["jats_url"] = url
                    if not meta.get("license"):
                        meta["license"] = jats_license(x.content)
            except Exception as e:
                print(f"  jats download failed: {e}")
        if "jats" not in meta:
            # Free-to-read PMC papers outside the open-access dataset.
            for attempt in range(1):
                try:
                    x = session.get(f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML",
                                    timeout=60)
                    if x.ok and b"<article" in x.content[:5000]:
                        meta["jats"] = x.content
                        meta["jats_url"] = f"Europe PMC {pmcid}"
                        break
                    print(f"  europe pmc full text: HTTP {x.status_code}")
                except Exception as e:
                    print(f"  europe pmc full text failed: {e}")
        if "jats" not in meta:
            # The PMC article page itself, for papers that are free to read there.
            try:
                x = session.get(f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/", timeout=60)
                if x.ok and "main-article-body" in x.text:
                    from free_text import pmc_html_script
                    script = pmc_html_script(x.text, meta["title"], meta.get("journal", ""))
                    if len(script.split()) > 800:
                        meta["html_script"] = script
                        meta["html_url"] = x.url
                else:
                    print(f"  pmc article page: HTTP {x.status_code}")
            except Exception as e:
                print(f"  pmc article page failed: {e}")
        candidates.append(f"https://europepmc.org/articles/{pmcid}?pdf=render")
    candidates += meta.get("links", [])
    for u in (hit.get("fullTextUrlList") or {}).get("fullTextUrl", []):
        if u.get("documentStyle") == "pdf" and u.get("availabilityCode") in ("OA", "F"):
            candidates.append(u["url"])

    if CONTACT_EMAIL.endswith("@example.com"):
        print("  unpaywall skipped: set POTD_CONTACT_EMAIL to your own email to use it")
    else:
        try:
            r = session.get(f"https://api.unpaywall.org/v2/{doi}", params={"email": CONTACT_EMAIL}, timeout=60)
            if not r.ok:
                print(f"  unpaywall: HTTP {r.status_code}")
            else:
                for loc in r.json().get("oa_locations") or []:
                    if loc.get("url_for_pdf"):
                        candidates.append(loc["url_for_pdf"])
        except Exception as e:
            print(f"unpaywall lookup failed: {e}", file=sys.stderr)

    seen = set()
    for url in candidates:
        if url in seen:
            continue
        seen.add(url)
        pdf = try_pdf(url)
        if pdf:
            return pdf, url
    return None, "abstract only"


# ------------------------------------------------------------- 3. reading script

SCRIPT_PROMPT = """\
You are preparing an audiobook-style narration of this scientific paper for one \
physician who has the right to read it and wants to listen to it instead, at \
double speed. They asked for the manuscript read aloud, not a summary.

Write the exact text that a text-to-speech voice will read. Rules:

1. Start with the title, then the journal name only (no volume, issue, pages, \
dates or authors).
2. Then reproduce the abstract and every section of the main text faithfully \
and completely, in order, in the paper's own words, with each section heading \
on its own line. Do not summarize, shorten, paraphrase or skip anything in the \
main text.
3. Do not read figures, tables, or their captions, and do not describe them. \
Also leave out authors and affiliations, running headers and footers, page \
numbers, reference lists, in-text citation markers such as [12] or superscript \
numbers, URLs, DOIs, copyright and licence text, acknowledgements, funding and \
conflict-of-interest statements, and supplementary material.
4. Make it sound natural when spoken: expand symbols a voice would mangle \
(write "less than" for <, "plus or minus" for ±, P values as "P equals 0.03"). \
Keep numbers as digits. Write Greek letters as words.
5. End with "End of paper." Output only the narration text: no markdown, no \
commentary.
"""


def make_script(pdf: bytes, meta: dict) -> str:
    import anthropic

    client = anthropic.Anthropic()
    content = [
        {"type": "document",
         "source": {"type": "base64", "media_type": "application/pdf",
                    "data": base64.standard_b64encode(pdf).decode()}},
        {"type": "text", "text": SCRIPT_PROMPT},
    ]
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=64000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium"},
        messages=[{"role": "user", "content": content}],
    ) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude declined to produce the script")
    text = "".join(b.text for b in msg.content if b.type == "text").strip()
    if msg.stop_reason == "max_tokens":
        text += "\n\nThe narration was cut short here because the paper was very long."
    print(f"  script: {len(text.split())} words; usage in={msg.usage.input_tokens} out={msg.usage.output_tokens}")
    return text


def pdf_word_count(pdf: bytes) -> int:
    try:
        from pypdf import PdfReader
        import io
        return sum(len((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(pdf)).pages)
    except Exception:
        return 0


def intro_line(meta: dict) -> str:
    return ""


def abstract_script(meta: dict) -> str:
    return (
        f"{meta['title']}.\n{meta['journal']}.\n\n"
        "The full text of today's paper is not openly available, so only the abstract is read. "
        "To hear the whole paper, upload its PDF to the inbox folder of your podcast repository "
        "and the full episode will replace this one.\n\n"
        f"Abstract.\n{meta.get('abstract') or 'No abstract was available.'}"
    )


# ------------------------------------------------------------------- 4. speech

PIPER_VOICE = os.environ.get("POTD_PIPER_VOICE", "en_US-ryan-high")
TTS_ENGINE = os.environ.get("POTD_TTS", "kokoro")  # kokoro | piper | edge | auto (edge, then piper)
KOKORO_VOICE = os.environ.get("POTD_KOKORO_VOICE", "af_heart")
KOKORO_FILES = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
_kokoro = None


def _chunks(text: str, size: int = 3000) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        if len(cur) + len(p) > size and cur:
            chunks.append(cur)
            cur = ""
        cur = (cur + "\n" + p) if cur else p
    if cur:
        chunks.append(cur)
    return chunks


def _edge_parts(text: str, td: Path, voice: str) -> list[Path]:
    """Microsoft Edge online neural voice. Free, natural, but unofficial and can
    throttle; raises if any chunk fails."""
    import edge_tts

    chunks = _chunks(text)

    async def synth(i: int, chunk: str) -> None:
        path = td / f"part{i:04d}.mp3"
        for attempt in range(3):
            try:
                com = edge_tts.Communicate(chunk, voice, proxy=os.environ.get("HTTPS_PROXY") or None)
                await asyncio.wait_for(com.save(str(path)), timeout=120)
                if path.stat().st_size > 0:
                    return
            except Exception as e:
                print(f"  edge chunk {i} attempt {attempt + 1} failed: {str(e)[:120]}")
            await asyncio.sleep(5 * (attempt + 1))
        raise RuntimeError(f"edge voice failed for chunk {i}")

    async def run_all() -> None:
        sem = asyncio.Semaphore(int(os.environ.get("POTD_TTS_PARALLEL", "2")))

        async def guarded(i, c):
            async with sem:
                await synth(i, c)
        await asyncio.gather(*(guarded(i, c) for i, c in enumerate(chunks)))

    asyncio.run(run_all())
    return [td / f"part{i:04d}.mp3" for i in range(len(chunks))]


def _piper_model() -> Path:
    cache = Path(os.environ.get("POTD_VOICE_CACHE", Path.home() / ".cache" / "potd-voices"))
    cache.mkdir(parents=True, exist_ok=True)
    lang, rest = PIPER_VOICE.split("-", 1)
    speaker, quality = rest.rsplit("-", 1)
    base = (f"https://huggingface.co/rhasspy/piper-voices/resolve/main/"
            f"{lang.split('_')[0]}/{lang}/{speaker}/{quality}/{PIPER_VOICE}")
    for ext in (".onnx", ".onnx.json"):
        f = cache / f"{PIPER_VOICE}{ext}"
        if not f.exists():
            print(f"  downloading {f.name}")
            r = session.get(base + ext, timeout=300)
            r.raise_for_status()
            f.write_bytes(r.content)
    return cache / f"{PIPER_VOICE}.onnx"


# Words the voice gets wrong, with the sounds to use instead (IPA, US English).
# Add to this list when Taylor hears another one.
PRONUNCIATIONS = {
    "hypoxemia": "hˌaɪpɑːksˈiːmiə", "hypoxaemia": "hˌaɪpɑːksˈiːmiə",
    "hypoxemias": "hˌaɪpɑːksˈiːmiəz", "hypoxaemias": "hˌaɪpɑːksˈiːmiəz",
    "hypoxemic": "hˌaɪpɑːksˈiːmɪk", "hypoxaemic": "hˌaɪpɑːksˈiːmɪk",
    "hypoxic": "haɪpˈɑːksɪk",
    "hyperemia": "hˌaɪpɚɹˈiːmiə", "hyperaemia": "hˌaɪpɚɹˈiːmiə",
    "parenchyma": "pɚɹˈɛŋkɪmə", "parenchymal": "pɚɹˈɛŋkɪməl",
    "atelectasis": "ˌætəlˈɛktəsɪs", "atelectases": "ˌætəlˈɛktəsiːz",
    "atelectatic": "ˌætəlɛktˈætɪk", "atelectrauma": "ˌætəlˈɛktɹɔːmə",
}
# Spelled-out readings, applied to the text first (case-sensitive).
TEXT_FIXES = [
    (re.compile(r"\bFXa\b"), "factor ten A"),
    (re.compile(r"(?<![A-Za-z])Xa\b"), "ten A"),
]


def _apply_text_fixes(par: str) -> str:
    for rx, said in TEXT_FIXES:
        par = rx.sub(said, par)
    return par
_PRON_RE = re.compile(r"\b(" + "|".join(sorted(PRONUNCIATIONS, key=len, reverse=True)) + r")\b", re.I)


def _kokoro_phonemes(par: str) -> str | None:
    """Phonemes for a paragraph with fixed words, or None when it has none."""
    if not _PRON_RE.search(par):
        return None
    from kokoro_onnx.tokenizer import Tokenizer
    global _kokoro_tok
    _kokoro_tok = _kokoro_tok or Tokenizer()
    out = []
    for i, piece in enumerate(_PRON_RE.split(par)):
        if i % 2:
            out.append(PRONUNCIATIONS[piece.lower()])
        elif piece.strip():
            out.append(_kokoro_tok.phonemize(piece.strip(), "en-us"))
    return re.sub(r" ([,.;:!?])", r"\1", " ".join(out))


_kokoro_tok = None


def _kokoro_wav(text: str, td: Path) -> Path:
    """Kokoro-82M, an open voice model that runs offline on the machine itself.
    The full-precision model is used: the int8 one is several times slower on CPU."""
    global _kokoro
    if _kokoro is None:
        from kokoro_onnx import Kokoro
        cache = Path(os.environ.get("POTD_VOICE_CACHE", Path.home() / ".cache" / "potd-voices"))
        cache.mkdir(parents=True, exist_ok=True)
        for name in ("kokoro-v1.0.onnx", "voices-v1.0.bin"):
            f = cache / name
            if not f.exists():
                print(f"  downloading {name}")
                r = session.get(KOKORO_FILES + name, timeout=600)
                r.raise_for_status()
                f.write_bytes(r.content)
        _kokoro = Kokoro(str(cache / "kokoro-v1.0.onnx"), str(cache / "voices-v1.0.bin"))
    import numpy as np
    import soundfile as sf
    audio, sr = [], 24000
    pause = None
    for par in (p.strip() for p in text.split("\n")):
        if not par:
            continue
        par = _apply_text_fixes(par)
        ph = _kokoro_phonemes(par)
        if ph:
            samples, sr = _kokoro.create(ph, voice=KOKORO_VOICE, speed=1.0, lang="en-us", is_phonemes=True)
        else:
            samples, sr = _kokoro.create(par, voice=KOKORO_VOICE, speed=1.0, lang="en-us")
        if pause is None:
            pause = np.zeros(int(sr * 0.45), dtype=samples.dtype)  # between paragraphs
        audio += [samples, pause]
    wav = td / "kokoro.wav"
    sf.write(str(wav), np.concatenate(audio) if audio else np.zeros(sr, dtype="float32"), sr)
    return wav


def _piper_parts(text: str, td: Path) -> list[Path]:
    """Piper offline neural voice: runs on the machine itself, always available."""
    model = _piper_model()
    src = td / "piper.txt"
    # One paragraph per line; Piper adds a pause between sentences.
    src.write_text("\n".join(p.strip() for p in text.split("\n") if p.strip()))
    wav = td / "piper.wav"
    subprocess.run([sys.executable, "-m", "piper", "-m", str(model), "-i", str(src), "-f", str(wav),
                    "--sentence-silence", "0.25"], check=True)
    return [wav]


def tts(text: str, out_mp3: Path, voice: str = VOICE) -> float:
    """Speech for the whole script as one MP3. Returns its length in seconds."""
    with tempfile.TemporaryDirectory() as tdname:
        td = Path(tdname)
        parts = None
        if TTS_ENGINE in ("auto", "edge"):
            try:
                parts = _edge_parts(text, td, voice)
            except Exception as e:
                if TTS_ENGINE == "edge":
                    raise
                print(f"  edge voice unavailable ({e}); using the offline Piper voice")
        marks: list[tuple[float, str]] = []
        if parts is None:
            # Each section is voiced on its own, so chapter start times are exact.
            from chapters import sections
            parts, t = [], 0.0
            engine = "kokoro" if TTS_ENGINE == "kokoro" else "piper"
            for i, (title, body) in enumerate(sections(text)):
                sd = td / f"s{i:03d}"
                sd.mkdir()
                wav = None
                if engine == "kokoro":
                    try:
                        wav = _kokoro_wav(body, sd)
                    except Exception as e:
                        # Fall back to Piper for the rest of the episode.
                        print(f"  kokoro voice failed ({str(e)[:200]}); using the Piper voice")
                        engine = "piper"
                if wav is None:
                    wav = _piper_parts(body, sd)[0]
                marks.append((t, title))
                t += _wav_seconds(wav)
                parts.append(wav)
        listfile = td / "list.txt"
        listfile.write_text("".join(f"file '{p}'\n" for p in parts))
        out_mp3.parent.mkdir(parents=True, exist_ok=True)
        # 48 kbps mono: small files, clear speech at 2x.
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                        "-i", str(listfile), "-ac", "1", "-ar", "24000", "-b:a", "32k", str(out_mp3)],
                       check=True)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                "-of", "default=nw=1:nk=1", str(out_mp3)],
                               capture_output=True, text=True, check=True).stdout.strip())
    if len(marks) > 1:
        from chapters import write_chapters
        write_chapters(out_mp3, marks, dur)
    return dur


def _wav_seconds(path: Path) -> float:
    import wave
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


# ------------------------------------------------------------------ 5. publish

class Publisher:
    """Publishes to an S3-compatible bucket (Cloudflare R2, AWS S3) when
    POTD_S3_BUCKET is set, otherwise to the local folder site/ (GitHub Pages)."""

    def __init__(self) -> None:
        self.bucket = os.environ.get("POTD_S3_BUCKET")
        self.prefix = os.environ.get("POTD_S3_PREFIX", "").strip("/")
        self.base_url = os.environ["POTD_PUBLIC_BASE_URL"].rstrip("/")
        if self.bucket:
            import boto3
            self.s3 = boto3.client(
                "s3",
                endpoint_url=os.environ.get("POTD_S3_ENDPOINT") or None,
                aws_access_key_id=os.environ["POTD_S3_ACCESS_KEY_ID"],
                aws_secret_access_key=os.environ["POTD_S3_SECRET_ACCESS_KEY"],
                region_name=os.environ.get("POTD_S3_REGION", "auto"),
            )
        self.site = ROOT / "site"

    def key(self, name: str) -> str:
        return f"{self.prefix}/{name}" if self.prefix else name

    def url(self, name: str) -> str:
        return f"{self.base_url}/{self.key(name)}" if self.bucket else f"{self.base_url}/{name}"

    def put(self, name: str, local: Path, content_type: str) -> None:
        if self.bucket:
            self.s3.upload_file(str(local), self.bucket, self.key(name),
                                ExtraArgs={"ContentType": content_type, "CacheControl": "max-age=300"})
        else:
            dest = self.site / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(local.read_bytes())

    def delete(self, name: str) -> None:
        if self.bucket:
            self.s3.delete_object(Bucket=self.bucket, Key=self.key(name))
        else:
            (self.site / name).unlink(missing_ok=True)


FEED_DESCRIPTION = (
    "The critical care Paper of the Day picked by Critical Care Reviews "
    "(criticalcarereviews.com), plus a few extra papers, read aloud in full: the title, the "
    "journal and the whole manuscript text. Figures, tables, author lists and references "
    "are left out. Each episode credits the authors and links to the original paper, which "
    "remains the authoritative version. This is an unofficial listening feed, not "
    "affiliated with Critical Care Reviews, the authors or the publishers. The voice is "
    "computer generated, so check doses and numbers against the paper.")


def show_notes(ep: dict) -> str:
    """HTML show notes: credit and link for the paper."""
    from html import escape as h
    doi = f"https://doi.org/{ep['doi']}" if str(ep["doi"]).startswith("10.") else ""
    cite = ", ".join(x for x in (ep.get("authors"), ep.get("journal"), str(ep.get("year") or "")) if x)
    parts = [f"<p><b>{h(ep['title'])}</b></p>"]
    if cite:
        parts.append(f"<p>{h(cite)}</p>")
    if doi:
        parts.append(f'<p>Original paper: <a href="{doi}">{doi}</a></p>')
    lic = ep.get("license")
    if lic and lic.get("url"):
        parts.append(f'<p>Licence: <a href="{h(lic["url"])}">{h(lic["name"])}</a>. '
                     "This reading leaves out figures, tables and references.</p>")
    elif lic:
        parts.append(f"<p>Licence: {h(lic['name'])}.</p>")
    if ep.get("kind", "daily") == "daily":
        parts.append(f'<p>Chosen as a <a href="{POTD_URL}">Critical Care Reviews Paper of the Day</a>.</p>')
    parts.append("<p>Read aloud in full by a computer voice. Figures, tables and references are "
                 "left out, and the chapters follow the paper's sections. All rights in the paper "
                 "stay with its authors and publisher.</p>")
    return "".join(parts)


def build_feed(state: dict, pub: Publisher) -> str:
    title = os.environ.get("POTD_FEED_TITLE", "Critical Care Paper of the Day")
    items = []
    for ep in sorted(state["episodes"], key=lambda e: email.utils.parsedate_to_datetime(e["published"]), reverse=True):
        desc = show_notes(ep)
        items.append(f"""    <item>
      <title>{escape(ep['episode_title'])}</title>
      <description>{escape(desc)}</description>
      <link>https://doi.org/{escape(ep['doi'])}</link>
      <guid isPermaLink="false">{escape(ep['guid'])}</guid>
      <pubDate>{ep['published']}</pubDate>
      <enclosure url="{escape(pub.url(ep['file']))}" length="{ep['bytes']}" type="audio/mpeg"/>
      <itunes:duration>{int(ep['seconds'])}</itunes:duration>
    </item>""")
    # The newest episode's date, so a run with nothing new builds an identical feed.
    now = max((e["published"] for e in state["episodes"]),
              key=email.utils.parsedate_to_datetime, default=email.utils.formatdate(usegmt=True))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>{escape(title)}</title>
    <link>{escape(POTD_URL)}</link>
    <description>{escape(FEED_DESCRIPTION)}</description>
    <language>en</language>
    <image><url>{escape(pub.url(cover_name()))}</url><title>{escape(title)}</title><link>{escape(POTD_URL)}</link></image>
    <itunes:image href="{escape(pub.url(cover_name()))}"/>
    <itunes:summary>{escape(FEED_DESCRIPTION)}</itunes:summary>
    <itunes:category text="Science"><itunes:category text="Medicine"/></itunes:category>
    <lastBuildDate>{now}</lastBuildDate>
    <itunes:block>Yes</itunes:block>
    <itunes:explicit>false</itunes:explicit>
    <itunes:author>Critical Care Paper of the Day</itunes:author>
{chr(10).join(items)}
  </channel>
</rss>
"""


# ---------------------------------------------------------------------- run

def pdf_identity(pdf: bytes) -> tuple[str | None, str]:
    """(DOI, title) guessed from a PDF's first page."""
    import pymupdf
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    first = doc[0].get_text() if len(doc) else ""
    doi = None
    for m in re.finditer(r"10\.\d{4,9}/[^\s\"<>\]\[]+", first):
        cand = norm_doi(m.group(0)).rstrip(").,;")
        meta = crossref_meta(cand)
        words = [w for w in re.findall(r"[a-z]{4,}", meta["title"].lower())][:8]
        page = first.lower()
        if words and sum(w in page for w in words) >= 0.6 * len(words):
            doi = cand
            break
    title = (doc.metadata or {}).get("title") or ""
    if len(title) < 15:
        # Largest text on page 1.
        spans = [(sp["size"], sp["text"].strip()) for b in doc[0].get_text("dict")["blocks"]
                 for l in b.get("lines", []) for sp in l["spans"] if sp["text"].strip()] if len(doc) else []
        if spans:
            top = max(sz for sz, _ in spans)
            title = " ".join(t for sz, t in spans if sz >= top - 0.5)
    return doi, re.sub(r"\s+", " ", title).strip() or "Uploaded paper"


class NeedsPDF(Exception):
    def __init__(self, meta: dict):
        super().__init__("no openly available full text")
        self.meta = meta


def note_needs_pdf(state: dict, meta: dict) -> None:
    need = state.setdefault("needs_pdf", [])
    if not any(n["doi"] == meta["doi"] for n in need):
        need.append({"doi": meta["doi"], "title": meta["title"], "journal": meta.get("journal", "")})
        print(f"  needs a PDF: {meta['title']} (https://doi.org/{meta['doi']})")


def github_issues(state: dict) -> None:
    """On GitHub Actions, open an issue for each paper that needs a PDF (GitHub
    notifies the repo owner), and close it once the episode exists."""
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (token and repo):
        return
    api = f"https://api.github.com/repos/{repo}/issues"
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    for n in state.get("needs_pdf", []):
        if n.get("issue"):
            continue
        body = (f"Today's Paper of the Day has no openly available full text, so no episode was made.\n\n"
                f"**{n['title']}**  \n{n['journal']}  \nhttps://doi.org/{n['doi']}\n\n"
                "Send the PDF to Claude in your Critical Care Reviews project, or upload it to `inbox/` "
                "in this repo (that folder is public). The episode is made and this issue closes when it arrives.")
        try:
            r = requests.post(api, headers=h, timeout=30,
                              json={"title": f"PDF needed: {n['title']}"[:250], "body": body})
            r.raise_for_status()
            n["issue"] = r.json()["number"]
        except Exception as e:
            print(f"  could not open issue: {e}", file=sys.stderr)
    for num in state.pop("issues_to_close", []):
        try:
            requests.patch(f"{api}/{num}", headers=h, timeout=30, json={"state": "closed"})
        except Exception:
            pass


def make_episode(doi: str | None, state: dict, pub: Publisher, workdir: Path,
                 forced_pdf: Path | None = None, kind: str = "daily",
                 script_text: str | None = None) -> dict:
    if script_text is not None:
        # A narration you prepared yourself (e.g. transcribed from screenshots).
        first = script_text.strip().split("\n", 1)[0].rstrip(".")
        meta = crossref_meta(doi) if doi else {"doi": None, "title": first, "authors": "",
                                               "journal": "", "year": ""}
        key = doi or "text-" + hashlib.sha1(script_text.encode()).hexdigest()[:10]
        return _finish_episode(key, meta, script_text, "your text", True, "", state, pub, workdir, kind)
    if doi:
        meta = crossref_meta(doi)
    else:
        _, title = pdf_identity(forced_pdf.read_bytes())
        meta = {"doi": None, "title": title, "authors": "", "journal": "", "year": ""}
    key = doi or "upload-" + hashlib.sha1(forced_pdf.read_bytes()).hexdigest()[:10]
    print(f"Paper: {meta['title']} ({key})")
    pdf, source = find_full_text(doi, meta, forced_pdf)
    note = ""
    full = True
    if meta.get("jats"):
        from free_text import jats_script
        script = jats_script(meta["jats"])
        source = meta.get("jats_url", source)
    elif meta.get("html_script") and not forced_pdf:
        script, source = meta["html_script"], meta["html_url"]
    elif pdf and os.environ.get("ANTHROPIC_API_KEY"):
        script = make_script(pdf, meta)
        src_words = pdf_word_count(pdf)
        if src_words and len(script.split()) < 0.5 * src_words:
            note = (f"Check: the narration has {len(script.split())} words and the PDF about "
                    f"{src_words}; parts may be missing.")
            print("  " + note)
    elif pdf:
        from free_text import layout_pdf_script, pdf_script
        try:
            tmp = workdir / "current.pdf"
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(pdf)
            script = layout_pdf_script(str(tmp), meta["title"], meta["journal"])
            tmp.unlink()
            if len(script.split()) < 800:
                raise RuntimeError("too little text found")
        except Exception as e:
            print(f"  layout reader failed ({e}); using plain text extraction")
            head = f"{meta['title']}.\n\n" + (f"{meta['journal']}.\n\n" if meta["journal"] else "")
            script = head + pdf_script(pdf)
    else:
        # No abstract-only episodes: ask for the full document instead.
        raise NeedsPDF(meta)
    return _finish_episode(key, meta, script, source, full, note, state, pub, workdir, kind)


# Set by `add --license` when the publisher's metadata leaves the licence out.
LICENSE_OVERRIDE: str | None = None
PRIVATE_ROUTING = os.environ.get("POTD_PRIVATE_ROUTING", "1") != "0"


def is_open(lic: dict | None) -> bool:
    """Only Creative Commons papers go on the public feed."""
    return bool(lic and "creativecommons.org" in (lic.get("url") or ""))


def _hold_private(key, meta, mp3, seconds, state, workdir) -> dict:
    """A paper without an open licence: never published here. Its audio and
    details wait in build/private/ for tools/send_private.sh, which adds them to
    your private feed (its address is kept out of this public repository)."""
    out = workdir / "private"
    out.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", key.lower())[:80].strip("-")
    shutil.copyfile(mp3, out / f"{slug}.mp3")
    info = {"doi": key if str(key).startswith("10.") else "", "title": meta["title"],
            "authors": meta.get("authors", ""), "journal": meta.get("journal", ""),
            "year": str(meta.get("year") or ""),
            "date": dt.datetime.now(dt.timezone.utc).date().isoformat()}
    (out / f"{slug}.json").write_text(json.dumps(info, ensure_ascii=False))
    state.setdefault("private", []).append({"doi": key, "title": meta["title"], "sent": False})
    print(f"  not openly licensed: kept off the public feed and held for the private feed ({seconds / 60:.0f} min)")
    return {}


def _finish_episode(key, meta, script, source, full, note, state, pub, workdir, kind) -> dict:
    need = state.get("needs_pdf", [])
    for n in [n for n in need if n["doi"] == key]:
        need.remove(n)
        kind = "daily"  # a missed Paper of the Day, now with its full text
        if n.get("issue"):
            state.setdefault("issues_to_close", []).append(n["issue"])
    slug = re.sub(r"[^a-z0-9]+", "-", key.lower())[:80].strip("-")
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    fname = f"episodes/{stamp}-{slug}{'' if full else '-abstract'}.mp3"
    (workdir / "scripts").mkdir(parents=True, exist_ok=True)
    (workdir / "scripts" / f"{slug}.txt").write_text(script)
    mp3 = workdir / fname
    seconds = tts(script, mp3)
    if LICENSE_OVERRIDE:
        meta["license"] = license_from_urls([LICENSE_OVERRIDE]) or {"name": LICENSE_OVERRIDE}
    if PRIVATE_ROUTING and not is_open(meta.get("license")):
        return _hold_private(key, meta, mp3, seconds, state, workdir)
    pub.put(fname, mp3, "audio/mpeg")
    ep = {
        "doi": key, "title": meta["title"], "authors": meta["authors"],
        "journal": meta["journal"], "year": meta["year"], "kind": kind,
        "episode_title": ("" if full else "[Abstract only] ") + meta["title"],
        "guid": f"{key}#{'full' if full else 'abstract'}",
        "file": fname, "bytes": mp3.stat().st_size, "seconds": seconds,
        "published": email.utils.formatdate(usegmt=True),
        "source": source, "full_text": full, "note": note,
        "license": meta.get("license"),
    }
    # A new episode replaces an earlier one for the same paper.
    for old in [e for e in state["episodes"] if e["doi"] == key]:
        state["episodes"].remove(old)
        ep["kind"] = old.get("kind", kind) if kind == "daily" else kind
        if old["file"] != fname:
            pub.delete(old["file"])
    state["episodes"].append(ep)
    print(f"  episode: {fname}, {seconds / 60:.0f} min ({'full text' if full else 'abstract only'})")
    return ep


def prune(state: dict, pub: Publisher) -> None:
    """Daily papers and your own papers are kept separately, so a backlog never
    pushes out the daily episodes and the daily episodes never push out yours."""
    limits = {"daily": KEEP_EPISODES, "extra": KEEP_EXTRAS}
    for kind, limit in limits.items():
        eps = sorted((e for e in state["episodes"] if e.get("kind", "daily") == kind),
                     key=lambda e: email.utils.parsedate_to_datetime(e["published"]))
        while len(eps) > limit:
            old = eps.pop(0)
            pub.delete(old["file"])
            state["episodes"].remove(old)


def add(args) -> None:
    """Extra episodes for papers you choose: PDFs, DOIs, or links."""
    state = load_state()
    pub = Publisher()
    workdir = ROOT / "build"
    for item in args.items:
        try:
            path = Path(item)
            if path.exists() and path.suffix.lower() == ".txt":
                make_episode(norm_doi(args.doi) if args.doi else None, state, pub, workdir,
                             kind="extra", script_text=path.read_text())
            elif path.exists():
                pdf = path.read_bytes()
                if not is_pdf(pdf):
                    raise RuntimeError(f"{item} is not a PDF")
                doi, _ = pdf_identity(pdf)
                make_episode(doi, state, pub, workdir, forced_pdf=path, kind="extra")
            else:
                m = re.search(r"10\.\d{4,9}/\S+", item)
                if m:
                    make_episode(norm_doi(m.group(0)), state, pub, workdir, kind="extra")
                else:
                    pdf = try_pdf(item)
                    if not pdf:
                        raise RuntimeError(f"could not get a PDF from {item}")
                    tmp = workdir / "download.pdf"
                    tmp.parent.mkdir(parents=True, exist_ok=True)
                    tmp.write_bytes(pdf)
                    doi, _ = pdf_identity(pdf)
                    make_episode(doi, state, pub, workdir, forced_pdf=tmp, kind="extra")
        except Exception as e:
            print(f"FAILED {item}: {e}", file=sys.stderr)
        save_state(state)
        publish_feed(state, pub, workdir)
    prune(state, pub)
    save_state(state)
    publish_feed(state, pub, workdir)
    print(f"Feed: {pub.url('feed.xml')}")


def run(args) -> None:
    state = load_state()
    pub = Publisher()
    workdir = ROOT / "build"
    done = {e["doi"]: e for e in state["episodes"]}
    done.update({p["doi"]: p for p in state.get("private", [])})

    todo: list[tuple[str, Path | None]] = []
    if args.doi:
        todo = [(norm_doi(args.doi), None)]
    else:
        # PDFs you uploaded: matched by DOI, otherwise given to the most recent
        # papers that are waiting for a PDF, newest first.
        abstract_only = list(reversed(state.get("needs_pdf", [])))
        for e in list(abstract_only):
            p = inbox_pdf(e["doi"])
            if p:
                todo.append((e["doi"], p))
                abstract_only.remove(e)
        for p in unmatched_inbox_pdfs():
            if any(p == t[1] for t in todo) or not abstract_only:
                continue
            todo.append((abstract_only.pop(0)["doi"], p))
        # Newest unseen papers (at most 3, so a missed day is caught up).
        recent = latest_potd_dois(limit=max(7, args.backfill or 0))
        if args.backfill:
            recent = recent[:args.backfill]
        # Papers already waiting for a PDF don't use up the catch-up slots.
        waiting = {n["doi"] for n in state.get("needs_pdf", [])}
        new = [d for d in recent if d not in done and d not in waiting]
        catch_up = args.backfill or (3 if state["episodes"] else 1)  # first run: just today's paper
        todo += [(d, None) for d in reversed(new[:catch_up])]

    if not todo:
        print("Nothing new today.")
    for doi, pdf_path in todo:
        try:
            make_episode(doi, state, pub, workdir, pdf_path,
                         kind="extra" if args.doi else "daily")
        except NeedsPDF as e:
            note_needs_pdf(state, e.meta)
        except Exception as e:
            print(f"FAILED {doi}: {e}", file=sys.stderr)
            if args.doi:
                raise
        save_state(state)
        publish_feed(state, pub, workdir)  # each finished episode goes out right away

    prune(state, pub)
    github_issues(state)
    save_state(state)

    publish_feed(state, pub, workdir)
    print(f"Feed: {pub.url('feed.xml')}")


def cover_name() -> str:
    """Cover file name changes with the picture, so podcast apps fetch a new one."""
    f = ROOT / "assets" / "cover.jpg"
    return f"cover-{hashlib.sha1(f.read_bytes()).hexdigest()[:8]}.jpg" if f.exists() else "cover.jpg"


def lic_html(ep: dict) -> str:
    from html import escape as h
    lic = ep.get("license") or {}
    if lic.get("url"):
        return f'<a href="{h(lic["url"])}">{h(lic["name"])}</a> &middot; '
    return "All rights reserved &middot; " if lic else ""


def build_page(state: dict, pub: Publisher) -> str:
    """A web page for the feed: what it is, how to subscribe, and the papers."""
    from html import escape as h
    title = os.environ.get("POTD_PAGE_TITLE", "Critical Care Paper of the Day")
    feed = pub.url("feed.xml")
    rows = []
    for ep in sorted(state["episodes"], key=lambda e: email.utils.parsedate_to_datetime(e["published"]), reverse=True):
        when = email.utils.parsedate_to_datetime(ep["published"]).strftime("%-d %b %Y")
        cite = ", ".join(x for x in (ep.get("authors"), ep.get("journal"), str(ep.get("year") or "")) if x)
        link = f"https://doi.org/{ep['doi']}" if str(ep["doi"]).startswith("10.") else ""
        name = f'<a href="{link}">{h(ep["title"])}</a>' if link else h(ep["title"])
        rows.append(f"<li><b>{name}</b><br><small>{h(cite)} &middot; {when} &middot; "
                    f"{int(ep['seconds'] // 60)} min &middot; {lic_html(ep)}<a href=\"{h(pub.url(ep['file']))}\">mp3</a></small></li>")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{h(title)}</title>
<link rel="alternate" type="application/rss+xml" title="{h(title)}" href="{h(feed)}">
<style>
body{{font:17px/1.5 -apple-system,system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;color:#13213a}}
header{{display:flex;gap:1.25rem;align-items:center}} header img{{width:9rem;border-radius:12px}}
code{{background:#eef2f7;padding:.15rem .35rem;border-radius:4px;word-break:break-all}}
li{{margin:.7rem 0}} small{{color:#566}} a{{color:#0b6e63}}
</style></head><body>
<header><img src="{h(pub.url(cover_name()))}" alt=""><h1>{h(title)}</h1></header>
<p>{h(FEED_DESCRIPTION)}</p>
<h2>Subscribe</h2>
<p>Copy this address into your podcast app (in Overcast: <b>+</b>, then <b>Add URL</b>; in Apple Podcasts: <b>Library</b>, <b>&hellip;</b>, <b>Follow a Show by URL</b>):</p>
<p><code>{h(feed)}</code></p>
<h2>Episodes</h2>
<ul>{"".join(rows)}</ul>
</body></html>
"""


def publish_feed(state: dict, pub: Publisher, workdir: Path) -> None:
    cover = ROOT / "assets" / "cover.jpg"
    if cover.exists():
        pub.put(cover_name(), cover, "image/jpeg")
    page = workdir / "index.html"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(build_page(state, pub))
    pub.put("index.html", page, "text/html")
    feed = workdir / "feed.xml"
    feed.parent.mkdir(parents=True, exist_ok=True)
    feed.write_text(build_feed(state, pub))
    pub.put("feed.xml", feed, "application/rss+xml")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--doi")
    r.add_argument("--backfill", type=int, help="make episodes for the last N Papers of the Day")
    a = sub.add_parser("add", help="episodes for your own papers: PDF files, DOIs or links")
    a.add_argument("items", nargs="+")
    a.add_argument("--doi", help="DOI for a .txt narration you supply")
    a.add_argument("--license", help="the paper's Creative Commons licence URL, if its metadata lacks one")
    s = sub.add_parser("script")
    s.add_argument("--pdf", required=True)
    s.add_argument("--out", required=True)
    t = sub.add_parser("tts")
    t.add_argument("--text", required=True)
    t.add_argument("--out", required=True)
    t.add_argument("--voice", default=VOICE)
    args = ap.parse_args()
    if args.cmd == "run":
        run(args)
    elif args.cmd == "add":
        global LICENSE_OVERRIDE
        LICENSE_OVERRIDE = args.license
        add(args)
    elif args.cmd == "script":
        Path(args.out).write_text(make_script(Path(args.pdf).read_bytes(), {}))
    elif args.cmd == "tts":
        secs = tts(Path(args.text).read_text(), Path(args.out), args.voice)
        print(f"{secs / 60:.1f} minutes")


if __name__ == "__main__":
    main()
