"""离线精选知识包校验与打包工具（FR-01 / ARCH §7.1 / T13 / INV-02 / INV-10）。

用法：
  python3 backend/curated_bundle_tool.py build <底本路径> <草稿JSON> <输出JSON> \\
      --edition "底本版本说明" --license "权利与许可说明" [--coverage "覆盖范围说明"]
  python3 backend/curated_bundle_tool.py verify <底本路径> <精选包JSON>
"""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
for _sub in ("core", "library", "knowledge", "research"):
    _p = str(_BACKEND_ROOT / _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import corpus
import knowledge_engine as ke


class CuratedBundleError(Exception):
    """精选包打包或校验错误。"""


def sha256_str(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_normalized_source(source_path):
    path = Path(source_path)
    if not path.is_file():
        raise CuratedBundleError(f"找不到底本文件：{path}")
    raw, document_format = corpus.read_import_file(path)
    title, text, _, _ = corpus.parse_import_file(path, raw, document_format)  # 精选包工具只使用原文与作品标题。
    return {
        "title": title,
        "text": text,
        "text_hash": sha256_str(text),
        "char_count": len(text),
    }


def _resolve_and_verify_anchor(text, item, label):
    quote = item.get("quote")
    if not isinstance(quote, str) or not 2 <= len(quote.strip()) <= 240:
        raise CuratedBundleError(f"{label} 缺少有效的 2–240 字原文引文。")
    start = item.get("start_offset")
    end = item.get("end_offset")
    if isinstance(start, int) and isinstance(end, int):
        if not 0 <= start < end <= len(text):
            raise CuratedBundleError(f"{label} 提供的原文坐标 [{start}, {end}) 越界。")
        if text[start:end] != quote:
            raise CuratedBundleError(f"{label} 坐标 [{start}, {end}) 处原文与引文不一致。")
    else:
        pos = text.find(quote)
        if pos < 0:
            raise CuratedBundleError(f"{label} 引文在底本中未逐字出现：「{quote[:32]}」")
        if text.find(quote, pos + 1) >= 0:
            raise CuratedBundleError(
                f"{label} 引文在底本中出现多次，请提供明确 start_offset/end_offset：「{quote[:32]}」"
            )
        start, end = pos, pos + len(quote)
    expected_hash = item.get("quote_hash")
    actual_hash = sha256_str(quote)
    if expected_hash is not None and expected_hash != actual_hash:
        raise CuratedBundleError(f"{label} 的 quote_hash 校验失败。")
    return start, end, actual_hash


def build_curated_bundle(source_path, draft_path, output_path, source_edition=None, license_note=None, coverage_label=None):
    """依据真实底本校验并生成符合 Subtext bundle_version=1 规范的离线精选知识包。"""
    source = _load_normalized_source(source_path)
    text = source["text"]
    try:
        draft = json.loads(Path(draft_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise CuratedBundleError("无法解析草稿 JSON 文件。") from error
    if not isinstance(draft, dict):
        raise CuratedBundleError("草稿 JSON 顶层必须是对象。")

    edition = (source_edition or draft.get("source_edition") or "").strip()
    lic = (license_note or draft.get("license_note") or "").strip()
    if not edition or not lic:
        raise CuratedBundleError("必须明确提供底本版本说明（source_edition）与权利许可说明（license_note）。")
    cov = (coverage_label or draft.get("coverage_label") or f"离线精选 · {edition}").strip()

    entities_out = []
    entity_names = set()
    grounding_nodes = []
    for idx, ent in enumerate(draft.get("entities", [])):
        if not isinstance(ent, dict) or not str(ent.get("name", "")).strip():
            raise CuratedBundleError(f"第 {idx + 1} 个人物缺少名称。")
        name = str(ent["name"]).strip()[:60]
        entity_names.add(name)
        facts_out = []
        for f_idx, fact in enumerate(ent.get("facts", [])):
            claim_type = fact.get("claim_type", "explicit_fact")
            if claim_type not in ke.CLAIM_TYPES_ALLOWED:
                raise CuratedBundleError(f"人物「{name}」第 {f_idx + 1} 条断言类型无效：{claim_type}")
            content = str(fact.get("content", "")).strip()
            if not content:
                raise CuratedBundleError(f"人物「{name}」第 {f_idx + 1} 条断言缺少内容。")
            s, e, qh = _resolve_and_verify_anchor(text, fact, f"人物「{name}」断言 #{f_idx + 1}")
            fact_id = f"ent:{name}:{f_idx}"
            grounding_nodes.append({"id": fact_id, "grounded": True, "supports_from": []})
            facts_out.append({
                "claim_type": claim_type,
                "content": content[:320],
                "attribution": str(fact.get("attribution", "")).strip()[:80],
                "quote": fact["quote"],
                "start_offset": s,
                "end_offset": e,
                "quote_hash": qh,
            })
        if not facts_out:
            raise CuratedBundleError(f"人物「{name}」没有任何通过原文锚定的断言，按规范拒绝打包。")
        entities_out.append({
            "name": name,
            "aliases": [str(a).strip()[:40] for a in ent.get("aliases", []) if str(a).strip() and str(a).strip() != name][:12],
            "role_summary": str(ent.get("role_summary", "")).strip()[:180],
            "facts": facts_out,
        })

    rels_out = []
    for r_idx, rel in enumerate(draft.get("relationships", [])):
        src_name = str(rel.get("source_name", "")).strip()
        dst_name = str(rel.get("target_name", "")).strip()
        if not src_name or not dst_name or src_name == dst_name:
            raise CuratedBundleError(f"第 {r_idx + 1} 条关系缺少有效的双侧人物名称。")
        kind = rel.get("relation_kind", "inferred")
        if kind not in ke.RELATION_KINDS:
            raise CuratedBundleError(f"第 {r_idx + 1} 条关系类型无效：{kind}")
        s, e, qh = _resolve_and_verify_anchor(text, rel, f"关系「{src_name}→{dst_name}」")
        grounding_nodes.append({"id": f"rel:{r_idx}", "grounded": True, "supports_from": []})
        rels_out.append({
            "source_name": src_name,
            "target_name": dst_name,
            "relation_kind": kind,
            "label": str(rel.get("label", "")).strip()[:40] or ke.RELATION_KINDS[kind],
            "narrative_stage": str(rel.get("narrative_stage", "")).strip()[:40],
            "claim_type": rel.get("claim_type", "explicit_fact"),
            "content": str(rel.get("content", "")).strip()[:300],
            "quote": rel["quote"],
            "start_offset": s,
            "end_offset": e,
            "quote_hash": qh,
        })

    events_out = []
    for e_idx, ev in enumerate(draft.get("events", [])):
        title = str(ev.get("title", "")).strip()[:80]
        if not title:
            raise CuratedBundleError(f"第 {e_idx + 1} 条事件缺少标题。")
        kind = ev.get("event_kind", "actual")
        if kind not in ke.EVENT_KINDS:
            raise CuratedBundleError(f"事件「{title}」类型无效：{kind}")
        s, e, qh = _resolve_and_verify_anchor(text, ev, f"事件「{title}」")
        grounding_nodes.append({"id": f"ev:{e_idx}", "grounded": True, "supports_from": []})
        events_out.append({
            "title": title,
            "summary": str(ev.get("summary", "")).strip()[:300] or title,
            "event_kind": kind,
            "time_label": str(ev.get("time_label", "")).strip()[:40],
            "location": str(ev.get("location", "")).strip()[:40],
            "participants": [str(p).strip()[:40] for p in ev.get("participants", []) if str(p).strip()][:8],
            "story_order_hint": int(ev.get("story_order_hint", e_idx + 1)),
            "claim_type": ev.get("claim_type", "explicit_fact"),
            "quote": ev["quote"],
            "start_offset": s,
            "end_offset": e,
            "quote_hash": qh,
        })

    if not grounding_nodes:
        raise CuratedBundleError("精选包没有任何可锚定条目，无法生成空包。")
    grounded = ke.validate_grounding_closure(grounding_nodes)
    if len(grounded) != len(grounding_nodes):
        raise CuratedBundleError("存在未通过基础接地闭包的候选条目。")

    bundle = {
        "bundle_version": 1,
        "work_title": source["title"],
        "source_edition": edition,
        "license_note": lic,
        "coverage_label": cov,
        "expected_text_hash": source["text_hash"],
        "expected_char_count": source["char_count"],
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "entities": entities_out,
        "relationships": rels_out,
        "events": events_out,
    }
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "output_path": str(out),
        "expected_text_hash": source["text_hash"],
        "entity_count": len(entities_out),
        "relationship_count": len(rels_out),
        "event_count": len(events_out),
        "grounded_count": len(grounded),
    }


def verify_curated_bundle(source_path, bundle_path):
    """校验离线精选知识包与指定底本的 SHA-256、版权许可及全部原文锚点。"""
    source = _load_normalized_source(source_path)
    text = source["text"]
    try:
        bundle = json.loads(Path(bundle_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise CuratedBundleError("精选知识包 JSON 损坏或无法读取。") from error
    if not isinstance(bundle, dict) or bundle.get("bundle_version") != 1:
        raise CuratedBundleError("不支持的精选知识包版本。")
    if not str(bundle.get("source_edition", "")).strip() or not str(bundle.get("license_note", "")).strip():
        raise CuratedBundleError("精选知识包缺少底本来源或权利许可说明。")
    if bundle.get("expected_text_hash") != source["text_hash"]:
        raise CuratedBundleError("精选知识包的 expected_text_hash 与底本原文 SHA-256 不匹配。")

    checked = 0
    for ent in bundle.get("entities", []):
        name = ent.get("name", "?")
        for idx, fact in enumerate(ent.get("facts", [])):
            _resolve_and_verify_anchor(text, fact, f"人物「{name}」断言 #{idx + 1}")
            checked += 1
    for idx, rel in enumerate(bundle.get("relationships", [])):
        _resolve_and_verify_anchor(text, rel, f"关系 #{idx + 1}")
        checked += 1
    for idx, ev in enumerate(bundle.get("events", [])):
        _resolve_and_verify_anchor(text, ev, f"事件 #{idx + 1}")
        checked += 1
    if checked == 0:
        raise CuratedBundleError("精选知识包内无有效原文锚定条目。")
    return {
        "verified": True,
        "work_title": source["title"],
        "expected_text_hash": source["text_hash"],
        "anchors_verified": checked,
        "entity_count": len(bundle.get("entities", [])),
        "relationship_count": len(bundle.get("relationships", [])),
        "event_count": len(bundle.get("events", [])),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Subtext 离线精选知识包校验与打包工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="依据底本校验草稿并输出 v1 精选知识包")
    p_build.add_argument("source", help="底本文件（TXT / Markdown / 无 DRM EPUB）")
    p_build.add_argument("draft", help="草稿 JSON 文件")
    p_build.add_argument("output", help="输出的已校验精选包 JSON 文件")
    p_build.add_argument("--edition", default=None, help="底本版本说明")
    p_build.add_argument("--license", default=None, help="底本与知识包许可说明")
    p_build.add_argument("--coverage", default=None, help="覆盖范围说明")

    p_verify = sub.add_parser("verify", help="对照底本严格校验已有精选知识包")
    p_verify.add_argument("source", help="底本文件")
    p_verify.add_argument("bundle", help="精选知识包 JSON 文件")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "build":
            report = build_curated_bundle(
                args.source, args.draft, args.output,
                source_edition=args.edition, license_note=args.license, coverage_label=args.coverage,
            )
        else:
            report = verify_curated_bundle(args.source, args.bundle)
        print(json.dumps({"status": "success", "data": report}, ensure_ascii=False, indent=2))
        return 0
    except (CuratedBundleError, corpus.CorpusError) as error:
        print(json.dumps({"status": "failure", "error": str(error)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
