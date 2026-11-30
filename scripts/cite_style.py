"""Reference lists over pluggable citation specs.

Line-style citations (GB/T 7714, APA, Chicago, school templates) are rendered
from JSON specs in ``specs/`` — see :mod:`citation_spec`. BibTeX stays here
because it is a field-based format, not a line template.

Only rearranges fields a human or Zotero supplied. Nothing reads a PDF to infer
a publisher, place or year, and nothing claims the output matches a particular
school's template without that template being loaded as a spec.
"""
from __future__ import annotations

import re
from collections import OrderedDict

import citation_spec
from citation_spec import (  # re-exported: existing callers import these here
    SpecError, apa_name, authors, clean, document_type, format_name, gbt_name,
    has_cjk, missing_fields, normalize_metadata, pages_value, surname,
)

BIBTEX = "bibtex"
STYLE_LABELS = {"gbt7714": "GB/T 7714", "apa7": "APA 7", "chicago-notes": "Chicago 17", "bibtex": "BibTeX"}

_pages = pages_value          # historical name used by tests and callers
STYLES = ("gbt7714", "apa7", "chicago-notes", "school-example", BIBTEX)


def styles() -> list[dict]:
    """Every citation standard available, including any template dropped into specs/."""
    result = [citation_spec.spec_summary(spec) for spec in citation_spec.available()]
    result.append({"id": BIBTEX, "name": "BibTeX", "description": "文献管理软件通用交换格式。",
                   "types": ["article", "book", "phdthesis"], "source_file": ""})
    return result


def style_errors() -> list[dict]:
    """Spec files that failed to load — surfaced so a bad template is never silent."""
    return citation_spec.spec_errors()


def gbt7714(source: dict, pages=None) -> str:
    return citation_spec.render(citation_spec.get_spec("gbt7714"), source, pages)


def apa(source: dict, pages=None) -> str:
    return citation_spec.render(citation_spec.get_spec("apa7"), source, pages)


# ---------------------------------------------------------------- bibtex

def _bib_escape(value: str) -> str:
    value = value.replace("\\", "").replace("{", "").replace("}", "")
    for char in ("&", "%", "$", "#", "_"):
        value = value.replace(char, "\\" + char)
    return " ".join(value.split())


def bibtex_key(source: dict) -> str:
    names = authors(source)
    stem = surname(names[0]) if names else ""
    if not stem:
        stem = clean(source.get("title"), 60) or "ref"
    stem = re.sub(r"[^A-Za-z㐀-鿿]", "", stem) or "ref"
    return f"{stem}{re.sub(r'[^0-9]', '', clean(source.get('year'), 20))}"


def _bib_rows(source: dict, pages) -> list[tuple[str, str]]:
    kind = document_type(source)
    rows = []
    names = authors(source)
    if names:
        rows.append(("author", " and ".join(_bib_escape(name) for name in names)))
    title = clean(source.get("title"), 300)
    if title:
        rows.append(("title", _bib_escape(title)))
    if kind == "J":
        if clean(source.get("journal")):
            rows.append(("journal", _bib_escape(clean(source.get("journal"), 160))))
        for field, key in (("volume", "volume"), ("issue", "number"), ("year", "year")):
            if clean(source.get(field)):
                rows.append((key, _bib_escape(clean(source.get(field), 40))))
    else:
        if kind == "D" and clean(source.get("institution")):
            rows.append(("school", _bib_escape(clean(source.get("institution"), 120))))
        if kind == "M" and clean(source.get("publisher")):
            rows.append(("publisher", _bib_escape(clean(source.get("publisher"), 120))))
        if clean(source.get("place")):
            rows.append(("address", _bib_escape(clean(source.get("place"), 80))))
        if clean(source.get("year")):
            rows.append(("year", _bib_escape(clean(source.get("year"), 20))))
        if kind == "M" and clean(source.get("edition")):
            rows.append(("edition", _bib_escape(clean(source.get("edition"), 40))))
    if pages_value(pages):
        rows.append(("pages", _bib_escape(pages_value(pages))))
    return rows


def bibtex(source: dict, pages=None) -> str:
    kind = document_type(source)
    entry_type = {"J": "article", "D": "phdthesis"}.get(kind, "book")
    rows = _bib_rows(source, pages)
    body = ",\n".join(f"  {key} = {{{value}}}" for key, value in rows)
    return f"@{entry_type}{{{bibtex_key(source)},\n{body}\n}}"


# ------------------------------------------------------------ job wiring

def cited_pages(job: dict, source_id: str) -> list[str]:
    """Cited page strings for one source, in document order, de-duplicated."""
    values = []
    for citation in job.get("citations", []):
        if citation.get("source_id") != source_id:
            continue
        page = clean(citation.get("cited_page"), 100)
        if page and page not in values:
            values.append(page)
    return values


def ordered_sources(job: dict) -> tuple[list[dict], list[dict]]:
    """Sources in first-citation order, then sources nothing points at."""
    sources = job.get("sources", [])
    by_id = {source.get("id"): source for source in sources}
    order = OrderedDict()
    for citation in job.get("citations", []):
        sid = citation.get("source_id")
        if sid in by_id and sid not in order:
            order[sid] = by_id[sid]
    return list(order.values()), [source for source in sources if source.get("id") not in order]


def reference_list(job: dict, style: str = "gbt7714", include_uncited: bool = False) -> str:
    cited, uncited = ordered_sources(job)
    entries = [(source, cited_pages(job, source.get("id"))) for source in cited]
    if include_uncited:
        entries += [(source, []) for source in uncited]
    if not entries:
        return ""
    if style == BIBTEX:
        return "\n\n".join(sorted((bibtex(s, p) for s, p in entries), key=str.casefold)) + "\n"
    try:
        spec = citation_spec.get_spec(style)
    except SpecError as exc:
        raise ValueError(str(exc)) from exc
    rendered = [citation_spec.render(spec, source, pages) for source, pages in entries]
    if spec.get("sort") == "alphabetical":
        rendered.sort(key=str.casefold)
    numbering = spec.get("numbering") or ""
    if numbering:
        rendered = [numbering.replace("{n}", str(index)) + text
                    for index, text in enumerate(rendered, 1)]
    return "\n".join(rendered) + "\n"


def validate_list(job: dict, style: str = "gbt7714", include_uncited: bool = False) -> dict:
    """Mechanical findings per entry; the Judge-side input, not a quality verdict."""
    cited, uncited = ordered_sources(job)
    entries = [(source, cited_pages(job, source.get("id"))) for source in cited]
    if include_uncited:
        entries += [(source, []) for source in uncited]
    if style == BIBTEX:
        return {"style": style, "entries": 0, "findings": [], "checked": False,
                "note": "BibTeX 由文献管理软件解析，本工具不校验。"}
    try:
        spec = citation_spec.get_spec(style)
    except SpecError as exc:
        raise ValueError(str(exc)) from exc
    findings, clean_count = [], 0
    for source, pages in entries:
        entry = citation_spec.render(spec, source, pages)
        issues = citation_spec.validate(spec, entry, source, pages)
        if issues:
            findings.append({"source_id": source.get("id"),
                             "title": clean(source.get("title"), 120),
                             "entry": entry, "issues": issues})
        else:
            clean_count += 1
    return {"style": style, "spec": spec["id"], "entries": len(entries),
            "passed": clean_count, "failed": len(findings),
            "findings": findings, "checked": True}


def summary(job: dict) -> dict:
    """Counts and gaps the UI can show before somebody copies the list."""
    cited, uncited = ordered_sources(job)
    gaps = []
    for source in cited:
        missing = missing_fields(source)
        if missing:
            gaps.append({"source_id": source.get("id"),
                         "title": clean(source.get("title"), 120), "missing": missing})
    return {"cited": len(cited), "uncited": len(uncited), "gaps": gaps}
