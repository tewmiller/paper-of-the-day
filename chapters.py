"""Chapters by paper section (ID3 CHAP/CTOC frames, which Overcast and most
podcast apps show as a chapter list)."""
import re
from pathlib import Path


def is_heading(par: str) -> bool:
    p = par.strip()
    if not p or len(p) > 90 or not p.endswith(".") or p.startswith(("(", "[", "•", "-")):
        return False
    # Short sentences are not headings: they have a verb or start like prose.
    if re.search(r"\b(is|are|was|were|has|have|had|include[sd]?|described|warrants?|can|may|should|will)\b", p) \
            or re.match(r"(There|These|This|It|We|A number|In this|Below|Other)\b", p):
        return False
    words = p.split()
    if len(p) < 4 or len(words) > 12 or p.lower().startswith("end of paper"):
        return False
    body = p[:-1]
    return ". " not in body and not re.match(r"^[\d\W]+$", body)


def sections(script: str) -> list[tuple[str, str]]:
    """(chapter title, text) pairs. The first chapter holds the title and
    journal; each heading starts a new chapter."""
    pars = [p.strip() for p in script.split("\n") if p.strip()]
    out: list[list] = [["Title", []]]
    for i, p in enumerate(pars):
        if i > 1 and is_heading(p) and i + 1 < len(pars):
            t = p.rstrip(".:")
            out.append([t.capitalize() if t.isupper() else t, [p]])
        else:
            out[-1][1].append(p)
    # Merge chapters with almost no text (e.g. a heading straight before a sub-heading).
    merged: list[list] = []
    for title, ps in out:
        if merged and len(" ".join(merged[-1][1]).split()) < 25 and merged[-1][0] != "Title":
            merged[-1][1].extend(ps)
        else:
            merged.append([title, ps])
    return [(t, "\n".join(ps)) for t, ps in merged]


def write_chapters(mp3: Path, chapters: list[tuple[float, str]], total: float) -> None:
    from mutagen.id3 import ID3, CHAP, CTOC, TIT2, CTOCFlags, ID3NoHeaderError
    try:
        tags = ID3(str(mp3))
    except ID3NoHeaderError:
        tags = ID3()
    tags.delall("CHAP")
    tags.delall("CTOC")
    ids = []
    for i, (start, title) in enumerate(chapters):
        end = chapters[i + 1][0] if i + 1 < len(chapters) else total
        cid = f"ch{i}"
        ids.append(cid)
        tags.add(CHAP(element_id=cid, start_time=int(start * 1000), end_time=int(end * 1000),
                      sub_frames=[TIT2(text=[title[:120]])]))
    tags.add(CTOC(element_id="toc", flags=CTOCFlags.TOP_LEVEL | CTOCFlags.ORDERED,
                  child_element_ids=ids, sub_frames=[TIT2(text=["Sections"])]))
    tags.save(str(mp3), v2_version=3)
