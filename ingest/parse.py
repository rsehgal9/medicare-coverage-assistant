"""Turn a raw Coverage API NCD response into an NCDDocument of heading-pathed sections.

The API already splits an NCD into fields; those are the top-level sections. The field
HTML is entity-escaped twice; we unescape it twice and render it to typed text blocks
(bold-only paragraph, list item, plain paragraph), keeping ordered-list labels (a., b., ...)
because policy text refers back to them. Sub-headings inside a field are then detected,
nested, and emitted as a heading_path per block, so chunk.py never has to infer structure.
"""
import html
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

import config

log = logging.getLogger(__name__)

# API field -> section heading, in document order. revision_history is left out on
# purpose: it describes past changes, and retrieving it would put superseded policy
# into answers. ama_statement is licensing boilerplate, not policy.
SECTION_FIELDS = [
    ("item_service_description", "Item/Service Description"),
    ("indications_limitations", "Indications and Limitations of Coverage"),
    ("reasons_for_denial", "Reasons for Denial"),
    ("other_text", "Other"),
    ("cross_reference", "Cross Reference"),
]


@dataclass
class Section:
    # Top-level section heading first, then every sub-heading above this block, in order,
    # e.g. ["Indications and Limitations of Coverage", "C. Contraindications and ...", "1. Contraindications"]
    heading_path: list[str]
    body: str


@dataclass
class NCDDocument:
    ncd_id: str  # display ID, e.g. "220.1": what people cite
    ncd_internal_id: str  # the API's internal ID, e.g. "176": what the API and MCD URLs take
    title: str
    version: str
    url: str
    effective_date: str | None  # ISO date; None when CMS has not posted one. Never inferred.
    effective_date_raw: str  # as CMS gave it, so a None is explainable
    is_retired: bool  # only the title says so; effective_end_date stays "N/A"
    superseded_by: str | None  # NCD ID named in the retirement note, if the regex finds one
    retirement_note_raw: str | None  # the sentence that says the NCD was retired or replaced
    sections: list[Section] = field(default_factory=list)


class _TextRenderer(HTMLParser):
    """Renders the small HTML subset CMS uses (p, br, strong, u, a, ol, ul, li, table) to
    (kind, text) blocks: "bold" for a bold-only paragraph outside a list, "list" for
    anything inside a list, "text" otherwise."""

    BLOCKS = {"p", "div", "table", "tr", "ol", "ul"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[tuple[str, str]] = []
        self.lists: list[list] = []  # stack of [list_type, counter]
        self.bold = 0
        self.para: list[str] = []  # text of the current block, to detect bold-only paragraphs
        self.para_bold: list[bool] = []

    def _flush(self):
        text = " ".join("".join(self.para).split())
        if text:
            all_bold = all(self.para_bold[i] for i, ch in enumerate(self.para) if ch.strip())
            kind = "list" if self.lists else "bold" if all_bold else "text"
            self.out.append((kind, text))
        self.para, self.para_bold = [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "strong" or tag == "b":
            self.bold += 1
        elif tag in ("ol", "ul"):
            self._flush()
            self.lists.append([attrs.get("type", "1") if tag == "ol" else "-", _start(attrs)])
        elif tag == "li":
            self._flush()
            kind, n = self.lists[-1] if self.lists else ("-", 1)
            if self.lists:
                self.lists[-1][1] += 1
            indent = "  " * (len(self.lists) - 1)
            self.para, self.para_bold = [indent + _label(kind, n) + " "], [False]
        elif tag == "br":
            self._flush()
        elif tag == "td" or tag == "th":
            if self.para:
                self.para.append(" | ")
                self.para_bold.append(False)
        elif tag in self.BLOCKS:
            self._flush()

    def handle_endtag(self, tag):
        if tag == "strong" or tag == "b":
            self.bold = max(0, self.bold - 1)
        elif tag in ("ol", "ul"):
            self._flush()
            if self.lists:
                self.lists.pop()
        elif tag == "li" or tag in self.BLOCKS:
            self._flush()

    def handle_data(self, data):
        for ch in data.replace("\xa0", " "):
            self.para.append(ch)
            self.para_bold.append(self.bold > 0)

    def blocks(self) -> list[tuple[str, str]]:
        self._flush()
        return self.out


_ROMAN = [(10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")]


def _to_roman(n: int) -> str:
    out = ""
    for value, numeral in _ROMAN:
        while n >= value:
            out, n = out + numeral, n - value
    return out


def _start(attrs: dict) -> int:
    # CMS writes start in the list's own style: start="a", start="i", start="1".
    start, kind = attrs.get("start", "1").lower(), attrs.get("type", "1").lower()
    if start.isdigit():
        return int(start)
    if kind == "i":
        return next((n for n in range(1, 40) if _to_roman(n) == start), 1)
    if kind == "a" and len(start) == 1 and start.isalpha():
        return ord(start) - ord("a") + 1
    return 1


def _label(kind: str, n: int) -> str:
    if kind == "-":
        return "-"
    if kind in ("a", "A"):
        letter = chr(ord("a") + n - 1)
        return f"{letter.upper() if kind == 'A' else letter}."
    if kind in ("i", "I"):
        numeral = _to_roman(n)
        return f"{numeral.upper() if kind == 'I' else numeral}."
    return f"{n}."


def html_to_blocks(raw: str) -> list[tuple[str, str]]:
    renderer = _TextRenderer()
    renderer.feed(html.unescape(raw))  # API escaping; the parser decodes the second level
    return renderer.blocks()


# --- Sub-headings ---
# Nesting follows the label shape CMS uses: "C." contains "1.", which contains "B.1." (in
# 220.6.17, "B.1."/"C.1" sit under "2. Initial Anti-Tumor Treatment Strategy"). A bold
# heading with no label is deepest, so it never becomes a parent.
_LABEL = re.compile(r"^(?:(?P<compound>[A-Z]\.\d{1,2}\.?)|(?P<letter>[A-Z]\.)|(?P<number>\d{1,2}\.))\s+(?=\S)")
_LEVELS = {"letter": 1, "number": 2, "compound": 3}
_UNLABELED_LEVEL = 4
_LABELED_HEADING_MAX_CHARS = 150
# Sentence punctuation anywhere after the label, end included: headings like
# "B.1. Initial Anti-Tumor Treatment Strategy Nationally Covered Indications" have none.
_SENTENCE_PUNCT = re.compile(r"[.;:!?](?=\s|$)")
_SPLIT_HYPHEN = re.compile(r"(\w)- (\w)")


def _heading_level(kind: str, text: str) -> int | None:
    """Heading level of a block, or None for body text.

    Bold-only paragraphs are headings. A plain paragraph is a heading only if it starts with
    a label, is short, and reads as a title rather than a sentence. Biased toward missing:
    a missed heading degrades to paragraph splitting, a false one fragments body text.
    List items are never headings; their a./b. labels are enumeration, not structure.
    """
    m = _LABEL.match(text)
    level = _LEVELS[m.lastgroup] if m else None
    if kind == "bold":
        return level or _UNLABELED_LEVEL
    if kind == "text" and m:
        rest = text[m.end():]
        if len(text) < _LABELED_HEADING_MAX_CHARS and not _SENTENCE_PUNCT.search(rest) and "|" not in rest:
            return level
    return None


def _clean_heading(text: str, ncd_id: str) -> str:
    text = " ".join(text.split())

    def join(m: re.Match) -> str:
        log.info("NCD %s heading hyphen: %r -> %r  in %r", ncd_id, m.group(0), m.group(1) + "-" + m.group(2), text)
        return m.group(1) + "-" + m.group(2)

    return _SPLIT_HYPHEN.sub(join, text)


def _sections(field_heading: str, blocks: list[tuple[str, str]], ncd_id: str) -> list[Section]:
    items = [(_heading_level(kind, text), text) for kind, text in blocks]

    # A heading with nothing under it and no deeper heading after it is a note, e.g.
    # "(This NCD last reviewed September 2004.)": demote it to body text. An empty parent
    # with real children ("C. Contraindications and Nationally Non-Covered Indications") stays.
    for i, (level, text) in enumerate(items):
        if level is None:
            continue
        nxt = items[i + 1][0] if i + 1 < len(items) else 0
        if nxt is not None and nxt <= level:
            items[i] = (None, text)

    sections: list[Section] = []
    stack: list[tuple[int, str]] = []  # open (level, heading) above the current block
    body: list[str] = []

    def flush():
        if body:
            sections.append(Section([field_heading] + [h for _, h in stack], "\n\n".join(body)))
            body.clear()

    for level, text in items:
        if level is None:
            body.append(text)
            continue
        flush()
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, _clean_heading(text, ncd_id)))
    flush()
    return sections


def _iso_date(raw: str) -> str | None:
    try:
        return datetime.strptime(raw.strip(), "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None  # e.g. "This is a longstanding national coverage determination..."


# A sentence that announces retirement or replacement, e.g. "Please note section 220.6.2 has
# been removed from the NCD Manual and replaced with section 220.6.17 effective April 3, 2009."
_RETIREMENT_SENTENCE = re.compile(r"\b(retired|removed from|replaced with|replaced by)\b", re.I)
_SUPERSEDED_BY = re.compile(r"\breplaced (?:with|by) section (\d+(?:\.\d+)*)", re.I)


def _retirement(sections: list[Section], title: str) -> tuple[str | None, str | None]:
    """(superseded_by, retirement_note_raw) from the policy text, falling back to the title.

    Prefers a sentence the superseded-by regex matches, the longest if several do (a full
    sentence over a "(Replaced with Section X)" fragment); otherwise keeps the first retirement
    sentence with superseded_by None, so a regex miss is visible rather than silent.
    """
    sentences = []
    for s in sections:
        for para in s.body.split("\n\n"):
            sentences += [x.strip() for x in re.split(r"(?<=[.!?])\s+(?=[A-Z(])", para)]
    sentences.append(title)
    notes = [x for x in sentences if _RETIREMENT_SENTENCE.search(x)]
    with_target = [x for x in notes if _SUPERSEDED_BY.search(x)]
    if with_target:
        note = max(with_target, key=len)
        return _SUPERSEDED_BY.search(note).group(1), note
    return None, (notes[0] if notes else None)


def parse_ncd(path: Path) -> NCDDocument:
    d = json.loads(path.read_bytes())["data"][0]
    sections = []
    for key, heading in SECTION_FIELDS:
        sections += _sections(heading, html_to_blocks(d.get(key) or ""), d["document_display_id"])

    is_retired = bool(re.search(r"\bRETIRED\b", d["title"]))
    superseded_by, retirement_note_raw = _retirement(sections, d["title"]) if is_retired else (None, None)

    return NCDDocument(
        ncd_id=d["document_display_id"],
        ncd_internal_id=str(d["document_id"]),
        title=d["title"],
        version=str(d["document_version"]),
        url=config.MCD_NCD_URL.format(document_id=d["document_id"], version=d["document_version"]),
        effective_date=_iso_date(d["effective_date"]),
        effective_date_raw=d["effective_date"],
        is_retired=is_retired,
        superseded_by=superseded_by,
        retirement_note_raw=retirement_note_raw,
        sections=sections,
    )


if __name__ == "__main__":
    # python -m ingest.parse 220.1
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    doc = parse_ncd(config.RAW_DIR / f"ncd_{sys.argv[1]}.json")
    for name, value in vars(doc).items():
        if name != "sections":
            print(f"{name:<20} {value!r}")
    print("sections:")
    for s in doc.sections:
        print(f"  {len(s.body):>6} chars  {' > '.join(s.heading_path)}")
