"""用户主动收藏的片段解读，与正式知识存储独立。"""

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

if "MarkdownExportError" not in globals():
    from markdown_export import MarkdownExportError, chapter_title_at, markdown_quote, markdown_text, write_markdown

FEEDBACK_CATEGORIES = {
    "uncertain": "存疑", "attribution": "归属错误", "support": "证据不足",
    "location": "引文定位错误", "other": "其他错误",
}
EVIDENCE_CONTEXT = 72


class StudyError(Exception):
    """可直接展示的收藏操作错误。"""


def open_studies(db):
    db.row_factory = sqlite3.Row
    db.execute("""
        CREATE TABLE IF NOT EXISTS saved_passage_studies (
            study_id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL,
            snapshot_hash TEXT NOT NULL,
            question TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT,
            effort TEXT,
            start_offset INTEGER NOT NULL,
            end_offset INTEGER NOT NULL,
            scope_hash TEXT NOT NULL,
            prompt_version TEXT NOT NULL,
            verified_at TEXT NOT NULL,
            saved_at TEXT NOT NULL,
            omitted INTEGER NOT NULL,
            points TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS saved_passages_by_document
        ON saved_passage_studies (document_id, saved_at DESC, study_id)
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS removed_passage_studies (
            study_id TEXT PRIMARY KEY,
            removed_at TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS passage_point_feedback (
            study_id TEXT NOT NULL REFERENCES saved_passage_studies(study_id),
            point_index INTEGER NOT NULL CHECK (point_index >= 0),
            category TEXT NOT NULL,
            note TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (study_id, point_index)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS passage_study_rechecks (
            study_id TEXT PRIMARY KEY REFERENCES saved_passage_studies(study_id),
            original_study_id TEXT NOT NULL REFERENCES saved_passage_studies(study_id),
            CHECK (study_id <> original_study_id)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS passage_rechecks_by_original ON passage_study_rechecks (original_study_id)
    """)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def source_scope(db, study):
    start, end = study["start_offset"], study["end_offset"]
    if type(start) is not int or type(end) is not int or start < 0 or not 1 <= end - start <= 700:
        return None
    row = db.execute("""
        SELECT substr(normalized_text, ?, ?) FROM source_documents
        WHERE document_id = ? AND text_hash = ? AND char_count >= ?
    """, (start + 1, end - start, study["document_id"], study["snapshot_hash"], end)).fetchone()
    if row is not None and len(row[0]) == end - start and digest(row[0]) == study["scope_hash"]:
        return row[0]
    return None


def read_quote(point, start, scope):
    if scope is None:
        return None
    left, right = point["start_offset"] - start, point["end_offset"] - start
    if 0 <= left < right <= len(scope):
        quote = scope[left:right]
        if digest(quote) == point["quote_hash"]:
            return quote
    return None


def save_study(db, result):
    points = result["points"]
    original_id = result.get("recheck_study_id")
    if not isinstance(points, list) or len(points) > 3 or (not points and original_id is None):
        raise StudyError("只有包含通过复核观点的解读可以收藏。")
    open_studies(db)
    # 对照当前不可变正文后保存。重复提交只返回已有收藏。
    with db:
        db.execute("BEGIN IMMEDIATE")
        if original_id is not None:
            if not isinstance(original_id, str) or original_id == result["study_id"]:
                raise StudyError("无法识别重新核查对应的原收藏。")
            original = db.execute("""
                SELECT snapshot_hash, start_offset, end_offset, scope_hash, question
                FROM saved_passage_studies WHERE document_id = ? AND study_id = ?
            """, (result["document_id"], original_id)).fetchone()
            if original is None or any(original[key] != result[key] for key in original.keys()):
                raise StudyError("重新核查与原收藏的范围或问题不一致，无法保存。")
        scope = source_scope(db, result)
        if scope is None:
            raise StudyError("原文快照已不可用，无法收藏此次解读。")
        anchors = []
        for point in points:
            quote = read_quote(point, result["start_offset"], scope)
            if quote is None or quote != point["quote"]:
                raise StudyError("引文与原文快照不一致，无法收藏此次解读。")
            anchors.append({
                key: point[key] for key in ("interpretation", "start_offset", "end_offset", "quote_hash")
            })
        inserted = db.execute("""
            INSERT INTO saved_passage_studies
                (study_id, document_id, snapshot_hash, question, provider, model, effort,
                 start_offset, end_offset, scope_hash, prompt_version, verified_at, saved_at, omitted, points)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (study_id) DO NOTHING
        """, (
            result["study_id"], result["document_id"], result["snapshot_hash"], result["question"],
            result["provider"], result["model"], result["effort"],
            result["start_offset"], result["end_offset"], result["scope_hash"],
            result["prompt_version"], result["verified_at"],
            datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            result["omitted"], json.dumps(anchors, ensure_ascii=False),
        ))
        if inserted.rowcount and original_id is not None:
            db.execute("""
                INSERT INTO passage_study_rechecks (study_id, original_study_id) VALUES (?, ?)
            """, (result["study_id"], original_id))
        row = db.execute("""
            SELECT s.study_id, s.saved_at, v.original_study_id
            FROM saved_passage_studies AS s LEFT JOIN passage_study_rechecks AS v USING (study_id)
            WHERE s.study_id = ? AND s.document_id = ? AND s.snapshot_hash = ?
        """, (result["study_id"], result["document_id"], result["snapshot_hash"])).fetchone()
        if row is None or row["original_study_id"] != original_id:
            raise StudyError("收藏标识已关联另一份原文快照。")
        return {"study_id": row["study_id"], "saved_at": row["saved_at"]}


def list_studies(db, document_id, removed=False):
    if type(removed) is not bool:
        raise StudyError("无法识别收藏筛选条件。")
    open_studies(db)
    rows = db.execute("""
        SELECT s.study_id, s.question, s.provider, s.saved_at, r.removed_at, v.original_study_id AS recheck_of
        FROM saved_passage_studies AS s
        LEFT JOIN removed_passage_studies AS r USING (study_id)
        LEFT JOIN passage_study_rechecks AS v USING (study_id)
        WHERE s.document_id = ? AND (r.removed_at IS NOT NULL) = ?
        ORDER BY COALESCE(r.removed_at, s.saved_at) DESC, s.study_id
    """, (document_id, removed))
    return [dict(row) for row in rows]


def load_study(db, document_id, study_id):
    open_studies(db)
    row = db.execute("""
        SELECT s.*, r.removed_at, v.original_study_id AS recheck_of FROM saved_passage_studies AS s
        LEFT JOIN removed_passage_studies AS r USING (study_id)
        LEFT JOIN passage_study_rechecks AS v USING (study_id)
        WHERE s.study_id = ? AND s.document_id = ?
    """, (study_id, document_id)).fetchone()
    if row is None:
        raise StudyError("找不到这份收藏。")
    return dict(row)


def get_study(db, document_id, study_id):
    result = load_study(db, document_id, study_id)
    scope = source_scope(db, result)
    points = json.loads(result.pop("points"))
    result["points"] = [
        {**point, "quote": read_quote(point, result["start_offset"], scope)} for point in points
    ]
    result["rechecks"] = [dict(row) for row in db.execute("""
        SELECT s.study_id, s.saved_at, r.removed_at
        FROM passage_study_rechecks AS v
        JOIN saved_passage_studies AS s USING (study_id)
        LEFT JOIN removed_passage_studies AS r USING (study_id)
        WHERE v.original_study_id = ? AND s.document_id = ?
        ORDER BY s.saved_at DESC, s.study_id
    """, (study_id, document_id))]
    return result


def stored_point(study, point_index):
    points = json.loads(study["points"])
    if type(point_index) is not int or not 0 <= point_index < len(points):
        raise StudyError("找不到这条收藏观点。")
    return points[point_index]


def load_point_feedback(db, study_id, point_index):
    row = db.execute("""
        SELECT category, note, updated_at FROM passage_point_feedback
        WHERE study_id = ? AND point_index = ?
    """, (study_id, point_index)).fetchone()
    return dict(row) if row else None


def get_evidence(db, document_id, study_id, point_index):
    study = load_study(db, document_id, study_id)
    point = stored_point(study, point_index)
    scope = source_scope(db, study)
    quote = read_quote(point, study["start_offset"], scope)
    source = db.execute("""
        SELECT filename FROM source_documents WHERE document_id = ? AND text_hash = ?
    """, (document_id, study["snapshot_hash"])).fetchone()
    before, after, chapter = "", "", None
    if quote is not None:
        left = point["start_offset"] - study["start_offset"]
        right = point["end_offset"] - study["start_offset"]
        before, after = scope[max(0, left - EVIDENCE_CONTEXT):left], scope[right:right + EVIDENCE_CONTEXT]
        chapter = chapter_title_at(db, document_id, point["start_offset"])
    return {
        "document_id": document_id,
        "filename": source["filename"] if source is not None else None,
        "chapter": chapter,
        "point": {**point, "quote": quote},
        "before": before,
        "after": after,
        "feedback": load_point_feedback(db, study_id, point_index),
    }


def validate_feedback_note(note):
    if not isinstance(note, str) or len(note) > 1000 or "\0" in note:
        raise StudyError("反馈说明最多可填写 1000 个字符。")
    return note.strip()


def save_point_feedback(db, document_id, study_id, point_index, category, note):
    if not isinstance(category, str) or category not in FEEDBACK_CATEGORIES:
        raise StudyError("请选择有效的反馈类别。")
    note = validate_feedback_note(note)
    stored_point(load_study(db, document_id, study_id), point_index)
    with db:
        db.execute("""
            INSERT INTO passage_point_feedback (study_id, point_index, category, note, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (study_id, point_index) DO UPDATE SET
                category = excluded.category, note = excluded.note,
                updated_at = CASE WHEN passage_point_feedback.category = excluded.category
                    AND passage_point_feedback.note = excluded.note
                    THEN passage_point_feedback.updated_at ELSE excluded.updated_at END
        """, (study_id, point_index, category, note, datetime.now(timezone.utc).isoformat()))
        return load_point_feedback(db, study_id, point_index)


def preview_feedback_export(db, document_id, study_id, point_index, note=None):
    study = load_study(db, document_id, study_id)
    point = stored_point(study, point_index)
    feedback = load_point_feedback(db, study_id, point_index)
    if feedback is None:
        raise StudyError("请先保存这条观点的本地反馈。")
    category = FEEDBACK_CATEGORIES.get(feedback["category"])
    if category is None:
        raise StudyError("反馈类别无效，请编辑反馈后重试。")

    snapshot_hash, quote_hash = study["snapshot_hash"], point["quote_hash"]
    # 导出只读取保存的锚点，校验所有标识后再组装允许导出的字段。
    for identifier, length in ((document_id, 32), (study_id, 32), (snapshot_hash, 64), (quote_hash, 64)):
        if (not isinstance(identifier, str) or len(identifier) != length
                or any(character not in "0123456789abcdefABCDEF" for character in identifier)):
            raise StudyError("原文锚点已损坏，无法导出反馈。")
    start, end = point["start_offset"], point["end_offset"]
    if type(start) is not int or type(end) is not int or not 0 <= study["start_offset"] <= start < end <= study["end_offset"]:
        raise StudyError("原文锚点已损坏，无法导出反馈。")

    lines = [
        "# Subtext 本地反馈", "",
        f"- 收藏 ID · {study_id}",
        f"- 观点序号 · {point_index + 1}",
        f"- 原文快照 ID · {document_id}",
        f"- 原文快照 SHA-256 · {snapshot_hash}",
        f"- 原文范围 · [{start}, {end})（Unicode 码点）",
        f"- 引文 SHA-256 · {quote_hash}",
        f"- 反馈类别 · {category}",
    ]
    if note is not None:
        text = validate_feedback_note(note)
        if text:
            lines.extend(["", "## 说明", "", markdown_text(text)])
    markdown = "\n".join(lines) + "\n"
    return {"markdown": markdown, "preview_id": digest(markdown)}


def set_removed(db, document_id, study_id, removed):
    if type(removed) is not bool:
        raise StudyError("无法识别收藏操作。")
    open_studies(db)
    with db:
        db.execute("BEGIN IMMEDIATE")
        exists = db.execute("""
            SELECT 1 FROM saved_passage_studies WHERE study_id = ? AND document_id = ?
        """, (study_id, document_id)).fetchone()
        if exists is None:
            raise StudyError("找不到这份收藏。")
        if not removed:
            db.execute("DELETE FROM removed_passage_studies WHERE study_id = ?", (study_id,))
            return {"removed_at": None}
        db.execute("""
            INSERT INTO removed_passage_studies (study_id, removed_at) VALUES (?, ?)
            ON CONFLICT (study_id) DO NOTHING
        """, (study_id, datetime.now(timezone.utc).isoformat(timespec="milliseconds")))
        row = db.execute("SELECT removed_at FROM removed_passage_studies WHERE study_id = ?",
                         (study_id,)).fetchone()
        return dict(row)


def render_markdown(db, document_id, study_id):
    study = get_study(db, document_id, study_id)
    source = db.execute("""
        SELECT title, filename FROM source_documents WHERE document_id = ? AND text_hash = ?
    """, (document_id, study["snapshot_hash"])).fetchone()
    engine = "Codex" if study["provider"] == "codex" else "WorkBuddy"
    model = markdown_text(study["model"] or "引擎默认模型")
    lines = ["# Subtext 片段解读", ""]
    if source is not None:
        lines.extend([
            f"- 作品 · {markdown_text(' '.join(source['title'].splitlines()))}",
            f"- 本地版本文件 · {markdown_text(' '.join(source['filename'].splitlines()))}",
        ])
    lines.extend([
        f"- 原文快照 ID · {markdown_text(document_id)}",
        f"- 原文快照 SHA-256 · {markdown_text(study['snapshot_hash'])}",
        f"- 研究范围 · [{study['start_offset']}, {study['end_offset']})（Unicode 码点）",
        f"- 引擎 · {engine} / {model}",
    ])
    if study["effort"]:
        lines.append(f"- 推理强度 · {markdown_text(study['effort'])}")
    if study["recheck_of"]:
        lines.append(f"- 原收藏 ID · {markdown_text(study['recheck_of'])}")
    lines.extend([
        f"- 收藏时间（UTC） · {study['saved_at']}",
        "", "## 原问题", "", markdown_text(study["question"]),
        "", "## 已复核的 AI 解读",
    ])
    if not study["points"]:
        lines.extend(["", "本次核查暂未找到有充分原文支持的观点。"])
    for index, point in enumerate(study["points"], start=1):
        start, end = point["start_offset"], point["end_offset"]
        lines.extend(["", f"### 观点 {index}", "", markdown_text(point["interpretation"]), ""])
        if point["quote"] is None:
            lines.append(f"- 原文引文不可用 · 原坐标 [{start}, {end})")
            continue
        chapter = chapter_title_at(db, document_id, start)
        if chapter:
            lines.append(f"- 引文前最近目录项 · {markdown_text(chapter)}")
        lines.extend([f"- 原文引文 · [{start}, {end})", ""])
        lines.extend(markdown_quote(point["quote"]))
    if study["omitted"]:
        lines.extend(["", "部分候选观点未通过引文定位或证据支持复核。"])
    return "\n".join(lines) + "\n"


def main():
    try:
        request = json.load(sys.stdin)
        with closing(sqlite3.connect(Path(sys.argv[1]), timeout=30)) as db:
            db.execute("PRAGMA foreign_keys = ON")
            command = request["command"]
            if command == "save":
                result = save_study(db, request["result"])
            elif command == "list":
                result = list_studies(db, request["document_id"], request.get("removed", False))
            elif command == "get":
                result = get_study(db, request["document_id"], request["study_id"])
            elif command == "get_evidence":
                result = get_evidence(db, request["document_id"], request["study_id"], request["point_index"])
            elif command == "save_feedback":
                result = save_point_feedback(
                    db, request["document_id"], request["study_id"], request["point_index"],
                    request["category"], request["note"],
                )
            elif command in ("preview_feedback_export", "export_feedback"):
                preview = preview_feedback_export(
                    db, request["document_id"], request["study_id"], request["point_index"], request.get("note"),
                )
                if command == "preview_feedback_export":
                    result = preview
                else:
                    if request.get("preview_id") != preview["preview_id"]:
                        raise StudyError("反馈内容已变化，请重新预览后再导出。")
                    result = write_markdown(Path(request["path"]), preview["markdown"])
            elif command == "set_removed":
                result = set_removed(db, request["document_id"], request["study_id"], request["removed"])
            elif command == "export":
                markdown = render_markdown(db, request["document_id"], request["study_id"])
                result = write_markdown(Path(request["path"]), markdown)
            else:
                raise StudyError("不支持的收藏操作。")
        reply = {"status": "success", "data": result}
    except (StudyError, MarkdownExportError) as error:
        reply = {"status": "failure", "error": str(error)}
    except (OSError, ValueError, TypeError, KeyError, OverflowError, sqlite3.Error):
        reply = {"status": "failure", "error": "无法读写本地研究收藏，请检查书库后重试。"}
    print(json.dumps(reply, ensure_ascii=True))


if __name__ == "__main__":
    main()
