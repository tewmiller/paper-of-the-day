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


# ------------------------------------------------------- PDF via layout model

STOP_HEADINGS = re.compile(
    r"^(references|bibliography|acknowledg|declaration|conflicts? of interest|competing interest|"
    r"funding|author contribution|orcid|supplementa|data availability|ethic|mcqs?|appendix|"
    r"abbreviations|disclosures?|correspondence|single best answer|multiple choice|self.assessment|"
    r"further reading|learning objectives|additional information|peer review|publisher|ai statement|use of (generative )?ai|authors?['’]? contributions?|artificial intelligence|"
    r"\w*\s*(disclosure|dsiclosure)|"
    r"rights and permissions|open access|cite this)", re.I)
HARD_STOP = re.compile(r"^(single best answer|multiple choice|mcqs?\b|self.assessment|suggested reading|further reading)", re.I)
REFERENCE = re.compile(r"^\d{1,3}\.\s+(\S.*(\(\d{4}\)|\b(19|20)\d{2}\s*;|et al\.)|[A-Z][\w'’-]+,?\s+[A-Z]{1,3}\b[.,])")
REF_TAIL = re.compile(r"\((19|20)\d{2}\)|\b(19|20)\d{2}\s*;|\d+\s*[–-]\s*\d+")
BACK_MATTER = re.compile(r"©|Springer Nature|Elsevier|All rights reserved|licen[cs]e|Published online|"
                         r"Received:|Accepted:|reprints and permissions", re.I)
CAPTION = re.compile(r"^(fig\.?|figure|table|box|supplementa\w*)\s*S?\d+", re.I)


def layout_pdf_script(pdf_path: str, title: str, journal: str) -> str:
    """Reading-order text from a PDF using pymupdf4llm (handles columns, drops
    running headers). Keeps the abstract and body; drops front matter, figures,
    tables, captions, references and back matter."""
    import pymupdf4llm

    md = pymupdf4llm.to_markdown(pdf_path, ignore_images=True, table_strategy="lines_strict")
    md = re.sub(r"<sup>.*?</sup>", "", md)
    md = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", md)       # links -> text
    lines = md.split("\n")
    # Running headers/footers repeat on many pages.
    counts = Counter(re.sub(r"\d+", "#", re.sub(r"[#*_`]+", "", l).strip().lower()) for l in lines if l.strip())
    repeated = {k for k, v in counts.items() if v >= 3 and len(k) < 120}
    out, started, skip_next, skip_block, skip_refs, hard_stop, in_ref = [], False, False, False, False, False, False
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("|"):  # markdown table rows
            continue
        heading = line.startswith("#")
        text = re.sub(r"[#*_`]+", "", line).strip()
        text = re.sub(r"\s+", " ", re.sub(r"</?mark>", "", text.replace("\ufffd", ""))).strip()
        if line.lstrip().startswith("#") and re.search(r"[a-z][A-Z]|^[A-Za-z] [a-z]|\b[b-z] [a-z]", text):
            # Small-caps headings come out as "I ntroductIon": rejoin and fix case.
            text = re.sub(r"\b([b-z]) (?=[a-z])", r"\1", re.sub(r"\b([A-Z]) (?=[A-Za-z])", r"\1", text)).lower()
            text = text[:1].upper() + text[1:]
        if not text:
            continue
        if re.sub(r"\d+", "#", text.lower()) in repeated:
            continue
        if skip_next and not heading:
            skip_next = False
            continue
        skip_next = False
        if re.match(r"^(keywords?|key words|corresponding author)\b", text, re.I) or "@" in text:
            skip_next = heading
            continue
        if heading:
            skip_block = False
            if re.match(r"^(sections|contents|in this article)$", text, re.I):
                skip_block = True  # table of contents
                continue
            if HARD_STOP.match(text):
                hard_stop = True
            if hard_stop:
                continue
            if STOP_HEADINGS.match(text):
                # References and back matter are skipped, but in multi-column
                # layouts a real section (e.g. Conclusions) can come after them.
                skip_refs = True
                continue
            skip_refs = False
            if not started and re.match(r"^(abstract|summary|key points|introduction|background)\b", text, re.I):
                started = True
            if started:
                out.append(text.rstrip(".:") + ".")
            continue
        if skip_refs or hard_stop:
            continue
        if skip_block and (len(text) < 120 or "1Clinic" in text or re.search(r"University|Department", text)):
            continue  # table-of-contents entries (real paragraphs inside it are kept)
        text = re.sub(r"^[-•·▪●◦\s]+", "", text)
        if not text:
            continue
        if not started:
            if re.match(r"^(abstract|summary)\b", text, re.I):
                started = True
                out.append("Abstract.")
                text = re.sub(r"^(abstract|summary)[:.\s]*", "", text, flags=re.I)
                if not text:
                    continue
            else:
                continue
        if REFERENCE.match(text):
            in_ref = True
            continue
        if in_ref and len(text) < 220 and (REF_TAIL.search(text) or not text.endswith(".")):
            continue  # continuation of a reference entry
        in_ref = False
        if re.search(r"joint first|co-first|contributed equally|first co-authors", text, re.I):
            continue
        if CAPTION.match(text) or BACK_MATTER.search(text) or re.fullmatch(r"\(?(19|20)\d{2}\)?\.?", text):
            continue
        if re.match(r"^\d+\s?[A-Z]", text) and re.search(
                r"University|Hospital|NHS|Trust|Institute|Department|Service|Ambulance|School|College|Centre|Center|Faculty|Division", text) \
                and len(text) < 250:
            continue  # author affiliations
        if re.match(r"^(keywords?|key words)\b", text, re.I):
            continue
        out.append(speakable(text))
    # Re-join paragraphs split across columns or pages.
    merged: list[str] = []
    for para in out:
        if merged and para[:1].islower() and not merged[-1].endswith((".", "?", "!", ":")):
            merged[-1] = merged[-1] + " " + para
        else:
            merged.append(para)
    head = [f"{title}."] + ([f"{journal}."] if journal else [])
    return "\n\n".join(head + merged + ["End of paper."])


def pmc_html_script(html: str, title: str, journal: str) -> str:
    """Narration from a PubMed Central article web page. Used for papers that
    are free to read in PMC but outside its open-access download set."""
    import lxml.html
    doc = lxml.html.fromstring(html)
    body = doc.xpath('//section[contains(@class,"main-article-body")]')
    if not body:
        raise ValueError("no article body on the page")
    body = body[0]
    drop = ('.//figure | .//section[contains(concat(" ",@class," ")," tw ")] | .//table'
            ' | .//section[contains(@class,"ref-list")] | .//section[contains(@class,"back")]'
            ' | .//*[contains(@class,"caption")] | .//sup | .//a[starts-with(@href,"#B")]'
            ' | .//a[starts-with(@href,"#R")] | .//section[contains(@class,"kwd-group")]'
            ' | .//section[contains(@class,"fn-group")] | .//section[contains(@class,"suppmat")]')
    for el in body.xpath(drop):
        el.drop_tree()
    out = [f"{title}.", f"{journal}." if journal else ""]
    for el in body.iter("h2", "h3", "h4", "p", "li"):
        if el.tag == "p" and el.getparent() is not None and el.getparent().tag == "li":
            continue
        text = re.sub(r"\s+", " ", el.text_content()).strip()
        text = re.sub(r"\(\s*[,;–-]*\s*\)|\[\s*[,;–-]*\s*\]", "", text)
        text = re.sub(r"\s+([.,;:])", r"\1", text).strip()
        if not text:
            continue
        if el.tag in ("h2", "h3", "h4"):
            if STOP_HEADINGS.match(text) or re.match(r"(author )?biograph|contributor information|associated data", text, re.I):
                break
            text = text.rstrip(".") + "."
            if text.isupper():
                text = text.capitalize()
        out.append(speakable(text))
    out.append("End of paper.")
    return "\n\n".join(t for t in out if t)
