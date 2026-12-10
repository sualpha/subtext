"""文学 Wiki 可重建知识卡（FR-11 / INV-15）与标签化个人研究专题（FR-08 / FR-14 P1a）。"""

import asyncio
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

if "CancelToken" not in globals():
    from agent_runtime import CancelToken, ctl, read_agent_request, run_cancellable

if "MarkdownExportError" not in globals():
    from markdown_export import MarkdownExportError, chapter_title_at, markdown_quote, markdown_text, write_markdown
if "EngineError" not in globals():
    try:
        from engine_settings import (
            EngineError, MeteredModel, StructuredModel, resolve_task_profile, task_model_error,
        )
    except ImportError:
        class EngineError(Exception):
            pass
        MeteredModel = None
        StructuredModel = object
        resolve_task_profile = None
        task_model_error = None
if "get_llm_wiki_index" not in globals():
    try:
        from llm_wiki_engine import (
            _lw_chapter_count, _lw_chapter_digests, _lw_default_chapter_indices, prepare_llm_wiki_tables,  # 共用章节计数和批次选择规则。
            compile_llm_wiki_chapters, get_llm_wiki_index, read_llm_wiki_page,
            render_llm_wiki_notebook_markdown, search_llm_wiki,
        )
    except ImportError:
        compile_llm_wiki_chapters = None
        get_llm_wiki_index = None
        read_llm_wiki_page = None
        render_llm_wiki_notebook_markdown = None
        search_llm_wiki = None


VALID_CARD_KINDS = {"entity", "event", "session"}
VALID_TOPIC_ITEM_KINDS = {"study", "session", "wiki_card", "note"}
CLAIM_LABELS = {
    "explicit_fact": "原文事实",
    "attribution": "人物言说/视角",
    "inference": "文本推断",
    "interpretation": "文学解读",
    "structural": "结构信息",
}


class WikiTopicError(Exception):
    """可直接展示给用户的 Wiki 知识卡或专题错误。"""


def sha256_str(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prepare_wiki_tables(db):
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS wiki_card_snapshots (
            card_id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id),
            snapshot_hash TEXT NOT NULL,
            card_kind TEXT NOT NULL,
            subject_id TEXT NOT NULL,
            version INTEGER NOT NULL CHECK (version >= 1),
            title TEXT NOT NULL,
            scope_label TEXT NOT NULL,
            content_json TEXT NOT NULL,
            dependencies_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS wiki_cards_by_subject
        ON wiki_card_snapshots (document_id, card_kind, subject_id, version DESC);

        CREATE TABLE IF NOT EXISTS research_topics (
            topic_id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id),
            snapshot_hash TEXT NOT NULL,
            title TEXT NOT NULL,
            tags_json TEXT NOT NULL,
            thesis_note TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS research_topics_by_doc
        ON research_topics (document_id, updated_at DESC);

        CREATE TABLE IF NOT EXISTS research_topic_items (
            item_id TEXT PRIMARY KEY,
            topic_id TEXT NOT NULL REFERENCES research_topics(topic_id) ON DELETE CASCADE,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id),
            item_kind TEXT NOT NULL,
            ref_id TEXT NOT NULL,
            personal_note TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS research_topic_items_by_topic
        ON research_topic_items (topic_id, created_at ASC);
    """)


def table_exists(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def load_source(db, document_id):
    row = db.execute("""
        SELECT document_id, title, filename, text_hash, char_count, normalized_text
        FROM source_documents WHERE document_id = ?
    """, (document_id,)).fetchone()
    if row is None:
        raise WikiTopicError("找不到对应的原文快照。")
    return row


def verify_quote(source, start_offset, end_offset, quote_hash):
    text = source["normalized_text"]
    if type(start_offset) is int and type(end_offset) is int and 0 <= start_offset < end_offset <= len(text):
        q = text[start_offset:end_offset]
        if sha256_str(q) == quote_hash:
            return q
    return None


def _load_assertion_evidence(db, source, assertion_id):
    if not table_exists(db, "knowledge_evidence_links"):
        return []
    links = []
    for lk in db.execute("""
        SELECT start_offset, end_offset, quote_hash, chapter, stance
        FROM knowledge_evidence_links WHERE assertion_id = ? ORDER BY start_offset ASC
    """, (assertion_id,)):
        links.append({
            "start_offset": lk["start_offset"],
            "end_offset": lk["end_offset"],
            "quote_hash": lk["quote_hash"],
            "chapter": lk["chapter"],
            "stance": lk["stance"],
            "quote": verify_quote(source, lk["start_offset"], lk["end_offset"], lk["quote_hash"]),
        })
    return links


def generate_wiki_card(db, document_id, card_kind, subject_id):
    """从已评估知识或已复核研究会话生成可重建的 Wiki 知识卡新版本，保留历史快照（FR-11 / INV-15）。"""
    prepare_wiki_tables(db)
    if card_kind not in VALID_CARD_KINDS:
        raise WikiTopicError("不支持的知识卡类型。")
    source = load_source(db, document_id)
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")

    dependencies = {"assertions": {}, "entity_lifecycle": None, "turn_ids": []}
    sections = []
    scope_label = "当前原文快照"

    if card_kind == "entity":
        if not table_exists(db, "knowledge_entities"):
            raise WikiTopicError("当前作品尚未构建人物知识。")
        ent = db.execute(
            "SELECT * FROM knowledge_entities WHERE document_id = ? AND entity_id = ?",
            (document_id, subject_id),
        ).fetchone()
        if ent is None:
            raise WikiTopicError("找不到对应的人物实体。")
        title = f"人物卡 · {ent['name']}"
        dependencies["entity_lifecycle"] = ent["lifecycle"]
        aliases = json.loads(ent["aliases_json"])
        assertions = db.execute("""
            SELECT * FROM knowledge_assertions
            WHERE document_id = ? AND subject_kind = 'entity' AND subject_id = ?
              AND verification <> 'rejected'
            ORDER BY updated_at DESC
        """, (document_id, subject_id)).fetchall()
        fact_entries, interp_entries = [], []
        for a in assertions:
            dependencies["assertions"][a["assertion_id"]] = {
                "revision": a["revision"],
                "lifecycle": a["lifecycle"],
                "verification": a["verification"],
            }
            scope_label = a["scope_label"] or scope_label
            entry = {
                "assertion_id": a["assertion_id"],
                "claim_type": a["claim_type"],
                "lifecycle": a["lifecycle"],
                "verification": a["verification"],
                "attribution": a["attribution"],
                "content": a["content"],
                "evidence": _load_assertion_evidence(db, source, a["assertion_id"]),
            }
            if a["claim_type"] in {"explicit_fact", "attribution", "structural"}:
                fact_entries.append(entry)
            else:
                interp_entries.append(entry)

        # 关联关系
        rel_entries = []
        if table_exists(db, "knowledge_relationships"):
            for rel in db.execute("""
                SELECT r.*, s.name AS src_name, t.name AS dst_name, a.content, a.revision, a.lifecycle, a.verification
                FROM knowledge_relationships r
                JOIN knowledge_entities s ON s.entity_id = r.source_entity_id
                JOIN knowledge_entities t ON t.entity_id = r.target_entity_id
                JOIN knowledge_assertions a ON a.assertion_id = r.assertion_id
                WHERE r.document_id = ? AND (r.source_entity_id = ? OR r.target_entity_id = ?)
                  AND a.verification <> 'rejected'
            """, (document_id, subject_id, subject_id)):
                dependencies["assertions"][rel["assertion_id"]] = {
                    "revision": rel["revision"],
                    "lifecycle": rel["lifecycle"],
                    "verification": rel["verification"],
                }
                rel_entries.append({
                    "assertion_id": rel["assertion_id"],
                    "claim_type": "structural",
                    "lifecycle": rel["lifecycle"],
                    "verification": rel["verification"],
                    "attribution": None,
                    "content": f"{rel['src_name']} ↔ {rel['dst_name']}（{rel['label']} · {rel['narrative_stage']}）：{rel['content']}",
                    "evidence": _load_assertion_evidence(db, source, rel["assertion_id"]),
                })

        sections = [
            {"heading": "身份与别名", "kind": "meta", "summary": ent["role_summary"], "aliases": aliases, "entries": []},
            {"heading": "原文事实与人物言说（L2）", "kind": "facts", "entries": fact_entries},
            {"heading": "关联人物关系", "kind": "relations", "entries": rel_entries},
            {"heading": "性格与处境解读（非客观事实，不回流）", "kind": "interpretations", "entries": interp_entries},
        ]

    elif card_kind == "event":
        if not table_exists(db, "knowledge_events"):
            raise WikiTopicError("当前作品尚未构建事件知识。")
        ev = db.execute(
            "SELECT * FROM knowledge_events WHERE document_id = ? AND event_id = ?",
            (document_id, subject_id),
        ).fetchone()
        if ev is None:
            raise WikiTopicError("找不到对应的事件实体。")
        a = db.execute(
            "SELECT * FROM knowledge_assertions WHERE assertion_id = ?", (ev["assertion_id"],)
        ).fetchone()
        if a is None:
            raise WikiTopicError("事件缺少对应的知识断言。")
        title = f"事件卡 · {ev['title']}"
        scope_label = a["scope_label"] or scope_label
        dependencies["assertions"][a["assertion_id"]] = {
            "revision": a["revision"],
            "lifecycle": a["lifecycle"],
            "verification": a["verification"],
        }
        sections = [
            {
                "heading": "事件要素",
                "kind": "meta",
                "summary": f"类型：{ev['event_kind']} · 时间：{ev['time_label']} · 地点：{ev['location']}",
                "aliases": json.loads(ev["participants_json"]),
                "entries": [],
            },
            {
                "heading": "原文依据与叙述",
                "kind": "facts",
                "entries": [{
                    "assertion_id": a["assertion_id"],
                    "claim_type": a["claim_type"],
                    "lifecycle": a["lifecycle"],
                    "verification": a["verification"],
                    "attribution": a["attribution"],
                    "content": ev["summary"],
                    "evidence": _load_assertion_evidence(db, source, a["assertion_id"]),
                }],
            },
        ]

    else:  # session -> 专题知识卡
        if not table_exists(db, "research_sessions"):
            raise WikiTopicError("找不到对应的研究会话。")
        sess = db.execute(
            "SELECT * FROM research_sessions WHERE document_id = ? AND session_id = ?",
            (document_id, subject_id),
        ).fetchone()
        if sess is None:
            raise WikiTopicError("找不到对应的研究会话。")
        turns = db.execute("""
            SELECT * FROM research_turns WHERE session_id = ? ORDER BY created_at ASC
        """, (subject_id,)).fetchall()
        if not turns:
            raise WikiTopicError("该研究会话尚未生成已复核结论，暂不能生成知识卡。")
        title = f"专题卡 · {sess['title']}"
        scope_label = sess["scope_label"]
        entries = []
        deliverable_sections = []
        for t in turns:
            dependencies["turn_ids"].append(t["turn_id"])
            t_keys = t.keys()
            pts_raw = json.loads(t["points_json"])
            ev_by_id = {}
            for pt in pts_raw:
                ev_item = {
                    "start_offset": pt["start_offset"],
                    "end_offset": pt["end_offset"],
                    "quote_hash": pt["quote_hash"],
                    "chapter": pt.get("chapter"),
                    "stance": "supports",
                    "quote": verify_quote(source, pt["start_offset"], pt["end_offset"], pt["quote_hash"]),
                }
                if pt.get("evidence_id"):
                    ev_by_id[pt["evidence_id"]] = ev_item
                entries.append({
                    "assertion_id": t["turn_id"],
                    "claim_type": pt.get("claim_type", "interpretation"),
                    "lifecycle": "active",
                    "verification": "supported",
                    "attribution": pt.get("attribution") or None,
                    "content": f"【{t['question']}】{pt['interpretation']}",
                    "evidence": [ev_item],
                })
            if "deliverable_json" in t_keys and t["deliverable_json"]:
                deliv = json.loads(t["deliverable_json"])
                for sec in (deliv.get("sections") or []):
                    heading = (sec.get("heading") or "").strip()
                    body = (sec.get("content") or "").strip()
                    if not body:
                        continue
                    sec_evs = [ev_by_id[eid] for eid in (sec.get("evidence_ids") or []) if eid in ev_by_id]
                    deliverable_sections.append({
                        "assertion_id": t["turn_id"],
                        "claim_type": "interpretation",
                        "lifecycle": "active",
                        "verification": "supported",
                        "attribution": None,
                        "content": f"【{heading or t['question']}】\n{body}",
                        "evidence": sec_evs,
                    })
        sections = [
            {
                "heading": "研究综述（衍生交付视图，非新原著来源）",
                "kind": "meta",
                "summary": turns[-1]["summary"],
                "aliases": [],
                "entries": [],
            },
        ]
        if deliverable_sections:
            sections.append({"heading": "深度文学分析小节", "kind": "interpretations", "entries": deliverable_sections})
        sections.append({"heading": "已复核的跨章证据观点", "kind": "facts", "entries": entries})

    prev_ver = db.execute("""
        SELECT COALESCE(MAX(version), 0) FROM wiki_card_snapshots
        WHERE document_id = ? AND card_kind = ? AND subject_id = ?
    """, (document_id, card_kind, subject_id)).fetchone()[0]
    next_ver = int(prev_ver) + 1
    card_id = uuid4().hex
    content = {
        "notice": "本卡片为可重建交付视图（INV-15），不作为新的原著事实来源；文学解读不自动回流为客观事实。",
        "sections": sections,
    }
    with db:
        db.execute("""
            INSERT INTO wiki_card_snapshots (
                card_id, document_id, snapshot_hash, card_kind, subject_id,
                version, title, scope_label, content_json, dependencies_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            card_id, document_id, source["text_hash"], card_kind, subject_id,
            next_ver, title, scope_label,
            json.dumps(content, ensure_ascii=False),
            json.dumps(dependencies, ensure_ascii=False),
            now,
        ))
    return get_wiki_card(db, document_id, card_id)


def compute_card_drift(db, source, row):
    reasons = []
    if row["snapshot_hash"] != source["text_hash"]:
        return "source_missing", ["原著快照哈希已变更"]
    deps = json.loads(row["dependencies_json"])
    if row["card_kind"] == "entity" and table_exists(db, "knowledge_entities"):
        ent = db.execute(
            "SELECT lifecycle FROM knowledge_entities WHERE entity_id = ?", (row["subject_id"],)
        ).fetchone()
        if ent is None:
            reasons.append("对应人物实体已不存在")
        elif ent["lifecycle"] != deps.get("entity_lifecycle"):
            reasons.append(f"人物身份已发生修订（当前状态：{ent['lifecycle']}）")
        # 检查是否新增了该实体的断言
        if table_exists(db, "knowledge_assertions"):
            live_ids = {
                r[0] for r in db.execute("""
                    SELECT assertion_id FROM knowledge_assertions
                    WHERE document_id = ? AND subject_kind = 'entity' AND subject_id = ?
                      AND verification <> 'rejected'
                """, (row["document_id"], row["subject_id"]))
            }
            tracked_ids = set(deps.get("assertions", {}).keys())
            if live_ids - tracked_ids:
                reasons.append("该人物新增了已验证断言，建议刷新知识卡")

    if deps.get("assertions") and table_exists(db, "knowledge_assertions"):
        for aid, prev in deps["assertions"].items():
            cur = db.execute(
                "SELECT revision, lifecycle, verification FROM knowledge_assertions WHERE assertion_id = ?",
                (aid,),
            ).fetchone()
            if cur is None:
                reasons.append("所依赖的知识断言已被移除")
                break
            if (cur["revision"] != prev["revision"]
                    or cur["lifecycle"] != prev["lifecycle"]
                    or cur["verification"] != prev["verification"]):
                reasons.append("所依赖的知识断言已修订或标为待复核/争议")
                break

    if row["card_kind"] == "session" and table_exists(db, "research_turns"):
        live_turns = [
            r[0] for r in db.execute(
                "SELECT turn_id FROM research_turns WHERE session_id = ? ORDER BY created_at ASC",
                (row["subject_id"],),
            )
        ]
        if live_turns != deps.get("turn_ids", []):
            reasons.append("关联研究会话已有新的问答轮次或变动")

    return ("needs_review" if reasons else "up_to_date"), reasons


def get_wiki_card(db, document_id, card_id):
    prepare_wiki_tables(db)
    source = load_source(db, document_id)
    row = db.execute(
        "SELECT * FROM wiki_card_snapshots WHERE document_id = ? AND card_id = ?",
        (document_id, card_id),
    ).fetchone()
    if row is None:
        raise WikiTopicError("找不到对应的 Wiki 知识卡。")
    drift_status, drift_reasons = compute_card_drift(db, source, row)
    content = json.loads(row["content_json"])
    # 每次读取时重新核对原文坐标（INV-02）。
    for sec in content.get("sections", []):
        for entry in sec.get("entries", []):
            for lk in entry.get("evidence", []):
                lk["quote"] = verify_quote(source, lk["start_offset"], lk["end_offset"], lk["quote_hash"])
    versions = [
        {"card_id": r["card_id"], "version": r["version"], "created_at": r["created_at"]}
        for r in db.execute("""
            SELECT card_id, version, created_at FROM wiki_card_snapshots
            WHERE document_id = ? AND card_kind = ? AND subject_id = ?
            ORDER BY version DESC
        """, (document_id, row["card_kind"], row["subject_id"]))
    ]
    return {
        "card_id": row["card_id"],
        "document_id": row["document_id"],
        "snapshot_hash": row["snapshot_hash"],
        "card_kind": row["card_kind"],
        "subject_id": row["subject_id"],
        "version": row["version"],
        "title": row["title"],
        "scope_label": row["scope_label"],
        "content": content,
        "drift_status": drift_status,
        "drift_reasons": drift_reasons,
        "versions": versions,
        "created_at": row["created_at"],
    }


def list_wiki_cards(db, document_id):
    prepare_wiki_tables(db)
    source = load_source(db, document_id)
    rows = db.execute("""
        SELECT w.* FROM wiki_card_snapshots w
        INNER JOIN (
            SELECT card_kind, subject_id, MAX(version) AS max_ver
            FROM wiki_card_snapshots WHERE document_id = ?
            GROUP BY card_kind, subject_id
        ) latest
        ON w.card_kind = latest.card_kind AND w.subject_id = latest.subject_id AND w.version = latest.max_ver
        WHERE w.document_id = ?
        ORDER BY w.created_at DESC
    """, (document_id, document_id)).fetchall()
    result = []
    for row in rows:
        drift_status, drift_reasons = compute_card_drift(db, source, row)
        result.append({
            "card_id": row["card_id"],
            "card_kind": row["card_kind"],
            "subject_id": row["subject_id"],
            "version": row["version"],
            "title": row["title"],
            "scope_label": row["scope_label"],
            "drift_status": drift_status,
            "drift_reasons": drift_reasons,
            "created_at": row["created_at"],
        })
    return result


def render_wiki_card_markdown(db, document_id, card_id):
    card = get_wiki_card(db, document_id, card_id)
    source = load_source(db, document_id)
    lines = [
        f"# {markdown_text(card['title'])}（v{card['version']}）", "",
        f"- 作品 · {markdown_text(source['title'])}",
        f"- 原文快照 ID · {markdown_text(document_id)}",
        f"- 原文快照 SHA-256 · {markdown_text(card['snapshot_hash'])}",
        f"- 覆盖范围 · {markdown_text(card['scope_label'])}",
        f"- 更新状态 · {'依据已修订，建议刷新' if card['drift_status'] == 'needs_review' else '与当前依据一致'}",
        f"- 生成时间（UTC） · {card['created_at']}",
        "", f"> {markdown_text(card['content'].get('notice', ''))}",
    ]
    for sec in card["content"].get("sections", []):
        lines.extend(["", f"## {markdown_text(sec['heading'])}"])
        if sec.get("summary"):
            lines.extend(["", markdown_text(sec["summary"])])
        if sec.get("aliases"):
            lines.extend(["", f"- 相关称呼/参与者 · {'、'.join(markdown_text(a) for a in sec['aliases'])}"])
        for entry in sec.get("entries", []):
            label = CLAIM_LABELS.get(entry.get("claim_type", ""), "断言")
            lines.extend(["", f"- **[{label}]** {markdown_text(entry['content'])}"])
            for lk in entry.get("evidence", []):
                if lk.get("quote"):
                    lines.extend(["", *markdown_quote(lk["quote"])])
                else:
                    lines.append(f"  - 原文引文不可用 [{lk['start_offset']}, {lk['end_offset']})")
    return "\n".join(lines) + "\n"


# ---------- Tagged Personal Research Topics (FR-08 P1a / FR-14 P1a) ----------

def _clean_tags(tags):
    cleaned = []
    seen = set()
    for tag in (tags or []):
        t = str(tag).strip()[:24]
        if t and t not in seen:
            seen.add(t)
            cleaned.append(t)
        if len(cleaned) >= 10:
            break
    return cleaned


def create_topic(db, document_id, title, tags=None, thesis_note=""):
    prepare_wiki_tables(db)
    source = load_source(db, document_id)
    clean_title = (title or "").strip()[:80]
    if not clean_title:
        raise WikiTopicError("请输入研究专题标题。")
    clean_tags = _clean_tags(tags)
    clean_note = (thesis_note or "").strip()[:4000]
    topic_id = uuid4().hex
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    with db:
        db.execute("""
            INSERT INTO research_topics (
                topic_id, document_id, snapshot_hash, title, tags_json, thesis_note, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (topic_id, document_id, source["text_hash"], clean_title, json.dumps(clean_tags, ensure_ascii=False), clean_note, now, now))
    return get_topic(db, document_id, topic_id)


def update_topic(db, document_id, topic_id, title=None, tags=None, thesis_note=None):
    prepare_wiki_tables(db)
    cur = db.execute(
        "SELECT * FROM research_topics WHERE document_id = ? AND topic_id = ?", (document_id, topic_id)
    ).fetchone()
    if cur is None:
        raise WikiTopicError("找不到对应的研究专题。")
    next_title = cur["title"] if title is None else ((title or "").strip()[:80] or cur["title"])
    next_tags = json.loads(cur["tags_json"]) if tags is None else _clean_tags(tags)
    next_note = cur["thesis_note"] if thesis_note is None else (thesis_note or "").strip()[:4000]
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    with db:
        db.execute("""
            UPDATE research_topics SET title = ?, tags_json = ?, thesis_note = ?, updated_at = ?
            WHERE document_id = ? AND topic_id = ?
        """, (next_title, json.dumps(next_tags, ensure_ascii=False), next_note, now, document_id, topic_id))
    return get_topic(db, document_id, topic_id)


def delete_topic(db, document_id, topic_id):
    prepare_wiki_tables(db)
    with db:
        res = db.execute("DELETE FROM research_topics WHERE document_id = ? AND topic_id = ?", (document_id, topic_id))
        if not res.rowcount:
            raise WikiTopicError("找不到对应的研究专题。")
    return {"deleted": True}


def add_topic_item(db, document_id, topic_id, item_kind, ref_id, personal_note=""):
    prepare_wiki_tables(db)
    if item_kind not in VALID_TOPIC_ITEM_KINDS:
        raise WikiTopicError("不支持的专题关联条目类型。")
    topic = db.execute(
        "SELECT 1 FROM research_topics WHERE document_id = ? AND topic_id = ?", (document_id, topic_id)
    ).fetchone()
    if topic is None:
        raise WikiTopicError("找不到对应的研究专题。")
    clean_ref = (ref_id or "").strip()[:120]
    clean_note = (personal_note or "").strip()[:2000]
    if item_kind == "note" and not clean_note:
        raise WikiTopicError("请填写个人专题观点或札记内容。")
    if item_kind != "note" and not clean_ref:
        raise WikiTopicError("请选择要关联的研究条目。")
    item_id = uuid4().hex
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    with db:
        db.execute("""
            INSERT INTO research_topic_items (item_id, topic_id, document_id, item_kind, ref_id, personal_note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (item_id, topic_id, document_id, item_kind, clean_ref or item_id, clean_note, now))
        db.execute("UPDATE research_topics SET updated_at = ? WHERE topic_id = ?", (now, topic_id))
    return get_topic(db, document_id, topic_id)


def remove_topic_item(db, document_id, topic_id, item_id):
    prepare_wiki_tables(db)
    with db:
        db.execute(
            "DELETE FROM research_topic_items WHERE document_id = ? AND topic_id = ? AND item_id = ?",
            (document_id, topic_id, item_id),
        )
    return get_topic(db, document_id, topic_id)


def _hydrate_topic_item(db, source, row):
    kind = row["item_kind"]
    ref_id = row["ref_id"]
    ref_title = None
    ref_status = "available"
    revision_hint = None

    if kind == "wiki_card":
        card = db.execute(
            "SELECT * FROM wiki_card_snapshots WHERE document_id = ? AND card_id = ?",
            (row["document_id"], ref_id),
        ).fetchone()
        if card:
            ref_title = f"{card['title']}（v{card['version']}）"
            drift, reasons = compute_card_drift(db, source, card)
            if drift == "needs_review":
                revision_hint = reasons[0] if reasons else "知识卡依据已修订"
        else:
            ref_status = "missing"
    elif kind == "session" and table_exists(db, "research_sessions"):
        sess = db.execute(
            "SELECT title FROM research_sessions WHERE document_id = ? AND session_id = ?",
            (row["document_id"], ref_id),
        ).fetchone()
        if sess:
            ref_title = f"研究会话 · {sess['title']}"
        else:
            ref_status = "missing"
    elif kind == "study" and table_exists(db, "saved_passage_studies"):
        st = db.execute(
            "SELECT question FROM saved_passage_studies WHERE document_id = ? AND study_id = ?",
            (row["document_id"], ref_id),
        ).fetchone()
        if st:
            ref_title = f"收藏解读 · {st['question']}"
            if table_exists(db, "passage_study_rechecks"):
                rechecks = db.execute(
                    "SELECT COUNT(*) FROM passage_study_rechecks WHERE original_study_id = ?", (ref_id,)
                ).fetchone()[0]
                if rechecks:
                    revision_hint = f"该收藏已有 {rechecks} 个重新核查版本"
        else:
            ref_status = "missing"
    else:
        ref_title = "个人专题札记"

    return {
        "item_id": row["item_id"],
        "item_kind": kind,
        "ref_id": ref_id,
        "ref_title": ref_title or "关联条目暂不可用",
        "ref_status": ref_status,
        "revision_hint": revision_hint,
        "personal_note": row["personal_note"],
        "created_at": row["created_at"],
    }


def list_topics(db, document_id, tag_filter=None):
    prepare_wiki_tables(db)
    rows = db.execute("""
        SELECT t.*, (SELECT COUNT(*) FROM research_topic_items i WHERE i.topic_id = t.topic_id) AS item_count
        FROM research_topics t WHERE t.document_id = ? ORDER BY t.updated_at DESC
    """, (document_id,)).fetchall()
    result = []
    for row in rows:
        tags = json.loads(row["tags_json"])
        if tag_filter and tag_filter not in tags:
            continue
        result.append({
            "topic_id": row["topic_id"],
            "document_id": row["document_id"],
            "title": row["title"],
            "tags": tags,
            "thesis_note": row["thesis_note"],
            "item_count": row["item_count"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        })
    return result


def get_topic(db, document_id, topic_id):
    prepare_wiki_tables(db)
    source = load_source(db, document_id)
    row = db.execute(
        "SELECT * FROM research_topics WHERE document_id = ? AND topic_id = ?", (document_id, topic_id)
    ).fetchone()
    if row is None:
        raise WikiTopicError("找不到对应的研究专题。")
    items = [
        _hydrate_topic_item(db, source, item)
        for item in db.execute(
            "SELECT * FROM research_topic_items WHERE topic_id = ? ORDER BY created_at ASC", (topic_id,)
        )
    ]
    return {
        "topic_id": row["topic_id"],
        "document_id": row["document_id"],
        "snapshot_hash": row["snapshot_hash"],
        "title": row["title"],
        "tags": json.loads(row["tags_json"]),
        "thesis_note": row["thesis_note"],
        "items": items,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def render_topic_markdown(db, document_id, topic_id):
    topic = get_topic(db, document_id, topic_id)
    source = load_source(db, document_id)
    lines = [
        f"# Subtext 研究专题 · {markdown_text(topic['title'])}", "",
        f"- 作品 · {markdown_text(source['title'])}",
        f"- 原文快照 ID · {markdown_text(document_id)}",
        f"- 原文快照 SHA-256 · {markdown_text(topic['snapshot_hash'])}",
        f"- 专题标签 · {'、'.join(markdown_text(t) for t in topic['tags']) or '未分类'}",
        f"- 更新时间（UTC） · {topic['updated_at']}",
        "", "## 个人专题论述（个人研究资产，独立于正式知识）", "",
        markdown_text(topic["thesis_note"]) or "暂无总论。",
        "", "## 关联研究材料与札记",
    ]
    if not topic["items"]:
        lines.extend(["", "暂无关联条目。"])
    for idx, item in enumerate(topic["items"], start=1):
        lines.extend(["", f"### {idx}. {markdown_text(item['ref_title'])}"])
        if item.get("revision_hint"):
            lines.append(f"- 修订提示 · {markdown_text(item['revision_hint'])}")
        if item.get("personal_note"):
            lines.extend(["", markdown_text(item["personal_note"])])
    return "\n".join(lines) + "\n"


class _WikiCompileModel(StructuredModel):
    """专用于后台 LLM-Wiki 骨架预编译的受控无工具模型调用器（复用用户已配置引擎）。"""

    def __init__(self, routed):
        super().__init__(
            routed,
            timeout=200,
            max_response=50_000,
            reuse_session=False,
            priority="low",
            temp_prefix="subtext-wiki-compile-",
            scope_error_label="研究",
            incomplete_error="引擎未能返回有效的 Wiki 编译结构。",
            compat_missing_error="请先在「AI 引擎」完成 OpenAI 兼容服务端点与模型配置。",
        )


def _wiki_compile_preview(db, document_id, chapter_indices, focus_aspect):
    source = db.execute("SELECT text_hash,char_count FROM source_documents WHERE document_id=?", (document_id,)).fetchone()
    if source is None:
        raise WikiTopicError("找不到 Wiki 预编译对应的作品快照。")
    sub_routed = resolve_task_profile(db, "subagent")
    routed = sub_routed if sub_routed.get("routed") else resolve_task_profile(db, "extraction")
    if chapter_indices is None:  # 自动选章仅用于未显式指定范围的请求。
        prepare_llm_wiki_tables(db)  # 首次预编译时也能查询覆盖状态。
        count = _lw_chapter_count(db, document_id, source["char_count"])  # 与执行使用同一章节口径。
        prior = _lw_chapter_digests(db, document_id, source["text_hash"])  # 仅查看当前原文快照已有的章回骨架。
        chapter_indices = _lw_default_chapter_indices(count, prior, focus_aspect)  # 将本批范围绑定到预览。
    fields = {
        "document_id": document_id, "snapshot_hash": source["text_hash"],
        "chapter_indices": chapter_indices, "focus_aspect": focus_aspect,
        "provider": routed.get("provider"), "model": routed.get("model"),
        "effort": routed.get("effort"), "endpoint": routed.get("compat_base_url"),
    }
    digest = hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return {**fields, "preview_id": digest, "engine_error": task_model_error(routed) if chapter_indices else None}, routed  # 无待编章节不依赖模型。


async def _cancellable_compile_llm_wiki(db_path, document_id, chapter_indices, focus_aspect, report_progress,
                                        preview_id=None):
    with closing(sqlite3.connect(db_path, timeout=30)) as db:
        db.row_factory = sqlite3.Row
        preview, routed = _wiki_compile_preview(db, document_id, chapter_indices, focus_aspect)
        if preview["preview_id"] != preview_id:
            raise WikiTopicError("Wiki 预编译范围或模型配置已变化，请重新确认。")
        if not preview["chapter_indices"]:  # 全部覆盖时直接返回，避免不必要的模型调用。
            return {"ok": True, "document_id": document_id, "compiled_chapters": 0, "updated_pages": []}  # 保留与正常批次一致的结果结构。
        if preview["engine_error"]:
            raise EngineError(preview["engine_error"])
    token = CancelToken.install(asyncio.get_running_loop())

    raw_model = _WikiCompileModel(routed)
    metered = MeteredModel(raw_model, db_path, "llm_wiki_compile", document_id)

    async def _run():
        with closing(sqlite3.connect(db_path, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            current = db.execute(
                "SELECT text_hash FROM source_documents WHERE document_id = ?", (document_id,),
            ).fetchone()
            if current is None or current["text_hash"] != preview["snapshot_hash"]:
                raise WikiTopicError("Wiki 预编译原文快照已变化，请重新确认。")
            return await compile_llm_wiki_chapters(
                db, document_id, preview["chapter_indices"], metered,  # 执行本次预览锁定的章回。
                focus_aspect=focus_aspect, report_progress=report_progress,
            )

    try:
        return await run_cancellable(_run(), token)
    except asyncio.CancelledError as error:
        raise EngineError("LLM-Wiki 预编译任务已取消（已编译的章节已保留）。") from error


def wiki_topics_main():
    try:
        raw_line = read_agent_request()
        request = json.loads(raw_line)
        command = request["command"]
        db_path = Path(sys.argv[1])
        if command == "compile_llm_wiki":
            if compile_llm_wiki_chapters is None or resolve_task_profile is None:
                raise WikiTopicError("当前环境未启用 LLM-Wiki 预编译模块。")
            if request.get("authorized") is not True:
                raise WikiTopicError("请先确认授权后台预编译本书 LLM-Wiki 骨架。")

            def report_progress(prog):
                ctl.emit("progress", phase=prog.get("phase"), done=prog.get("completed"), total=prog.get("total"))
                if request.get("stream_progress") is True:
                    print(json.dumps({"progress": prog}, ensure_ascii=True), flush=True)

            data = asyncio.run(_cancellable_compile_llm_wiki(
                db_path,
                request["document_id"],
                request.get("chapter_indices"),
                request.get("focus_aspect", "auto"),
                report_progress,
                request.get("preview_id"),
            ))
            if not data.get("ok"):
                raise WikiTopicError(data.get("error") or "Wiki 预编译未完成。")
            with closing(sqlite3.connect(db_path, timeout=30)) as db:
                db.row_factory = sqlite3.Row
                idx = get_llm_wiki_index(db, request["document_id"])
            print(json.dumps({"status": "success", "data": {**data, "index": idx}}, ensure_ascii=True))
            return

        with closing(sqlite3.connect(db_path, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            prepare_wiki_tables(db)
            if command == "preview_llm_wiki_compile":
                data, _ = _wiki_compile_preview(db, request["document_id"], request.get("chapter_indices"),
                                                  request.get("focus_aspect") or "auto")
            elif command == "generate_card":
                data = generate_wiki_card(db, request["document_id"], request["card_kind"], request["subject_id"])
            elif command == "list_cards":
                data = list_wiki_cards(db, request["document_id"])
            elif command == "get_card":
                data = get_wiki_card(db, request["document_id"], request["card_id"])
            elif command == "export_card":
                md = render_wiki_card_markdown(db, request["document_id"], request["card_id"])
                data = write_markdown(Path(request["path"]), md)
            elif command == "get_llm_wiki_index":
                if get_llm_wiki_index is None:
                    raise WikiTopicError("LLM-Wiki 模块暂不可用。")
                data = get_llm_wiki_index(db, request["document_id"])
                if data is None:
                    raise WikiTopicError("找不到对应的作品快照。")
            elif command == "get_llm_wiki_page":
                if read_llm_wiki_page is None:
                    raise WikiTopicError("LLM-Wiki 模块暂不可用。")
                data = read_llm_wiki_page(db, request["document_id"], request["slug"])
                if data is None:
                    raise WikiTopicError("找不到对应的 LLM-Wiki 词条页面。")
            elif command == "search_llm_wiki":
                if search_llm_wiki is None:
                    raise WikiTopicError("LLM-Wiki 模块暂不可用。")
                data = search_llm_wiki(
                    db, request["document_id"], request.get("query", ""),
                    page_types=request.get("page_types"),
                    top_k=request.get("top_k", 12),
                )
            elif command == "export_llm_wiki_notebook":
                if render_llm_wiki_notebook_markdown is None:
                    raise WikiTopicError("LLM-Wiki 模块暂不可用。")
                md = render_llm_wiki_notebook_markdown(db, request["document_id"])
                if md is None:
                    raise WikiTopicError("找不到对应的作品快照。")
                data = write_markdown(Path(request["path"]), md)
            elif command == "list_topics":
                data = list_topics(db, request["document_id"], request.get("tag"))
            elif command == "create_topic":
                data = create_topic(
                    db, request["document_id"], request["title"],
                    request.get("tags"), request.get("thesis_note", ""),
                )
            elif command == "get_topic":
                data = get_topic(db, request["document_id"], request["topic_id"])
            elif command == "update_topic":
                data = update_topic(
                    db, request["document_id"], request["topic_id"],
                    title=request.get("title"), tags=request.get("tags"), thesis_note=request.get("thesis_note"),
                )
            elif command == "delete_topic":
                data = delete_topic(db, request["document_id"], request["topic_id"])
            elif command == "add_topic_item":
                data = add_topic_item(
                    db, request["document_id"], request["topic_id"],
                    request["item_kind"], request.get("ref_id", ""), request.get("personal_note", ""),
                )
            elif command == "remove_topic_item":
                data = remove_topic_item(db, request["document_id"], request["topic_id"], request["item_id"])
            elif command == "export_topic":
                md = render_topic_markdown(db, request["document_id"], request["topic_id"])
                data = write_markdown(Path(request["path"]), md)
            else:
                raise WikiTopicError("不支持的知识卡或专题操作。")
        reply = {"status": "success", "data": data}
    except (WikiTopicError, EngineError, MarkdownExportError) as error:
        reply = {"status": "failure", "error": str(error)}
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
        reply = {"status": "failure", "error": f"无法读写本地知识卡或研究专题（{type(error).__name__}），请重试。"}
    except Exception as error:
        reply = {"status": "failure", "error": f"知识卡引擎内部异常（{type(error).__name__}），请重试。"}
    print(json.dumps(reply, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    wiki_topics_main()
