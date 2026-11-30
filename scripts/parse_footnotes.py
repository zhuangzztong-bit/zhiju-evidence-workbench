"""Read-only DOCX footnote/endnote extraction with conservative sentence hints.

XML IDs are retained: they are not necessarily the displayed Word numbering.
The anchor offset is exact in our extracted plain paragraph; the supported
sentence is a heuristic and must be confirmed before semantic verification.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

MAX_MEMBERS = 10000
MAX_XML_BYTES = 100 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED = 512 * 1024 * 1024
WORD_NAMESPACES = {
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
}
_BOUNDARY = re.compile(r"[。！？!?\n]|\.(?=\s|$)")
_TRAILING = set("。！？!?.,，;；:：\"'”’」』）)]")
_PAGE_TOKEN = r"(?:[0-9]+|[ivxlcdmIVXLCDM]+)"
_PAGE_RANGE = rf"({_PAGE_TOKEN}(?:\s*[-–—~～至]\s*{_PAGE_TOKEN})?)"
_PAGE_PATTERNS = (
    re.compile(rf"(?<![0-9A-Za-z])(?:第\s*)?{_PAGE_RANGE}\s*页"),
    re.compile(rf"(?<!\w)(?:pp?\.?\s*|pages?\s+){_PAGE_RANGE}(?!\w)", re.I),
)
_NUMERIC_PAGE_RANGE = r"[0-9]+(?:\s*[-–—~～至]\s*[0-9]+)?"
_BIBLIOGRAPHIC_PAGES = re.compile(
    rf"(?<![\w/.:])(?:1[0-9]{{3}}|20[0-9]{{2}})\s*[:：]\s*"
    rf"({_NUMERIC_PAGE_RANGE}(?:\s*[,，、]\s*{_NUMERIC_PAGE_RANGE})*)"
    r"(?:\s*页)?(?![\w:：/–—~～至-])(?!\s*[,，、]\s*[0-9])"
)
_PHYSICAL_PAGE_CONTEXT = re.compile(
    r"(?:PDF\s*(?:物理)?\s*(?:页码|页序|页面)?|物理页码|物理|电子|阅读器)"
    r"\s*[:：]?\s*(?:第)?\s*$", re.I
)


class DocxParseError(ValueError):
    """A malformed or unsafe DOCX could not be read."""


def _tag(element):
    name = element.tag
    if not isinstance(name, str) or not name.startswith("{"):
        return ""
    namespace, local = name[1:].split("}", 1)
    return local if namespace in WORD_NAMESPACES else ""


def _attr(element, local):
    return next((element.get("{" + ns + "}" + local) for ns in WORD_NAMESPACES
                 if element.get("{" + ns + "}" + local) is not None), None)


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _paragraph(element):
    parts, anchors = [], []
    length = 0

    def visit(node):
        nonlocal length
        tag = _tag(node)
        if tag in {"del", "moveFrom"} or (tag == "p" and node is not element):
            return
        if tag in {"footnoteReference", "endnoteReference"}:
            anchors.append(("footnote" if tag == "footnoteReference" else "endnote",
                            _attr(node, "id"), length))
            return
        value = None
        if tag == "t":
            value = node.text or ""
        elif tag == "tab":
            value = "\t"
        elif tag in {"br", "cr"}:
            value = "\n"
        if value is not None:
            parts.append(value)
            length += len(value)
            return
        for child in node:
            visit(child)

    visit(element)
    return "".join(parts), anchors


def _paragraphs(root):
    """Yield paragraphs without traversing deleted/moved-from content."""
    if _tag(root) in {"del", "moveFrom"}:
        return
    if _tag(root) == "p":
        yield root
    for child in root:
        yield from _paragraphs(child)


def _sentence_hint(paragraph, offset):
    end = offset
    while end < len(paragraph) and paragraph[end] in _TRAILING:
        end += 1
    prefix = paragraph[:end].rstrip()
    search_to = len(prefix)
    while search_to and prefix[search_to - 1] in _TRAILING:
        search_to -= 1
    boundaries = list(_BOUNDARY.finditer(prefix[:search_to]))
    start = boundaries[-1].end() if boundaries else 0
    return prefix[start:].strip()


def _quotes(sentence):
    result = []
    patterns = (r'“([^“”]+)”', r'「([^「」]+)」', r'『([^『』]+)』',
                r'"([^"\n]+)"', r'‘([^‘’]+)’', r"(?<!\w)'([^'\n]+)'(?!\w)")
    spans = []
    for pattern in patterns:
        for match in re.finditer(pattern, sentence):
            value = match.group(1).strip()
            if value:
                spans.append((match.start(), value))
    for _, value in sorted(spans):
        if value not in result:
            result.append(value)
    # Repeated quoted spans are still ambiguous occurrences, even if equal.
    return result, len(spans)


def _pages(note):
    values = []
    # A list after one bibliographic year belongs to one cited-page expression.
    # Do not split '2006: 2-3, 39-40' into conflicting source candidates.
    bibliography_matches = list(_BIBLIOGRAPHIC_PAGES.finditer(note))
    matches = list(bibliography_matches)
    for pattern in _PAGE_PATTERNS:
        for match in pattern.finditer(note):
            if any(match.start(1) < existing.end(1) and match.end(1) > existing.start(1)
                   for existing in bibliography_matches):
                continue
            matches.append(match)
    for match in sorted(matches, key=lambda item: item.start()):
        if _PHYSICAL_PAGE_CONTEXT.search(note[max(0, match.start() - 24):match.start()]):
            continue
        value = re.sub(r"\s+", "", match.group(1))
        value = re.sub(r"[–—~～至]", "-", value)
        value = re.sub(r"[，、]", ",", value)
        if value not in values:
            values.append(value)
    return values


def _xml(archive, member, required=False):
    if member not in archive.namelist():
        if required:
            raise DocxParseError("DOCX 缺少 " + member)
        return None
    info = archive.getinfo(member)
    if info.file_size > MAX_XML_BYTES:
        raise DocxParseError("DOCX XML 文件超过大小限制")
    with archive.open(info) as handle:
        data = handle.read(MAX_XML_BYTES + 1)
    if len(data) > MAX_XML_BYTES:
        raise DocxParseError("DOCX XML 文件超过大小限制")
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", data.replace(b"\x00", b""), re.I):
        raise DocxParseError("DOCX XML 含不允许的 DTD 或实体声明")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise DocxParseError("DOCX XML 无法解析：" + member) from exc


def parse_docx(path) -> dict:
    """Extract actual Word note references without editing any input file."""
    path = Path(path)
    before = _sha256(path)
    warnings = ["注号保留 Word XML ID；显示编号可能因编号重启而不同，请在 Word 中核对。",
                "正文锚点是提取文本中的字符偏移；支撑句按锚点前文本推断，不代表已确认的引用范围。"]
    citations = []
    try:
        with ZipFile(path) as archive:
            members = archive.infolist()
            if len(members) > MAX_MEMBERS:
                raise DocxParseError("DOCX ZIP 成员数量超过限制")
            if len({info.filename for info in members}) != len(members):
                raise DocxParseError("DOCX ZIP 含重名成员")
            if sum(info.file_size for info in members) > MAX_TOTAL_UNCOMPRESSED:
                raise DocxParseError("DOCX 解压后总大小超过限制")
            xml_members = [info for info in members if info.filename.lower().endswith((".xml", ".rels"))]
            if sum(info.file_size for info in xml_members) > MAX_XML_BYTES:
                raise DocxParseError("DOCX XML 总大小超过限制")
            document = _xml(archive, "word/document.xml", required=True)
            if _tag(document) != "document":
                raise DocxParseError("DOCX 主文档不是支持的 Word XML")
            notes = {}
            for kind in ("footnote", "endnote"):
                root = _xml(archive, "word/" + kind + "s.xml")
                if root is None:
                    continue
                for node in root:
                    number = _attr(node, "id")
                    if _tag(node) != kind or number is None:
                        continue
                    if not re.fullmatch(r"-?\d+", number):
                        raise DocxParseError("DOCX 注释 ID 不是整数")
                    if int(number) < 0 or _attr(node, "type") in {"separator", "continuationSeparator", "continuationNotice"}:
                        continue
                    key = (kind, number)
                    if key in notes:
                        raise DocxParseError("DOCX 含重复注释 ID")
                    notes[key] = "\n".join(_paragraph(p)[0] for p in _paragraphs(node)).strip()
            paragraphs = [_paragraph(p) for p in _paragraphs(document)]
            title = next((text.strip() for text, _ in paragraphs if text.strip()), path.stem)
            occurrences = Counter()
            used = set()
            for paragraph, anchors in paragraphs:
                for kind, number, offset in anchors:
                    if number is None or not re.fullmatch(r"-?\d+", number):
                        warnings.append("有正文注释引用缺少有效 ID，未生成核验条目。")
                        continue
                    if int(number) < 0:
                        continue
                    key = (kind, number)
                    used.add(key)
                    occurrences[key] += 1
                    base_id = ("n" if kind == "footnote" else "e") + number
                    note_text = notes.get(key, "")
                    sentence = _sentence_hint(paragraph, offset)
                    quotes, span_count = _quotes(sentence)
                    pages = _pages(note_text)
                    row_warnings = ["支撑句为锚点前文本的启发式提取，需人工确认引用范围。"]
                    if key not in notes:
                        row_warnings.append("正文有引用锚点，但缺少对应脚注或尾注原文。")
                    if len(pages) > 1:
                        row_warnings.append("脚注包含多个页码范围，未自动选择；请逐来源核对。")
                    if span_count != 1:
                        row_warnings.append("未找到唯一明确引号片段，未自动填写逐字引文。")
                    elif quotes:
                        row_warnings.append("引号片段仅来自论文正文，不保证与来源原文同语言或逐字一致。")
                    citations.append({
                        "id": base_id if occurrences[key] == 1 else base_id + "-" + str(occurrences[key]),
                        "number": number, "kind": kind, "note_text": note_text,
                        "paragraph": paragraph, "sentence": sentence, "anchor_offset": offset,
                        "quote_candidates": quotes,
                        "excerpt": quotes[0] if span_count == 1 else "",
                        "cited_page": pages[0] if len(pages) == 1 else None,
                        "warnings": row_warnings,
                    })
            orphan_count = len(set(notes) - used)
            if orphan_count:
                warnings.append(f"有 {orphan_count} 条注释没有正文锚点，未臆测其支撑句。")
            if not citations:
                warnings.append("未找到正文引用的 Word 脚注或尾注；手打引用或参考文献列表不会被自动当成脚注。")
    except (BadZipFile, RuntimeError, NotImplementedError, EOFError) as exc:
        raise DocxParseError("无法读取 DOCX ZIP 容器") from exc
    after = _sha256(path)
    if before != after:
        raise DocxParseError("读取过程中 DOCX 文件发生变化，请重试")
    return {"title": title[:300], "citations": citations, "warnings": warnings,
            "document_sha256": before}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("docx")
    args = parser.parse_args()
    print(json.dumps(parse_docx(args.docx), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
