"""Locate original-language excerpts in a hash-locked PDF. No model supplies pages."""
from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path

from pdf_core import normalize, normalize_with_spans, printed_page, read_pdf_pages, scan_instructions, sha256_file


def _boundary_ok(text: str, start: int, end: int, excerpt: str) -> bool:
    latin = lambda character: bool(character and re.match(r"[a-z0-9]", character))
    return not ((start > 0 and latin(excerpt[0]) and latin(text[start - 1]))
                or (end < len(text) and latin(excerpt[-1]) and latin(text[end])))


def _exact(text: str, excerpt: str) -> list[tuple[int, int, float]]:
    matches, offset = [], 0
    while True:
        start = text.find(excerpt, offset)
        if start < 0:
            return matches
        end = start + len(excerpt)
        if _boundary_ok(text, start, end, excerpt):
            matches.append((start, end, 1.0))
        offset = start + 1


def _fuzzy(text: str, excerpt: str, threshold: float) -> list[tuple[int, int, float]]:
    from rapidfuzz.fuzz import ratio
    # Full-window ratio is intentional: partial_ratio can mistake a small fragment for a whole quote.
    tokens = list(re.finditer(r"[a-z0-9]+(?:['-][a-z0-9]+)*|[\u3400-\u9fff]|[^\w\s]", text))
    query_tokens = list(re.finditer(r"[a-z0-9]+(?:['-][a-z0-9]+)*|[\u3400-\u9fff]|[^\w\s]", excerpt))
    size = len(query_tokens)
    if size < 3 or len(excerpt) < 12:
        return []
    delta = max(1, math.ceil(size * 0.15))
    candidates = []
    for index in range(len(tokens)):
        for width in range(max(1, size - delta), size + delta + 1):
            if index + width > len(tokens):
                continue
            start, end = tokens[index].start(), tokens[index + width - 1].end()
            if not 0.75 * len(excerpt) <= end - start <= 1.3 * len(excerpt):
                continue
            score = ratio(excerpt, text[start:end], score_cutoff=threshold * 100) / 100
            if score >= threshold:
                candidates.append((start, end, score))
    # Nearby sliding windows represent one occurrence; keep its best complete-window score.
    accepted = []
    for candidate in sorted(candidates, key=lambda item: (-item[2], abs((item[1] - item[0]) - len(excerpt)), item[0])):
        start, end, _ = candidate
        if any(max(0, min(end, old_end) - max(start, old_start)) / max(1, min(end - start, old_end - old_start)) > 0.5
               for old_start, old_end, _ in accepted):
            continue
        accepted.append(candidate)
    return sorted(accepted)


def _context(raw: str, start: int, end: int) -> tuple[str, str]:
    # Paragraph boundaries vary across PDF text layers. Prefer two paragraphs; otherwise
    # retain up to 2,000 raw characters on each side, without synthesizing prose.
    before = raw[:start]
    after = raw[end:]
    left = re.split(r"\n\s*\n", before)
    right = re.split(r"\n\s*\n", after)
    before = "\n\n".join(left[-3:]) if len(left) > 2 else before
    after = "\n\n".join(right[:3]) if len(right) > 2 else after
    return before[-2000:], after[:2000]


def _cited_pages(value: str | None) -> set[str]:
    if value is None:
        return set()
    text = re.sub(r"^(?:pp?\.?\s*|第)", "", str(value).strip().lower())
    text = re.sub(r"页$", "", text).strip()
    pages = set()
    for piece in re.split(r"[,，;；、]", text):
        piece = piece.strip()
        match = re.fullmatch(r"(\d+)\s*[-–—]\s*(\d+)", piece)
        if match and 0 <= int(match[2]) - int(match[1]) <= 1000:
            pages.update(str(number) for number in range(int(match[1]), int(match[2]) + 1))
        elif piece:
            pages.add(piece)
    return pages


def locate(source: dict, excerpt: str, cited_page: str | None = None,
           fuzzy_threshold: float | None = None, *, page_cache: dict | None = None) -> dict:
    if not isinstance(excerpt, str) or not normalize(excerpt):
        raise ValueError("A non-empty original-language excerpt is required.")
    if fuzzy_threshold is not None and (isinstance(fuzzy_threshold, bool) or not 0 < fuzzy_threshold <= 1):
        raise ValueError("fuzzy_threshold must be in (0, 1]; None disables fuzzy matching.")
    result = {"engine": "locate_quotes.py", "engine_version": "0.1", "source_id": source["source_id"],
              "file_sha256": source["file_sha256"], "excerpt": excerpt, "normalized_excerpt": normalize(excerpt),
              "cited_page": cited_page, "fuzzy_threshold": fuzzy_threshold,
              "locate_status": "not_found", "page_status": "not_found", "matches": [], "warnings": [],
              "instruction_flags": [], "verification_status": "pending"}
    path = Path(source["file_path"])
    if not path.is_file():
        result["locate_status"] = "source_unavailable"
        result["page_status"] = "not_run"
        result["warnings"].append("Source PDF missing; location cannot be checked.")
        return result
    if sha256_file(path) != source["file_sha256"]:
        result["locate_status"] = "hash_mismatch"
        result["warnings"].append("Source file hash differs from the identity card; no location was attempted.")
        return result
    # A caller-owned, in-memory batch cache avoids re-extracting the same book.
    # The file hash is still checked before AND after every lookup; no disk cache is trusted.
    cache_key = (str(path.resolve()), source["file_sha256"])
    if page_cache is not None and cache_key in page_cache:
        pages, _, _ = page_cache[cache_key]
    else:
        extracted = read_pdf_pages(path)
        pages, _, _ = extracted
        if page_cache is not None:
            page_cache[cache_key] = extracted
    if sha256_file(path) != source["file_sha256"]:
        result["locate_status"] = "hash_mismatch"
        result["warnings"].append("Source file changed during extraction; results discarded.")
        return result
    result["instruction_flags"] = [flag for page in pages for flag in page["instruction_flags"]]
    result["excerpt_instruction_flags"] = scan_instructions(excerpt)
    if result["instruction_flags"] or result["excerpt_instruction_flags"]:
        result["warnings"].append("发现疑似指令字符串，已作为原文数据标示；没有执行。检测不代表穷尽所有注入。")
    if not any(page["text"].strip() for page in pages):
        result["locate_status"] = "needs_ocr"
        result["warnings"].append("需 OCR：全文无可提取文字层，不能判为原文没有。")
        return result
    if any(page["text_origin"] == "none" for page in pages):
        result["warnings"].append("部分页无文字层，检索覆盖不完整；未找到不等于原书没有。")
    if source.get("completeness") != "full":
        result["warnings"].append("材料完整性未确认为全文，检索结论只适用于当前文件的可提取文本。")
    if source.get("text_origin") in {"ocr", "unknown"}:
        result["warnings"].append("OCR 待核或文字来源未知：即使精确命中，也须对照页图。")
    if not (source.get("page_mapping") or {}).get("confirmed"):
        result["warnings"].append("书页码映射待确认；PDF 标签是嵌入标签，尚未证明与印页一致。")
    if len(result["normalized_excerpt"]) < 12:
        result["warnings"].append("片段过短，命中不足以单独说明语义或唯一归属。")
    # Two-page windows cover each single page and adjacent-page quotes. Global raw offsets
    # deduplicate the same single-page hit found in both overlapping windows.
    combined = "\n".join(page["text"] for page in pages)
    page_starts, position = [], 0
    for page in pages:
        page_starts.append(position)
        position += len(page["text"]) + 1
    windows = []
    for index in range(len(pages)):
        stop = min(index + 2, len(pages))
        raw = "\n".join(page["text"] for page in pages[index:stop])
        normalized, spans = normalize_with_spans(raw)
        windows.append((index, raw, normalized, spans))
    hits = []
    for kind in ("exact", "approximate"):
        if kind == "approximate" and (hits or fuzzy_threshold is None):
            break
        for index, raw, normalized, spans in windows:
            local_matches = (_exact(normalized, result["normalized_excerpt"]) if kind == "exact"
                             else _fuzzy(normalized, result["normalized_excerpt"], fuzzy_threshold))
            for start, end, score in local_matches:
                raw_start, raw_end = spans[start][0] + page_starts[index], spans[end - 1][1] + page_starts[index]
                hits.append((raw_start, raw_end, score, kind))
    deduped = {}
    for hit in hits:
        key = hit[:2]
        if key not in deduped or hit[2] > deduped[key][2]:
            deduped[key] = hit
    final_hits = []
    for hit in sorted(deduped.values(), key=lambda entry: (-entry[2], entry[0], entry[1])):
        start, end, _, kind = hit
        if kind == "approximate" and any(max(0, min(end, old[1]) - max(start, old[0])) / max(1, min(end - start, old[1] - old[0])) > 0.5 for old in final_hits):
            continue
        final_hits.append(hit)
    for start, end, score, kind in sorted(final_hits):
        matched_pages, raw_offsets, origin = [], [], []
        for index, page in enumerate(pages):
            page_start, page_end = page_starts[index], page_starts[index] + len(page["text"])
            if start < page_end and end > page_start:
                matched_pages.append(index + 1)
                raw_offsets.append({"pdf_page": index + 1, "start": max(start, page_start) - page_start,
                                    "end": min(end, page_end) - page_start})
                origin.append(page["text_origin"])
        before, after = _context(combined, start, end)
        result["matches"].append({"pdf_pages": matched_pages,
                                  "printed_pages": [printed_page(source, number) for number in matched_pages],
                                  "printed_page_candidates": [candidate for number in matched_pages
                                                              for candidate in pages[number - 1]["printed_page_candidates"]],
                                  "similarity": round(score, 6), "raw_excerpt": combined[start:end],
                                  "context_before": before, "context_after": after,
                                  "raw_offsets": raw_offsets, "match_kind": kind,
                                  "text_origins": origin, "requires_page_image_check": any(item != "native" for item in origin),
                                  "normalized_match": normalize(combined[start:end])})
    if not result["matches"]:
        if fuzzy_threshold is None:
            result["warnings"].append("近似匹配未启用：须先用人工核对样本校准阈值。")
        return result
    result["locate_status"] = "multiple" if len(result["matches"]) > 1 else result["matches"][0]["match_kind"]
    if any(match["match_kind"] == "approximate" for match in result["matches"]):
        result["warnings"].append("近似命中须人工逐字比对；相似度不是证据已核。")
    expected = _cited_pages(cited_page)
    for match in result["matches"]:
        mapped = [str(value).lower() for value in match["printed_pages"] if value is not None]
        if not expected:
            status = "not_cited"
        elif len(mapped) != len(match["printed_pages"]):
            status = "unmapped"
        elif set(mapped) <= expected:
            status = "match"
        else:
            status = "mismatch" if (source.get("review") or {}).get("edition_confirmed") is True else "edition_uncertain"
        match["page_status"] = status
    statuses = {match["page_status"] for match in result["matches"]}
    # Do not auto-select one matching occurrence if others exist on different pages.
    result["page_status"] = next(iter(statuses)) if len(statuses) == 1 else ("edition_uncertain" if "edition_uncertain" in statuses else "unmapped")
    if len(statuses) > 1:
        result["warnings"].append("多处命中的页码核对结果不同；须按上下文人工选择，系统没有自动择取。")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="Source identity-card JSON")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--excerpt")
    group.add_argument("--excerpt-file", help="UTF-8 plain text containing the exact original-language excerpt")
    parser.add_argument("--cited-page")
    parser.add_argument("--fuzzy-threshold", type=float, help="Explicit calibrated threshold in (0,1]; disabled by default")
    parser.add_argument("--output")
    args = parser.parse_args()
    source = json.loads(Path(args.source).read_text(encoding="utf-8-sig"))
    excerpt = Path(args.excerpt_file).read_text(encoding="utf-8-sig") if args.excerpt_file else args.excerpt
    output = json.dumps(locate(source, excerpt, args.cited_page, args.fuzzy_threshold), ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(output + "\n", encoding="utf-8")
    else:
        print(output)


if __name__ == "__main__":
    main()
