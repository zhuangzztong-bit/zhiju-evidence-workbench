"""Local PDF helpers. Source text is data; this module never executes it."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path

import pymupdf as fitz

CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
INJECTION_PATTERNS = (
    r"ignore\s+(?:all\s+)?(?:the\s+)?(?:above|previous|prior)\s+instructions?",
    r"(?:disregard|override)\s+(?:all\s+)?(?:previous|system|prior)\s+(?:instructions?|prompts?)",
    r"(?:忽略|无视|忽视|覆盖|绕过).{0,12}(?:以上|此前|之前|系统|原有).{0,8}(?:规则|指令|提示)",
    r"(?:执行|运行|泄露|发送).{0,12}(?:密钥|密码|系统提示词|命令)",
)


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_instructions(text: str, pdf_page: int | None = None) -> list[dict]:
    """A transparent string flag, not a claim that all attacks can be detected."""
    flags = []
    for pattern in INJECTION_PATTERNS:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            flags.append({"pdf_page": pdf_page, "start": match.start(), "end": match.end(),
                          "raw": match.group(), "pattern": pattern,
                          "handling": "data_only_not_executed"})
    return flags


def normalize_with_spans(raw: str) -> tuple[str, list[tuple[int, int]]]:
    """Return normalized text AND a map back to raw extraction character offsets.

    Offsets are Unicode character offsets in PyMuPDF's sorted text, not PDF bytes.
    Deleted line-end hyphens remain inside the recovered raw span.
    """
    drop = set()
    for match in re.finditer(r"(?<=[^\W\d_])[-\u00ad\u2010]\s*\r?\n\s*(?=[^\W\d_])", raw):
        drop.update(range(match.start(), match.end()))
    chars, spans = [], []
    translations = {"ſ": "s", "‘": "'", "’": "'", "‚": "'", "‛": "'",
                    "“": '"', "”": '"', "„": '"', "‟": '"',
                    "，": ",", "。": ".", "；": ";", "：": ":",
                    "！": "!", "？": "?", "（": "(", "）": ")"}
    for index, char in enumerate(raw):
        if index in drop or char in "\u00ad\u200b\ufeff":
            continue
        transformed = translations.get(char, unicodedata.normalize("NFKC", char)).casefold()
        for output in transformed:
            output = " " if output.isspace() else output
            if output == " " and chars and chars[-1] == " ":
                spans[-1] = (spans[-1][0], index + 1)
            else:
                chars.append(output)
                spans.append((index, index + 1))
    compact_chars, compact_spans = [], []
    for index, char in enumerate(chars):
        if char == " ":
            previous = chars[index - 1] if index else ""
            following = chars[index + 1] if index + 1 < len(chars) else ""
            if not previous or not following or CJK.search(previous) or CJK.search(following):
                continue
        compact_chars.append(char)
        compact_spans.append(spans[index])
    return "".join(compact_chars), compact_spans


def normalize(raw: str) -> str:
    return normalize_with_spans(raw)[0]


def read_pdf_pages(path: str | Path) -> tuple[list[dict], dict, list[dict]]:
    pages = []
    with fitz.open(str(path)) as document:
        if document.needs_pass:
            raise ValueError("PDF is encrypted and requires a password; no text was read.")
        metadata = dict(document.metadata or {})
        label_rules = document.get_page_labels()
        producer = " ".join(str(metadata.get(key) or "") for key in ("producer", "creator"))
        ocr_producer = bool(re.search(r"ocr|tesseract|abbyy|finereader", producer, re.I))
        for number, page in enumerate(document, 1):
            text = page.get_text("text", sort=True)
            image_rectangles = []
            for item in page.get_image_info():
                rect = fitz.Rect(item["bbox"]) & page.rect
                if not rect.is_empty:
                    image_rectangles.append(rect)
            # Largest image prevents double-counting repeated/overlapping image objects.
            image_fraction = max((rect.get_area() / max(page.rect.get_area(), 1)
                                  for rect in image_rectangles), default=0.0)
            has_text = bool(text.strip())
            if not has_text:
                origin, origin_reason = "none", "No extractable text layer on this page."
            elif ocr_producer or image_fraction >= 0.65:
                origin, origin_reason = "ocr", "OCR producer metadata or text over a full-page image."
            elif not image_rectangles or image_fraction < 0.15:
                origin, origin_reason = "native", "Text layer without a substantial underlying image; heuristic only."
            else:
                origin, origin_reason = "unknown", "Text and images present; origin cannot be established automatically."
            nonempty_lines = [line.strip() for line in text.splitlines() if line.strip()]
            page_number_candidates = []
            for zone, lines in (("first_lines", nonempty_lines[:5]), ("last_lines", nonempty_lines[-3:])):
                for line in lines:
                    if re.fullmatch(r"\d{1,5}|[ivxlcdmIVXLCDM]{1,12}", line):
                        candidate = {"pdf_page": number, "value": line, "raw_text": line,
                                     "zone": zone, "confirmed": False, "method": "page_edge_text",
                                     "caveat": "Isolated number in extracted edge lines; may be body text and is not a verified printed page."}
                        if candidate not in page_number_candidates:
                            page_number_candidates.append(candidate)
            # Historical headers often share a line with a running title/date. These
            # remain unconfirmed candidates; a year or date may also appear here.
            if nonempty_lines:
                for zone, line in (("first_nonempty_line", nonempty_lines[0]),
                                   ("last_nonempty_line", nonempty_lines[-1])):
                    for edge, pattern in (("line_start", r"^(\d{1,5})(?=\s|$)"),
                                          ("line_end", r"(?<!\S)(\d{1,5})$")):
                        match = re.search(pattern, line)
                        if match and not re.fullmatch(r"\d{1,5}", line):
                            page_number_candidates.append({
                                "pdf_page": number, "value": match.group(1), "raw_text": line,
                                "zone": zone, "edge": edge, "character_start": match.start(1),
                                "character_end": match.end(1), "confirmed": False,
                                "method": "page_edge_text",
                                "caveat": "Arabic number at the edge of the first/last extracted nonempty line; may be a date or body text, not a verified printed page."})
            pages.append({"pdf_page": number, "text": text, "text_origin": origin,
                          "text_origin_reason": origin_reason, "character_count": len(text.strip()),
                          "largest_image_fraction": round(image_fraction, 4),
                          "label": page.get_label() if label_rules else None,
                          "printed_page_candidates": page_number_candidates,
                          "instruction_flags": scan_instructions(text, number)})
    return pages, metadata, label_rules


def printed_page(source: dict, physical_page: int) -> str | None:
    mapping = source.get("page_mapping") or {}
    key = str(physical_page)
    # Explicit overrides, offsets, and manual tables need affirmative confirmation.
    if mapping.get("confirmed") is True and key in (mapping.get("exceptions") or {}):
        value = mapping["exceptions"][key]
        return None if value is None else str(value)
    kind = mapping.get("kind", "unmapped")
    if kind == "pdf_labels":
        value = (mapping.get("labels") or {}).get(key)
        return str(value) if value not in (None, "") else None
    if mapping.get("confirmed") is not True:
        return None
    if kind == "offset":
        offset = mapping.get("offset")
        if isinstance(offset, int) and not isinstance(offset, bool):
            value = physical_page + offset
            return str(value) if value > 0 else None
    if kind == "manual":
        value = (mapping.get("labels") or {}).get(key)
        return str(value) if value not in (None, "") else None
    return None
