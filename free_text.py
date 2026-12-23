"""Free narration scripts without an LLM.

- JATS XML (PubMed Central open-access papers): clean structured text, figure
  captions plus the publisher's alt-text description when present, and tables
  read row by row.
- PDF (anything else): text extraction with headers, footers, references and
  citation numbers removed. Figure and table captions are read where they sit.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter

SPOKEN = [
    ("≥", " greater than or equal to "), ("≤", " less than or equal to "),
    ("±", " plus or minus "), ("<", " less than "), (">", " greater than "),
    ("×", " times "), ("→", " to "), ("~", " approximately "),
    ("α", "alpha"), ("β", "beta"), ("γ", "gamma"), ("δ", "delta"), ("Δ", "delta "),
    ("κ", "kappa"), ("λ", "lambda"), ("μ", "micro"), ("σ", "sigma"), ("χ2", "chi-squared"),
    ("χ²", "chi-squared"), ("\u2009", " "), ("\u00a0", " "), ("–", " to ") ,
]
CITATION = re.compile(r"\s*\[\s*\d+(?:\s*[,–\-]\s*\d+)*\s*\]")
EMPTY_BRACKETS = re.compile(r"\s*[\[(]\s*[,;–\-\s]*[\])]")


def speakable(text: str) -> str:
    text = re.sub("\u00ad\\s*", "", text).replace("\u200b", "")
    text = CITATION.sub("", text)
    text = EMPTY_BRACKETS.sub("", text)
    # "1–3" between numbers reads as "1 to 3"; elsewhere an en dash is a pause.
    text = re.sub(r"(?<=\d)\s*–\s*(?=\d)", " to ", text)
    text = text.replace("–", ", ").replace("—", ", ")
    for a, b in SPOKEN:
        text = text.replace(a, b)
    text = re.sub(r"\s+([,.;:])", r"\1", text)
    return re.sub(r"[ \t]+", " ", text).strip()


# ----------------------------------------------------------------------- JATS

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


SKIP_INLINE = {"fig", "table-wrap", "fig-group", "table-wrap-group", "disp-formula",
               "supplementary-material", "alternatives"}


def _text(el, skip=SKIP_INLINE) -> str:
    out = []
    if el.text:
        out.append(el.text)
    for ch in el:
        t = _local(ch.tag)
        if t == "xref" and ch.get("ref-type") in ("bibr", "fn"):
            pass
        elif t in skip:
            pass
        else:
            out.append(_text(ch, skip))
        if ch.tail:
            out.append(ch.tail)
    return "".join(out)


def _fig(el) -> list[str]:
    label = _text(el.find("label")) if el.find("label") is not None else "Figure"
    label = re.sub(r"^Fig\.?", "Figure", label.strip())
    cap = el.find("caption")
    caption = " ".join(_text(p) for p in cap.iter() if _local(p.tag) in ("title", "p")) if cap is not None else ""
    out = [f"{label}.", speakable(caption)]
    alt = el.find("alt-text")
    if alt is not None and _text(alt).strip():
        out.append("Description: " + speakable(_text(alt)))
    out.append("End of figure.")
    return out


def _table(el) -> list[str]:
    label = _text(el.find("label")) if el.find("label") is not None else "Table"
    cap = el.find("caption")
    caption = " ".join(_text(p) for p in cap.iter() if _local(p.tag) in ("title", "p")) if cap is not None else ""
    out = [f"{label.strip()}.", speakable(caption)]
    for tbl in el.iter():
        if _local(tbl.tag) != "table":
            continue
        headers: list[str] = []
        thead = next((x for x in tbl if _local(x.tag) == "thead"), None)
        if thead is not None:
            rows = [r for r in thead.iter() if _local(r.tag) == "tr"]
            if rows:
                headers = [speakable(_text(c)) for c in rows[-1] if _local(c.tag) in ("th", "td")]
        body_rows = [r for b in tbl if _local(b.tag) == "tbody" for r in b if _local(r.tag) == "tr"]
        if not body_rows:
            body_rows = [r for r in tbl if _local(r.tag) == "tr"]
        for i, r in enumerate(body_rows, 1):
            cells = [speakable(_text(c)) for c in r if _local(c.tag) in ("th", "td")]
            parts = []
            for j, c in enumerate(cells):
                if not c:
                    continue
                h = headers[j] if j < len(headers) and j > 0 else ""
                parts.append(f"{h}: {c}" if h else c)
            if parts:
                out.append(f"Row {i}. " + ". ".join(parts) + ".")
    foot = el.find("table-wrap-foot")
    if foot is not None:
        out.append(speakable(_text(foot)))
    out.append("End of table.")
    return out


def _floats(el):
    for d in el.iter():
        if _local(d.tag) in ("fig", "table-wrap") and d is not el:
            yield d


def _walk(el, out: list[str], level: int = 0) -> None:
    for ch in el:
        t = _local(ch.tag)
        if t == "sec":
            if ch.get("sec-type") in ("supplementary-material",):
                continue
            title = ch.find("title")
            if title is not None and _text(title).strip():
                out.append(speakable(_text(title)).rstrip(".") + ".")
            _walk(ch, out, level + 1)
        elif t == "p":
            txt = speakable(_text(ch))
            if txt:
                out.append(txt)
        elif t in ("fig", "table-wrap"):
            pass  # figures, tables and captions are not read
        elif t in ("list",):
            for item in ch.iter():
                if _local(item.tag) == "list-item":
                    out.append(speakable(_text(item)))
        elif t in ("boxed-text",):
            _walk(ch, out, level)


def jats_script(xml: bytes) -> str:
    root = ET.fromstring(xml)
    out: list[str] = []
    find = lambda tag: next((e for e in root.iter() if _local(e.tag) == tag), None)
    title = find("article-title")
    if title is not None:
        out.append(speakable(_text(title)) + ".")
    journal = find("journal-title")
    if journal is not None:
        out.append(speakable(_text(journal)) + ".")
    abstract = next((e for e in root.iter() if _local(e.tag) == "abstract" and not e.get("abstract-type")), None)
    if abstract is not None:
        out.append("Abstract.")
        secs = [s for s in abstract if _local(s.tag) == "sec"]
        if secs:
            for s in secs:
                t = s.find("title") if s.find("title") is not None else next((e for e in s if _local(e.tag) == "title"), None)
                body = " ".join(speakable(_text(p)) for p in s if _local(p.tag) == "p")
                out.append((speakable(_text(t)).rstrip(".") + ". " if t is not None else "") + body)
        else:
            out.extend(speakable(_text(p)) for p in abstract if _local(p.tag) == "p")
    body = find("body")
    if body is not None:
        _walk(body, out)
    # Back matter worth hearing (e.g. conclusions placed there); skip refs, acks, notes.
    back = find("back")
    if back is not None:
        for s in back:
            if _local(s.tag) == "sec" and (s.get("sec-type") or "") not in ("supplementary-material", "COI-statement", "data-availability", "ethics-statement"):
                title = s.find("title")
                tt = _text(title).lower() if title is not None else ""
                if any(k in tt for k in ("conclusion", "key point", "take-home", "take home")):
                    out.append(f"{speakable(_text(title))}.")
                    _walk(s, out, 1)
    out.append("End of paper.")
    return "\n\n".join(x for x in out if x.strip())


# ------------------------------------------------------------------------ PDF

BOILERPLATE = re.compile(
    r"@|licensed under a Creative Commons|Publisher.s Note|Received:|Accepted:|"
    r"©|Springer Nature|Elsevier|All rights reserved|doi\.org|Downloaded from|"
    r"Conflict of interest|Competing interests|Funding|Author contributions|Acknowledg",
    re.I)

def pdf_script(pdf: bytes, title: str = "") -> str:
    import pymupdf

    doc = pymupdf.open(stream=pdf, filetype="pdf")
    pages = []
    for page in doc:
        blocks = page.get_text("blocks", sort=True)
        pages.append([b[4].strip() for b in blocks if b[6] == 0 and b[4].strip()])

    # Lines repeated on many pages are running headers and footers.
    norm = lambda s: re.sub(r"\d+", "#", s.strip().lower())
    counts = Counter(norm(b) for p in pages for b in set(p))
    repeated = {k for k, v in counts.items() if v >= max(3, len(pages) // 2)}

    paras: list[str] = []
    for p in pages:
        for b in p:
            if norm(b) in repeated or re.fullmatch(r"[\d\s|/of Page]+", b):
                continue
            if BOILERPLATE.search(b):
                continue
            b = re.sub(r"-\n(?=[a-z])", "", b)
            b = re.sub(r"\s*\n\s*", " ", b)
            paras.append(b)

    # Stop at the reference list.
    for i in range(len(paras) - 1, 0, -1):
        if re.fullmatch(r"(references|bibliography|literature cited)", paras[i].strip().lower()):
            paras = paras[:i]
            break
    out = [speakable(p) for p in paras]
    # Figures, tables and their captions are not read.
    out = [p for p in out if len(p) > 1 and not re.match(r"^(Fig\.?|Figure|Table|Supplementary)\s*S?\d+", p)]
    out.append("End of paper.")
    return "\n\n".join(out)
