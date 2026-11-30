"""Build conservative, read-only source identity cards from real local PDFs."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from pdf_core import read_pdf_pages, sha256_file


def build_source(pdf_path: str, source_id: str, metadata: dict | None = None) -> dict:
    supplied = dict(metadata or {})
    path = Path(pdf_path).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix.lower() != ".pdf":
        raise ValueError("A local PDF file is required.")
    digest_before = sha256_file(path)
    pages, embedded_metadata, label_rules = read_pdf_pages(path)
    if sha256_file(path) != digest_before:
        raise ValueError("PDF changed while being inspected; retry with a stable file.")
    origins = {page["text_origin"] for page in pages}
    if "ocr" in origins:
        origin = "ocr"
    elif origins <= {"none"}:
        origin = "none"
    elif "unknown" in origins:
        origin = "unknown"
    else:
        origin = "native"
    mapping = {"kind": "pdf_labels" if label_rules else "unmapped", "confirmed": False,
               "labels": {str(page["pdf_page"]): page["label"] for page in pages if page["label"]},
               "offset": None, "exceptions": {}, "provenance": "embedded_pdf_labels" if label_rules else "not_available",
               "offset_definition": "printed_number = physical_pdf_page (1-based) + offset",
               "embedded_rules": label_rules,
               "candidates": {str(page["pdf_page"]): page["printed_page_candidates"]
                              for page in pages if page["printed_page_candidates"]}}
    if supplied.get("page_mapping"):
        declared_mapping = dict(supplied["page_mapping"])
        if "kind" not in declared_mapping:
            declared_mapping["kind"] = "offset" if "offset" in declared_mapping else "manual"
        if declared_mapping.get("kind") not in {"pdf_labels", "offset", "manual", "unmapped"}:
            raise ValueError("Unsupported page_mapping.kind.")
        mapping.update(declared_mapping)
        mapping["confirmed"] = declared_mapping.get("confirmed") is True
        mapping["provenance"] = declared_mapping.get("provenance", "supplied_metadata")
        if mapping["kind"] == "offset" and (not isinstance(mapping.get("offset"), int)
                                             or isinstance(mapping.get("offset"), bool)):
            raise ValueError("Offset mapping requires an integer offset.")
    completeness = supplied.get("completeness", "unknown")
    if isinstance(completeness, dict):
        completeness_detail = dict(completeness)
        completeness = completeness_detail.get("status", "unknown")
    else:
        completeness_detail = {"status": completeness, "provenance": supplied.get("completeness_provenance", "supplied_metadata" if completeness != "unknown" else "not_assessed")}
    if completeness not in {"full", "partial", "abstract_only", "unknown"}:
        raise ValueError("completeness must be full, partial, abstract_only, or unknown.")
    completeness_detail["status"] = completeness
    completeness_detail.setdefault("provenance", "supplied_metadata")
    warnings = []
    if origin == "ocr":
        warnings.append("OCR 待核：文字层与页图尚未逐字核对。")
    if origin == "none":
        warnings.append("需 OCR：没有可提取文字层。")
    if origin == "unknown":
        warnings.append("文字来源未确认；不能把该文字层当作已校原文。")
    no_text = [page["pdf_page"] for page in pages if page["text_origin"] == "none"]
    if no_text:
        warnings.append("部分页没有文字层，未找到不能证明全文没有；也可能是空白页或图版。")
    if completeness != "full":
        warnings.append("材料完整性未确认为全文。")
    if not mapping["confirmed"]:
        warnings.append("书页码映射待人工确认；没有映射时绝不以 PDF 页序代替书页码。")
    review = {"identity_confirmed": False, "edition_confirmed": False,
              "completeness_confirmed": False, "page_mapping_confirmed": False,
              "text_origin_confirmed": False}
    review.update(supplied.get("review") or {})
    return {"schema_version": "0.1", "source_id": str(source_id), "file_path": str(path),
            "file_sha256": digest_before, "title": supplied.get("title") or embedded_metadata.get("title") or path.stem,
            "authors": supplied.get("authors", []), "year": supplied.get("year"),
            "edition": supplied.get("edition"), "volume": supplied.get("volume"),
            "language": supplied.get("language", "unknown"),
            "text_origin": origin, "text_origin_method": "heuristic_requires_human_confirmation",
            "completeness": completeness, "completeness_detail": completeness_detail,
            "page_mapping": mapping, "review": review, "page_count": len(pages),
            "pages": [{key: value for key, value in page.items() if key != "text"} for page in pages],
            "pages_without_text": no_text, "pdf_metadata": embedded_metadata,
            "metadata_provenance": supplied.get("metadata_provenance", "supplied_metadata_and_pdf_metadata_not_verified"),
            "instruction_flags": [flag for page in pages for flag in page["instruction_flags"]],
            "warnings": warnings, "inspected_at": datetime.now(timezone.utc).isoformat()}


def export_page_texts(source: dict, output_dir: str | Path) -> dict:
    """Explicitly save one UTF-8 file per physical page, plus a hash-bound manifest.

    This function is never invoked by build_source. It reads only the original PDF,
    writes fixed filenames within output_dir, and refuses mixed-source directories.
    Empty text pages are represented by empty files, not silently omitted.
    """
    path = Path(source["file_path"]).expanduser().resolve(strict=True)
    expected_hash = source["file_sha256"]

    def check_hash() -> None:
        if sha256_file(path) != expected_hash:
            raise ValueError("Source PDF hash mismatch; page-text export cannot be certified.")

    check_hash()
    root = Path(output_dir).expanduser().resolve()
    if root.exists() and not root.is_dir():
        raise ValueError("output_dir must be a directory.")

    def fixed_target(filename: str) -> Path:
        target = root / filename
        if target.is_symlink() or target.resolve().parent != root:
            raise ValueError("Export target must be a regular file directly inside output_dir.")
        if target.exists() and (not target.is_file() or target.samefile(path)):
            raise ValueError("Export target is not a safe regular output file.")
        return target

    manifest_path = fixed_target("manifest.json")
    previous_manifest = None
    if manifest_path.exists():
        previous_manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if previous_manifest.get("file_sha256") != expected_hash:
            raise ValueError("Existing manifest belongs to a different PDF hash; use another output directory.")
    pages, _, _ = read_pdf_pages(path)
    check_hash()
    page_records = []
    # Validate every destination before the first write. Never overwrite an altered
    # export or an unrelated existing page file just because its name is familiar.
    prepared = []
    for page in pages:
        filename = f"page-{page['pdf_page']:04d}.txt"
        target = fixed_target(filename)
        payload = page["text"].encode("utf-8")
        if target.exists():
            if previous_manifest is None:
                raise ValueError("Page-text files already exist without a matching manifest; use an empty directory.")
            if target.read_bytes() != payload:
                raise ValueError(f"Existing {filename} differs from current extraction; refusing to overwrite it.")
        prepared.append((target, payload))
        page_records.append({"pdf_page": page["pdf_page"], "text_origin": page["text_origin"],
                             "character_count": len(page["text"]), "filename": filename,
                             "text_sha256": hashlib.sha256(payload).hexdigest()})
    root.mkdir(parents=True, exist_ok=True)
    for target, payload in prepared:
        if not target.exists():
            with target.open("xb") as handle:
                handle.write(payload)
    manifest = {"schema_version": "0.1", "engine": "check_source.export_page_texts",
                "source_id": source["source_id"], "file_sha256": expected_hash,
                "source_file_path": str(path), "page_count": len(pages),
                "export_status": "complete", "pages": page_records,
                "exported_at": datetime.now(timezone.utc).isoformat(),
                "text_offsets": "Unicode characters in sorted PyMuPDF text; not PDF byte offsets",
                "text_is_untrusted_data": True}
    check_hash()  # Immediately before publishing the manifest.
    temporary = fixed_target(".manifest.json.tmp")
    with temporary.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    try:
        check_hash()
        temporary.replace(manifest_path)
        check_hash()  # Immediately after publishing the manifest.
    except ValueError:
        # A concurrent source change invalidates this export; preserve the page files
        # as data but make the manifest's failure explicit for any later reader.
        if manifest_path.exists():
            manifest["export_status"] = "invalid_source_changed"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        raise
    finally:
        if temporary.exists():
            temporary.unlink()
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf_path")
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--metadata", help="Optional UTF-8 JSON; declarations are recorded, not inferred.")
    parser.add_argument("--output", help="UTF-8 JSON output; stdout if omitted.")
    args = parser.parse_args()
    supplied = json.loads(Path(args.metadata).read_text(encoding="utf-8-sig")) if args.metadata else None
    result = json.dumps(build_source(args.pdf_path, args.source_id, supplied), ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(result + "\n", encoding="utf-8")
    else:
        print(result)


if __name__ == "__main__":
    main()
