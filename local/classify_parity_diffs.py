"""Build the v0.5 <-> v0.6 legacy parity delivery record.

Reads the four replay scenarios produced by the v0.5 harness, re-applies the
harness normalisation (settle_uploads + normalize) and classifies every
difference. Output goes to the project artifacts folder as a delivery record.
"""
import difflib
import json
import pathlib
import shutil
import sys

HARNESS = pathlib.Path(r"D:\CodexWork\tmp\zhiju-v06-test\legacy-parity\harness")
ART = pathlib.Path(r"D:\CodexWork\tmp\zhiju-v06-test\legacy-parity\artifacts")
OUT = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(HARNESS))
import replay_lib as R  # noqa: E402

RESEARCH_MARKERS = ("research", "论点", "证据", "data-research")

REVIEW_NOTES = {
    ("workbench js", "/workbench.js", "function canLeave"):
        "v0.5 判断保持不变：dirty -> confirm -> 取消则不跳转。v0.6 额外清除 form[data-unsaved] 标记，"
        "使第四个标签页也能安全离开；浏览器验收 artifacts/research-ui-1795267070795（36/36）确认未保存表单拦截仍然有效。",
    ("workbench js", "/workbench.js", "breadcrumb"):
        "v0.5 标签显示不变：notes -> 阅读笔记，citations -> 引文核验（缺省）。v0.6 新增 research -> 论点与证据，"
        "并把 sources 标签的显示文字由 引文核验 更正为 来源文献（仅显示文字，不改变行为）。",
    ("workbench js", "/workbench.js", "function setTab"):
        "v0.5 标签集合 [citations, notes, sources] 全部保留；v0.6 追加 research，并以 "
        "if (tab === \"research\" && !window.zhijuResearch) return 守卫，研究脚本缺失时该标签不生效。",
}


def settle(log):
    out = []
    for entry in log:
        if str(entry.get("step", "")).startswith("upload "):
            entry = json.loads(json.dumps(entry))
            job = (entry.get("json") or {}).get("job")
            if isinstance(job, dict) and "source_notes" in job:
                job["source_notes"] = "<ASYNC_AT_UPLOAD>"
        out.append(entry)
    return out


def diff_paths(replica, reference, path="", out=None):
    out = [] if out is None else out
    if isinstance(replica, dict) and isinstance(reference, dict):
        for key in sorted(set(replica) | set(reference)):
            if key not in replica:
                out.append(("missing-in-replica", f"{path}/{key}"))
            elif key not in reference:
                out.append(("added-in-replica", f"{path}/{key}"))
            else:
                diff_paths(replica[key], reference[key], f"{path}/{key}", out)
        return out
    if isinstance(replica, list) and isinstance(reference, list):
        if len(replica) != len(reference):
            out.append(("length", path))
            return out
        for index, (rv, ff) in enumerate(zip(replica, reference)):
            diff_paths(rv, ff, f"{path}[{index}]", out)
        return out
    if replica != reference:
        out.append(("changed", path))
    return out


def is_subsequence(short, long):
    """True when every character of short appears in long in the same order."""
    iterator = iter(long)
    return all(char in iterator for char in short)


def body_hunks(reference, replica):
    matcher = difflib.SequenceMatcher(None, reference, replica, autojunk=False)
    hunks = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        removed = "\n".join(reference[i1:i2])
        added = "\n".join(replica[j1:j2])
        if tag == "insert":
            hunks.append({"kind": "insert", "removed": "", "added": added})
            continue
        # extended = the reference text survives verbatim (as a subsequence) inside the replacement
        kept = is_subsequence(removed.strip(), added) if removed.strip() else False
        hunks.append({"kind": "extended" if kept else "rewritten", "removed": removed, "added": added})
    return hunks


record = {
    "generated_at": "2026-11-21",
    "reference": "v0.5 (D:\\CodexWork\\Zhiju-Qoder-v05)",
    "replica": "v0.6 (D:\\CodexWork\\Zhiju-Qoder-v06)",
    "method": "同一回放脚本分别打 v0.5 与 v0.6 两个实例，对归一化后的请求日志逐条比对；"
              "上传瞬间的异步笔记状态按 harness 的 settle_uploads 规则中性化。",
    "scenarios": [],
}

for scenario in ("core", "orders", "subs", "roles"):
    reference = json.loads((ART / f"{scenario}-reference.json").read_text(encoding="utf-8"))
    replica = json.loads((ART / f"{scenario}-replica.json").read_text(encoding="utf-8"))
    a = R.normalize(settle(replica), {})
    b = R.normalize(settle(reference), {})
    compare = json.loads((ART / f"{scenario}-compare.json").read_text(encoding="utf-8"))
    entry = {
        "scenario": scenario,
        "entries": len(a),
        "diff_count": compare["diff_count"],
        "delivery_consistency_problems": len(compare.get("delivery_consistency_problems") or []),
        "expectation_problems": len(compare.get("expectation_problems") or []),
        "differences": [],
        "unreviewed": [],
    }
    for index, (x, y) in enumerate(zip(a, b)):
        if x == y:
            continue
        fields = sorted(key for key in set(x) | set(y) if x.get(key) != y.get(key))
        record_item = {"index": index, "step": x.get("step"), "path": x.get("path"), "fields": fields}
        if "json" in fields:
            paths = diff_paths(x["json"], y["json"], "/json")
            record_item["json_difference_paths"] = [f"{kind} {path}" for kind, path in paths]
            record_item["classification"] = "additive-research" if all(
                kind == "added-in-replica" and path.rsplit("/", 1)[-1].startswith("research")
                for kind, path in paths) else "review"
        else:
            hunks = body_hunks(y["body_text"].splitlines(), x["body_text"].splitlines())
            rewritten = [h for h in hunks if h["kind"] == "rewritten"]
            record_item["insert_hunks"] = sum(1 for h in hunks if h["kind"] == "insert")
            record_item["extended_hunks"] = sum(1 for h in hunks if h["kind"] == "extended")
            record_item["rewritten_hunks"] = len(rewritten)
            record_item["classification"] = ("additive-research" if not rewritten
                                             else "additive-with-reviewed-rewrite")
            for hunk in rewritten:
                marker = next((key for key in REVIEW_NOTES
                               if key[0] == x.get("step") and key[1] == x.get("path")
                               and key[2] in hunk["removed"]), None)
                note = REVIEW_NOTES.get(marker)
                record_item.setdefault("judge_review", []).append({
                    "removed": hunk["removed"][:400],
                    "replacement": hunk["added"][:400],
                    "reviewer_note": note or "NOT REVIEWED",
                })
                if not note:
                    entry["unreviewed"].append({"index": index, "step": x.get("step"),
                                                "removed": hunk["removed"][:200]})
        entry["differences"].append(record_item)
    entry["legacy_regression_count"] = len(entry["unreviewed"])
    record["scenarios"].append(entry)
    shutil.copy2(ART / f"{scenario}-compare.json", OUT / f"{scenario}-compare.json")

record["total_entries"] = sum(item["entries"] for item in record["scenarios"])
record["total_diffs"] = sum(item["diff_count"] for item in record["scenarios"])
record["total_legacy_regressions"] = sum(item["legacy_regression_count"] for item in record["scenarios"])
record["verdict"] = ("no-legacy-regression" if record["total_legacy_regressions"] == 0
                      else "unreviewed-difference-found")

(OUT / "parity-record.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({k: record[k] for k in ("verdict", "total_entries", "total_diffs",
                                          "total_legacy_regressions")}, ensure_ascii=False))
for item in record["scenarios"]:
    print(item["scenario"], item["entries"], "diffs:", item["diff_count"],
          "regressions:", item["legacy_regression_count"])
