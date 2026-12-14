"""面向人的「主题导图」持久化、快照校验与 Markdown/Mermaid 导出模块。

所有主题导图的生成、主动反问、修改重绘与独立 AI 自检均统一由 Research Harness
（`research_harness.py` 的 `render_topic_map`）驱动，并在会话保存时自动沉淀至 `topic_maps` 表。
本模块负责 `topic_maps` 表结构初始化、列表/详情/删除、原文锚点逐字核验（INV-02）与导出。
"""

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from markdown_export import (
    chapter_title_at, markdown_quote, markdown_text, strip_inline_citations, write_markdown,
)


TM_VISUAL_FORMS = (
    "tree", "radial", "org", "timeline", "flowchart",
    "fishbone", "cycle", "pyramid", "matrix", "network",
)
TM_FORM_LABELS = {
    "tree": "树状 · 思维导图",
    "radial": "辐射状 · 中心发散",
    "org": "层级图 · 垂直结构树",
    "timeline": "线状 · 叙事时间轴",
    "flowchart": "流程状 · 因果推演",
    "fishbone": "鱼骨图 · 根因剖析",
    "cycle": "环状 · 循环闭环",
    "pyramid": "金字塔 · 逐层递进",
    "matrix": "面状 · 板块对照",
    "network": "网状 · 主题关联",
}


class TopicMapError(Exception):
    """可直接展示给用户的主题导图业务错误。"""


def _tm_sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prepare_topic_map_tables(db):
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS topic_maps (
            map_id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id),
            snapshot_hash TEXT NOT NULL,
            topic TEXT NOT NULL,
            title TEXT NOT NULL,
            visual_form TEXT NOT NULL DEFAULT 'tree',
            ai_recommended_form TEXT NOT NULL DEFAULT 'tree',
            form_reason TEXT NOT NULL DEFAULT '',
            analysis_json TEXT NOT NULL DEFAULT '{}',
            map_json TEXT NOT NULL DEFAULT '{}',
            provider TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS topic_maps_by_doc
        ON topic_maps (document_id, snapshot_hash, updated_at DESC);
    """)


def _tm_load_doc(db, document_id):
    row = db.execute("""
        SELECT document_id, title, normalized_text, text_hash, char_count
        FROM source_documents
        WHERE document_id = ?
    """, (document_id,)).fetchone()
    if row is None:
        raise TopicMapError("未找到对应书籍快照。")
    return dict(row)


def _tm_reverify_map_evidence(db, source, map_data, stored_snapshot_hash):
    """核对锚点的来源与实际快照，外部资料的坐标始终独立于原著。"""
    has_references = db.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'external_references' AND type = 'table'"
    ).fetchone()
    nodes = []
    for node in map_data.get("nodes") or []:
        evidence = []
        for ev in node.get("evidence") or []:
            item = {**ev, "valid": False}
            start, end = ev.get("start_offset"), ev.get("end_offset")
            if type(start) is not int or type(end) is not int or not 0 <= start < end:
                evidence.append(item)
                continue
            if ev.get("source_kind") == "reference":
                row = db.execute("""
                    SELECT text_hash, substr(normalized_text, ?, ?) AS quote
                    FROM external_references WHERE ref_id = ?
                """, (start + 1, end - start, ev.get("ref_id"))).fetchone() if has_references else None
                actual = row["quote"] if row and row["text_hash"] == ev.get("snapshot_hash") else ""
            elif ev.get("document_id", source["document_id"]) == source["document_id"]:
                expected = ev.get("snapshot_hash") or stored_snapshot_hash
                actual = source["normalized_text"][start:end] if expected == source["text_hash"] else ""
                item["document_id"] = source["document_id"]
            else:
                actual = ""
            if len(actual) == end - start and _tm_sha256(actual) == ev.get("quote_hash"):
                item.update(valid=True, quote=actual)
            evidence.append(item)
        nodes.append({**node, "evidence": evidence})
    return {**map_data, "nodes": nodes}


def _tm_row_to_dict(db, row, source):
    try:
        analysis = json.loads(row["analysis_json"] or "{}")
    except ValueError:
        analysis = {}
    try:
        map_data = json.loads(row["map_json"] or "{}")
    except ValueError:
        map_data = {}
    map_data = _tm_reverify_map_evidence(db, source, map_data, row["snapshot_hash"])
    return {
        "map_id": row["map_id"],
        "document_id": row["document_id"],
        "snapshot_hash": row["snapshot_hash"],
        "topic": row["topic"],
        "title": row["title"],
        "visual_form": row["visual_form"],
        "ai_recommended_form": row["ai_recommended_form"],
        "form_reason": row["form_reason"],
        "analysis": analysis,
        "nodes": map_data.get("nodes") or [],
        "edges": map_data.get("edges") or [],
        "stats": map_data.get("stats") or {
            "node_count": len(map_data.get("nodes") or []),
            "edge_count": len(map_data.get("edges") or []),
            "grounded_nodes": sum(1 for n in (map_data.get("nodes") or []) if n.get("evidence")),
        },
        "provider": row["provider"] or "",
        "model": row["model"] or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_topic_maps(db, document_id):
    prepare_topic_map_tables(db)
    source = _tm_load_doc(db, document_id)
    rows = db.execute("""
        SELECT map_id, document_id, snapshot_hash, topic, title, visual_form,
               ai_recommended_form, form_reason, map_json, provider, model, created_at, updated_at
        FROM topic_maps
        WHERE document_id = ?
        ORDER BY updated_at DESC
    """, (document_id,)).fetchall()
    items = []
    for r in rows:
        try:
            m = json.loads(r["map_json"] or "{}")
        except ValueError:
            m = {}
        nodes = m.get("nodes") or []
        items.append({
            "map_id": r["map_id"],
            "document_id": r["document_id"],
            "snapshot_hash": r["snapshot_hash"],
            "snapshot_matches": r["snapshot_hash"] == source["text_hash"],
            "topic": r["topic"],
            "title": r["title"],
            "visual_form": r["visual_form"],
            "ai_recommended_form": r["ai_recommended_form"],
            "form_reason": r["form_reason"],
            "node_count": len(nodes),
            "grounded_nodes": sum(1 for n in nodes if n.get("evidence")),
            "provider": r["provider"] or "",
            "model": r["model"] or "",
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        })
    return items


def get_topic_map(db, document_id, map_id):
    prepare_topic_map_tables(db)
    source = _tm_load_doc(db, document_id)
    row = db.execute("""
        SELECT * FROM topic_maps WHERE document_id = ? AND map_id = ?
    """, (document_id, map_id)).fetchone()
    if row is None:
        raise TopicMapError("未找到指定主题导图。")
    return _tm_row_to_dict(db, row, source)


def delete_topic_map(db, document_id, map_id):
    prepare_topic_map_tables(db)
    with db:
        cur = db.execute(
            "DELETE FROM topic_maps WHERE document_id = ? AND map_id = ?",
            (document_id, map_id),
        )
    return {"deleted": cur.rowcount > 0, "map_id": map_id}


def render_topic_map_markdown(db, document_id, map_id):
    """生成带 Mermaid 示意图、主题深度解析与逐字原著引文的 Markdown 文本。"""
    source = _tm_load_doc(db, document_id)
    tm = get_topic_map(db, document_id, map_id)
    form = tm["visual_form"]
    form_label = TM_FORM_LABELS.get(form, form)

    lines = [
        f"# {markdown_text(tm['title'])}",
        "",
        f"- **作品**：《{markdown_text(source['title'])}》",
        f"- **研究主题**：{markdown_text(tm['topic'])}",
        f"- **视觉形态**：{form_label}",
        f"- **AI 选型理由**：{markdown_text(tm.get('form_reason') or '')}",
        f"- **原文快照**：`{tm['snapshot_hash'][:12]}`",
        "",
    ]

    analysis = tm.get("analysis") or {}
    if analysis.get("thesis"):
        lines.extend([
            "## 一、主题核心解析",
            "",
            markdown_text(strip_inline_citations(analysis["thesis"])),
            "",
        ])
        for idx, dim in enumerate(analysis.get("dimensions") or [], start=1):
            lines.append(f"### {idx}. {markdown_text(dim.get('title') or '')}")
            if dim.get("summary"):
                lines.append(markdown_text(strip_inline_citations(dim["summary"])))
            if dim.get("key_tension"):
                lines.append(f"- **核心张力**：{markdown_text(strip_inline_citations(dim['key_tension']))}")
            lines.append("")

    nodes = tm.get("nodes") or []
    edges = tm.get("edges") or []
    children_map = {}
    for n in nodes:
        pid = n.get("parent_id")
        if pid:
            children_map.setdefault(pid, []).append(n)
    root = next((n for n in nodes if n["id"] == "root"), nodes[0] if nodes else None)

    lines.extend(["## 二、结构化导图（Mermaid）", ""])
    if form == "tree" and root and not edges:
        lines.append("```mermaid")
        lines.append("mindmap")
        safe_root = root["label"].replace('"', "'")
        lines.append(f'  root(("{safe_root}"))')

        def _walk_mm(nid, depth):
            indent = "  " * depth
            for ch in children_map.get(nid, []):
                lbl = ch["label"].replace('"', "'")
                lines.append(f'{indent}"{lbl}"')
                _walk_mm(ch["id"], depth + 1)

        _walk_mm(root["id"], 2)
        lines.append("```")
    else:
        lines.append("```mermaid")
        lines.append("flowchart LR" if form in ("timeline", "cycle", "flowchart", "fishbone") else "flowchart TD")
        has_root_edge = any(e.get("source") == "root" or e.get("target") == "root" for e in edges)
        for n in nodes:
            if n["id"] == "root" and form in ("cycle", "network") and not has_root_edge:
                continue
            lbl = n["label"].replace('"', "'")
            lines.append(f'  {n["id"]}["{lbl}"]')
        if edges:
            for e in edges:
                el = (e.get("label") or "").replace('"', "'")
                if el:
                    lines.append(f'  {e["source"]} -->|"{el}"| {e["target"]}')
                else:
                    lines.append(f'  {e["source"]} --> {e["target"]}')
        else:
            for n in nodes:
                if n.get("parent_id"):
                    lines.append(f'  {n["parent_id"]} --> {n["id"]}')
        lines.append("```")
    lines.append("")

    lines.extend(["## 三、导图节点与引用依据", ""])

    def _walk_outline(nid, level):
        node = next((x for x in nodes if x["id"] == nid), None)
        if not node:
            return
        if nid != "root":
            prefix = "  " * max(0, level - 1) + "-"
            tag = f" `{node['tag']}`" if node.get("tag") else ""
            lines.append(f"{prefix} **{markdown_text(node['label'])}**{tag}：{markdown_text(node.get('summary') or '')}")
            for ev in node.get("evidence") or []:
                if ev.get("source_kind") == "reference":
                    ch = f"外部考据 · {ev.get('work_title') or '本地资料'}"
                else:
                    ch = ev.get("chapter_title") or chapter_title_at(db, document_id, ev.get("start_offset", 0)) or "正文"
                if ev.get("valid", True) and ev.get("quote"):
                    lines.append(f"{'  ' * level}> 「{markdown_quote(ev['quote'])}」 —— {markdown_text(ch)}")
                else:
                    lines.append(f"{'  ' * level}> *（原快照引文不可用）*")
        for ch in children_map.get(nid, []):
            _walk_outline(ch["id"], level + 1)

    if root:
        _walk_outline(root["id"], 0)
    lines.append("")
    return "\n".join(lines)


def export_topic_map_markdown(db, document_id, map_id, target_path):
    content = render_topic_map_markdown(db, document_id, map_id)
    write_markdown(Path(target_path), content)
    return {"path": str(target_path), "bytes": len(content.encode("utf-8"))}


def topic_maps_main():
    db_path = Path(sys.argv[1])
    raw_line = sys.stdin.readline()
    request = json.loads(raw_line)
    command = request.get("command")
    try:
        with closing(sqlite3.connect(db_path, timeout=15.0)) as db:
            db.row_factory = sqlite3.Row
            prepare_topic_map_tables(db)
            if command == "list":
                data = list_topic_maps(db, request["document_id"])
            elif command == "get":
                data = get_topic_map(db, request["document_id"], request["map_id"])
            elif command == "delete":
                data = delete_topic_map(db, request["document_id"], request["map_id"])
            elif command == "export_markdown":
                data = export_topic_map_markdown(
                    db, request["document_id"], request["map_id"], request["target_path"],
                )
            else:
                raise TopicMapError("不支持的主题导图操作。")
        reply = {"status": "success", "data": data}
    except TopicMapError as error:
        reply = {"status": "failure", "error": str(error)}
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
        reply = {"status": "failure", "error": f"主题导图操作失败（{type(error).__name__}），请重试。"}
    print(json.dumps(reply, ensure_ascii=True))


if __name__ == "__main__":
    topic_maps_main()
