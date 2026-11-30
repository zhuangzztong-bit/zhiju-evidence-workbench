"""Spec-driven citation rendering and mechanical checks.

A spec is data: author rules, field fallbacks, per-document-type templates.
Adding a school template means adding a JSON file, not editing code.

The same spec drives both rendering and validation, so "does this entry
follow the standard" is answerable without asking a model. That split is the
point: the renderer produces, the checker rejects, and neither decides
whether the citation is *correct scholarship*.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SPEC_DIR = Path(__file__).resolve().parents[1] / "specs"
SPEC_SUFFIX = ".json"
MAX_SPEC_BYTES = 60_000

_CJK = re.compile(r"[㐀-鿿豈-﫿]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACE = re.compile(r"\s+")
_NAME_SPLIT = re.compile(r"[;；、]")
_PAGE_SPLIT = re.compile(r"[,，;；、]")
_TOKEN = re.compile(r"\{(\?[\w|-]+|/\?|/|[\w]+)\}")
# Both {/} and {/?} close a conditional block; spec authors write either.
_CLOSE_TOKENS = {"/", "/?"}
_METADATA_FIELDS = {
    "title", "authors", "year", "publisher", "place", "journal",
    "volume", "issue", "edition", "language", "degree", "institution",
}
_METADATA_LIMITS = {
    "title": 300, "year": 20, "publisher": 120, "place": 80, "journal": 160,
    "volume": 40, "issue": 40, "edition": 40, "language": 20, "degree": 60,
    "institution": 120,
}
_LABELS = {
    "title": "题名", "authors": "著者", "year": "年份", "publisher": "出版者",
    "place": "出版地", "journal": "刊名", "volume": "卷", "issue": "期",
    "edition": "版本", "language": "语言", "degree": "学位类型", "institution": "授予单位",
}
_NAME_FORMATS = {
    "inverted_initials", "surname_comma_initials", "surname_comma_full",
    "natural", "uppercase_initials",
}


class SpecError(ValueError):
    """A citation spec file is missing, malformed, or internally inconsistent."""


# ------------------------------------------------------------------ text

def clean(value, limit: int = 300) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    return _SPACE.sub(" ", _CONTROL.sub("", value)).strip()[:limit]


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text))


# --------------------------------------------------------------- authors

def authors(source: dict) -> list[str]:
    raw = source.get("authors") or []
    if isinstance(raw, str):
        raw = _NAME_SPLIT.split(raw)
    elif isinstance(raw, bytes):
        raw = _NAME_SPLIT.split(raw.decode("utf-8", "replace"))
    if not isinstance(raw, (list, tuple)):
        return []
    names = []
    for item in raw:
        if isinstance(item, dict):
            given = clean(item.get("firstName") or "", 80)
            family = clean(item.get("lastName") or item.get("name") or "", 80)
            name = f"{given} {family}".strip() if given else family
        else:
            name = clean(item, 120)
        if name:
            names.append(name)
    return names


def _split_name(name: str) -> tuple[str, str] | None:
    """Return (surname, given names); None when the name is a single token."""
    if "," in name:
        surname, given = name.split(",", 1)
        return surname.strip(), given.strip()
    parts = name.split()
    if len(parts) < 2:
        return None
    return parts[-1], " ".join(parts[:-1])


def _initials(given: str) -> str:
    return " ".join(part[0].upper() + "." for part in given.split() if part)


def format_name(name: str, style: str = "inverted_initials") -> str:
    name = clean(name, 120)
    if style == "natural" or has_cjk(name):
        return name
    split = _split_name(name)
    if split is None:
        return name
    surname, given = split
    if style == "surname_comma_full":
        return f"{surname}, {given}" if given else surname
    if style == "surname_comma_initials":
        initials = ", ".join(part[0].upper() + "." for part in given.split() if part)
        return f"{surname}, {initials}" if initials else surname
    if style == "uppercase_initials":
        return f"{surname.upper()} {_initials(given)}".strip()
    return f"{surname} {_initials(given)}".strip()


def gbt_name(name: str) -> str:
    return format_name(name, "inverted_initials")


def apa_name(name: str) -> str:
    return format_name(name, "surname_comma_initials")


def surname(name: str) -> str:
    name = clean(name, 120)
    if has_cjk(name):
        return name
    split = _split_name(name)
    return split[0] if split else name


def _author_text(spec: dict, names: list[str]) -> str:
    rule = spec.get("authors") or {}
    style = rule.get("format", "inverted_initials")
    separator = rule.get("separator", ", ")
    before_last = rule.get("before_last")
    limit = rule.get("truncate_at")
    english = bool(names) and not any(has_cjk(name) for name in names)

    parts = [format_name(name, style) for name in names]
    truncated = False
    if isinstance(limit, int) and limit > 0 and len(parts) > limit:
        parts = parts[:limit]
        truncated = True
    if not parts:
        return ""
    if before_last and len(parts) > 1 and not truncated:
        joined = separator.join(parts[:-1]) + before_last + parts[-1]
    else:
        joined = separator.join(parts)
    if truncated:
        suffix = rule.get("suffix_en" if english else "suffix_zh") or ""
        joined += suffix
    return joined.rstrip(". ")


# ----------------------------------------------------------- descriptors

def document_type(source: dict) -> str:
    if clean(source.get("journal")):
        return "J"
    if clean(source.get("degree")) or clean(source.get("institution")):
        return "D"
    return "M"


def _present(source: dict, field: str) -> bool:
    if field == "authors":
        return bool(authors(source))
    return bool(clean(source.get(field)))


def missing_fields(source: dict, spec: dict | None = None) -> list[str]:
    """Fields a reference entry needs but the record does not have."""
    fallbacks = (spec or {}).get("fallbacks") or {}
    required = ["title", "authors"]
    if not fallbacks.get("year"):
        required.append("year")
    required += ["journal", "volume"] if document_type(source) == "J" else ["publisher", "place"]
    return [_LABELS[field] for field in required
            if not _present(source, field) and not fallbacks.get(field)]


def _year(source: dict, fallbacks: dict) -> str:
    return clean(source.get("year"), 20) or fallbacks.get("year", "")


def pages_value(pages) -> str:
    """Normalise a cited-page value into one printable string."""
    if pages is None:
        return ""
    if isinstance(pages, (list, tuple)):
        parts = []
        for item in pages:
            parts.extend(_PAGE_SPLIT.split(str(item)))
    else:
        parts = _PAGE_SPLIT.split(str(pages))
    seen = []
    for part in parts:
        value = clean(part, 40).replace("–", "-").replace("—", "-")
        value = re.sub(r"^(?:pp?\.?\s*|第\s*)", "", value, flags=re.I)
        value = re.sub(r"\s*页$", "", value).strip()
        if value and value not in seen:
            seen.append(value)
    return ", ".join(seen)


# ---------------------------------------------------------------- specs

def _validate_spec(spec: object, origin: str) -> dict:
    if not isinstance(spec, dict):
        raise SpecError(f"{origin}：规范必须是 JSON 对象。")
    for field in ("id", "name", "types"):
        if field not in spec:
            raise SpecError(f"{origin}：缺少字段 {field}。")
    if not isinstance(spec["id"], str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,39}", spec["id"]):
        raise SpecError(f"{origin}：id 必须是小写字母开头的 2–40 位标识。")
    types = spec["types"]
    if not isinstance(types, dict) or not types:
        raise SpecError(f"{origin}：types 至少要定义一个文献类型。")
    for key, template in types.items():
        if key not in {"M", "J", "D"}:
            raise SpecError(f"{origin}：不支持的文献类型 {key}，只支持 M/J/D。")
        if not isinstance(template, str) or not template.strip():
            raise SpecError(f"{origin}：类型 {key} 的模板为空。")
        tokens = _TOKEN.findall(template)
        opened = sum(1 for token in tokens if token.startswith("?") and token not in _CLOSE_TOKENS)
        closed = sum(1 for token in tokens if token in _CLOSE_TOKENS)
        if opened != closed:
            raise SpecError(f"{origin}：类型 {key} 的条件块没有配对。")
    rule = spec.get("authors") or {}
    if not isinstance(rule, dict):
        raise SpecError(f"{origin}：authors 必须是对象。")
    if rule.get("format") and rule["format"] not in _NAME_FORMATS:
        raise SpecError(f"{origin}：不支持的著者格式 {rule['format']}。")
    if rule.get("truncate_at") is not None and (
            isinstance(rule["truncate_at"], bool) or not isinstance(rule["truncate_at"], int)
            or not 1 <= rule["truncate_at"] <= 99):
        raise SpecError(f"{origin}：truncate_at 必须是 1–99 的整数。")
    fallbacks = spec.get("fallbacks") or {}
    if not isinstance(fallbacks, dict) or set(fallbacks) - _METADATA_FIELDS - {"year"}:
        raise SpecError(f"{origin}：fallbacks 含有不支持的字段。")
    if spec.get("sort") not in {None, "citation_order", "alphabetical"}:
        raise SpecError(f"{origin}：sort 只能是 citation_order 或 alphabetical。")
    if "rank" in spec and (isinstance(spec["rank"], bool) or not isinstance(spec["rank"], int)
                           or not 0 <= spec["rank"] <= 1000):
        raise SpecError(f"{origin}：rank 必须是 0–1000 的整数。")
    return spec


def load_spec(path: Path) -> dict:
    path = Path(path)
    if path.stat().st_size > MAX_SPEC_BYTES:
        raise SpecError(f"{path.name}：规范文件过大。")
    try:
        spec = json.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeError, ValueError) as exc:
        raise SpecError(f"{path.name}：不是有效的 UTF-8 JSON。") from exc
    return _validate_spec(spec, path.name)


def _loaded(directory: Path | None = None) -> tuple[dict[str, dict], list[dict]]:
    """Read every spec file on each call.

    Deliberately uncached: a school template dropped into specs/ takes effect on
    the next request instead of waiting for a restart. Four small JSON reads are
    cheaper than the support ticket for "I added it and nothing changed".
    """
    folder = Path(directory or SPEC_DIR)
    specs, errors = {}, []
    if folder.is_dir():
        for path in sorted(folder.glob("*" + SPEC_SUFFIX)):
            try:
                spec = load_spec(path)
            except (SpecError, OSError) as exc:
                errors.append({"file": path.name, "error": str(exc)})
                continue
            if spec["id"] in specs:
                errors.append({"file": path.name, "error": f"重复的 id：{spec['id']}"})
                continue
            spec["source_file"] = path.name
            specs[spec["id"]] = spec
    return specs, errors


def available(directory: Path | None = None) -> list[dict]:
    """Ordered by the spec's own rank, then id — so GB/T can lead in a Chinese workflow."""
    specs, _ = _loaded(directory)
    ordered = sorted(specs.items(), key=lambda item: (item[1].get("rank", 100), item[0]))
    return [spec_summary(spec) for _, spec in ordered]


def get_spec(spec_id: str, directory: Path | None = None) -> dict:
    if not isinstance(spec_id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,39}", spec_id):
        raise SpecError("引用规范编号无效。")
    specs, _ = _loaded(directory)
    spec = specs.get(spec_id)
    if spec is None:
        raise SpecError("没有这个引用规范：" + spec_id)
    return spec


def spec_errors(directory: Path | None = None) -> list[dict]:
    """Load-time problems, so a bad school template is visible not silent."""
    _, errors = _loaded(directory)
    return list(errors)


# --------------------------------------------------------------- render

def _tidy(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"([,;:])\1+", r"\1", text)
    text = re.sub(r"(?<!\.)\.\.(?!\.)", ".", text)
    return text.strip()


def _expand(template: str, fields: dict) -> str:
    out, visible, pos = [], [True], 0
    for match in _TOKEN.finditer(template):
        if visible[-1]:
            out.append(template[pos:match.start()])
        token = match.group(1)
        pos = match.end()
        if token in _CLOSE_TOKENS:
            if len(visible) > 1:
                visible.pop()
        elif token.startswith("?"):
            names = token[1:].split("|")
            here = visible[-1] and any(fields.get(name) for name in names)
            visible.append(here)
        elif visible[-1]:
            out.append(str(fields.get(token, "")))
    if visible[-1]:
        out.append(template[pos:])
    return _tidy("".join(out))


def _source_text(spec: dict, fields: dict) -> str:
    style = spec.get("source", "place_colon_publisher")
    place, publisher = fields.get("place", ""), fields.get("publisher", "")
    if style == "publisher_only":
        return publisher
    if style == "place_only":
        return place
    if place and publisher:
        return f"{place}: {publisher}"
    return publisher or place


def fields_for(spec: dict, source: dict, pages=None) -> dict:
    fallbacks = spec.get("fallbacks") or {}
    fields = {name: clean(source.get(name), _METADATA_LIMITS.get(name, 200)) for name in _METADATA_FIELDS}
    for name, value in fallbacks.items():
        if not fields.get(name):
            fields[name] = clean(value, _METADATA_LIMITS.get(name, 200) or 200)
    fields["year"] = _year(source, fallbacks)
    fields["authors"] = _author_text(spec, authors(source))
    fields["source"] = _source_text(spec, fields)
    bare = pages_value(pages)
    prefix = spec.get("pages_prefix", ": ")
    fields["pages_bare"] = bare
    fields["pages"] = (prefix + bare) if bare else ""
    return fields


def render(spec: dict, source: dict, pages=None) -> str:
    kind = document_type(source)
    template = spec["types"].get(kind) or spec["types"].get("M")
    return _expand(template, fields_for(spec, source, pages))


def validate(spec: dict, entry: str, source: dict | None = None, pages=None) -> list[dict]:
    """Mechanical checks a spec can decide without judgment.

    Each finding is shaped like a Judge's EVIDENCE row: code, expected, actual.
    Passing here says the entry is well-formed, not that the citation is right.
    """
    findings = []

    def add(code, message, expected, actual):
        findings.append({"code": code, "message": message,
                         "expected": expected, "actual": actual})

    if not isinstance(entry, str) or not entry.strip():
        add("empty", "条目为空。", "非空文本", repr(entry))
        return findings
    text = entry.strip()
    if re.search(r"\.\.(?!\.)", text):
        add("double_period", "出现连续两个句点。", "单个句点", text)
    if re.search(r"\s+[,.;:!?]", text):
        add("space_before_punct", "标点前有多余空格。", "标点紧贴前文", text)
    if re.search(r"[,;:]\s*[,;:]", text):
        add("double_punct", "出现连续标点。", "单个标点", text)
    if "  " in text:
        add("double_space", "出现连续空格。", "单个空格", text)
    terminal = spec.get("terminal")
    if terminal and not text.endswith(terminal):
        add("terminal", "结尾缺少规定标点。", terminal, text[-20:])
    marker = spec.get("require_type_marker")
    if marker:
        pattern = "|".join(re.escape(item) for item in spec["types"])
        if not re.search(r"\[(?:" + pattern + r")\]", text):
            add("type_marker", "缺少文献类型标识。", "[M]/[J]/[D]", text)
    pattern = spec.get("pages_pattern")
    expected_pages = pages_value(pages)
    if pattern and expected_pages and not re.search(pattern, text):
        add("pages_format", "页码格式不符合规范。", pattern, text)
    if source is not None:
        missing = missing_fields(source, spec)
        if missing:
            add("missing_fields", "著录信息不完整。", "、".join(missing), "缺少")
    return findings


def spec_summary(spec: dict) -> dict:
    return {"id": spec["id"], "name": spec.get("name", spec["id"]),
            "description": spec.get("description", ""),
            "types": sorted(spec["types"]), "source_file": spec.get("source_file", "")}


# ------------------------------------------------------------- metadata

def normalize_metadata(values: dict) -> dict:
    if not isinstance(values, dict):
        raise ValueError("著录信息必须是对象。")
    unknown = sorted(set(values) - _METADATA_FIELDS)
    if unknown:
        raise ValueError("不支持的著录字段：" + "、".join(unknown))
    result = {}
    for field, limit in _METADATA_LIMITS.items():
        if field not in values:
            continue
        value = values[field]
        if value is None:
            result[field] = ""
        elif not isinstance(value, str):
            raise ValueError(f"{_LABELS[field]}必须是文字。")
        else:
            result[field] = clean(value, limit)
    if "authors" in values:
        result["authors"] = authors(values)
    return result
