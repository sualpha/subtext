import json
import math
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

if "MarkdownExportError" not in globals():
    from markdown_export import MarkdownExportError, chapter_title_at, markdown_quote, markdown_text, write_markdown


BOOKMARK_PREVIEW_LENGTH = 48
MAX_ANNOTATION_SPAN = 6000
MAX_ANNOTATION_LENGTH = 4000
DEFAULT_READING_PREFERENCES = {
    "font_size": "standard",
    "line_spacing": "standard",
    "theme": "paper",
    "font_family": "songti",
    "custom_font_name": "",
    "page_width": "standard",
    "reading_mode": "scroll",
    "font_size_px": 18.0,
    "line_height": 1.9,
    "paragraph_spacing": 0.4,
    "letter_spacing": 0.015,
}
FONT_SIZE_TO_PX = {
    "small": 15.5,
    "standard": 18.0,
    "large": 20.5,
    "extra-large": 23.5,
}
LINE_SPACING_TO_RATIO = {
    "compact": 1.65,
    "standard": 1.9,
    "relaxed": 2.2,
}
REQUIRED_PREFERENCE_KEYS = ("font_size", "line_spacing", "theme")
READING_PREFERENCE_OPTIONS = {
    "font_size": {"small", "standard", "large", "extra-large"},
    "line_spacing": {"compact", "standard", "relaxed"},
    "theme": {"paper", "light", "parchment", "celadon", "slate", "dark"},
    "font_family": {"songti", "lxgw-wenkai", "heiti", "kaiti", "fangsong", "system_custom"},
    "page_width": {"narrow", "standard", "wide"},
    "reading_mode": {"scroll", "paged-single", "paged-double"},
}
NUMERIC_PREFERENCE_SPECS = {
    "font_size_px": (13.0, 30.0, 1),
    "line_height": (1.3, 2.5, 2),
    "paragraph_spacing": (0.0, 1.5, 2),
    "letter_spacing": (0.0, 0.15, 3),
}
ANNOTATION_COLOR_LABELS = {
    "jade": "人物线索 / 伏笔",
    "amber": "核心论点 / 金句",
    "azure": "修辞细节 / 意象",
    "rose": "存疑 / 待考据",
}
DEFAULT_ANNOTATION_COLOR = "jade"
UNSAFE_FONT_CHARS = set(';\n\r\0{}\\"\'<>')


def is_valid_custom_font_name(value):
    if not isinstance(value, str):
        return False
    trimmed = value.strip()
    if len(trimmed) > 128:
        return False
    if trimmed and trimmed[0] in (".", "@", "#"):
        return False
    return not any(ch in UNSAFE_FONT_CHARS or ord(ch) < 32 for ch in trimmed)


def parse_preference_float(raw, minimum, maximum, precision):
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    if not math.isfinite(value) or value < minimum or value > maximum:
        return None
    return round(value, precision)


class ReadingStateError(Exception):
    pass


def prepare_tables(db):
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS reading_positions (
            document_id TEXT PRIMARY KEY REFERENCES source_documents(document_id),
            snapshot_hash TEXT NOT NULL,
            page_start INTEGER NOT NULL CHECK (page_start >= 0),
            offset INTEGER NOT NULL CHECK (offset >= page_start)
        );
        CREATE TABLE IF NOT EXISTS reading_bookmarks (
            document_id TEXT NOT NULL REFERENCES source_documents(document_id),
            snapshot_hash TEXT NOT NULL,
            offset INTEGER NOT NULL CHECK (offset >= 0),
            created_at TEXT NOT NULL,
            PRIMARY KEY (document_id, snapshot_hash, offset)
        );
        CREATE TABLE IF NOT EXISTS reading_annotations (
            document_id TEXT NOT NULL REFERENCES source_documents(document_id),
            snapshot_hash TEXT NOT NULL,
            start_offset INTEGER NOT NULL CHECK (start_offset >= 0),
            end_offset INTEGER NOT NULL CHECK (end_offset > start_offset),
            quote_hash TEXT NOT NULL,
            body TEXT NOT NULL,
            color TEXT NOT NULL DEFAULT 'jade',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (document_id, start_offset, end_offset)
        );
        CREATE TABLE IF NOT EXISTS reading_preferences (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            font_size TEXT NOT NULL,
            line_spacing TEXT NOT NULL,
            theme TEXT NOT NULL,
            font_family TEXT NOT NULL DEFAULT 'songti',
            custom_font_name TEXT NOT NULL DEFAULT '',
            page_width TEXT NOT NULL DEFAULT 'standard',
            reading_mode TEXT NOT NULL DEFAULT 'scroll',
            font_size_px REAL,
            line_height REAL,
            paragraph_spacing REAL NOT NULL DEFAULT 0.4,
            letter_spacing REAL NOT NULL DEFAULT 0.015
        );
    """)
    ann_cols = {r[1] for r in db.execute("PRAGMA table_info(reading_annotations)").fetchall()}
    if "color" not in ann_cols:
        db.execute("ALTER TABLE reading_annotations ADD COLUMN color TEXT NOT NULL DEFAULT 'jade'")
    pref_cols = {r[1] for r in db.execute("PRAGMA table_info(reading_preferences)").fetchall()}
    if "font_family" not in pref_cols:
        db.execute("ALTER TABLE reading_preferences ADD COLUMN font_family TEXT NOT NULL DEFAULT 'songti'")
    if "custom_font_name" not in pref_cols:
        db.execute("ALTER TABLE reading_preferences ADD COLUMN custom_font_name TEXT NOT NULL DEFAULT ''")
    if "page_width" not in pref_cols:
        db.execute("ALTER TABLE reading_preferences ADD COLUMN page_width TEXT NOT NULL DEFAULT 'standard'")
    if "reading_mode" not in pref_cols:
        db.execute("ALTER TABLE reading_preferences ADD COLUMN reading_mode TEXT NOT NULL DEFAULT 'scroll'")
    if "font_size_px" not in pref_cols:
        db.execute("ALTER TABLE reading_preferences ADD COLUMN font_size_px REAL")
    if "line_height" not in pref_cols:
        db.execute("ALTER TABLE reading_preferences ADD COLUMN line_height REAL")
    if "paragraph_spacing" not in pref_cols:
        db.execute("ALTER TABLE reading_preferences ADD COLUMN paragraph_spacing REAL NOT NULL DEFAULT 0.4")
    if "letter_spacing" not in pref_cols:
        db.execute("ALTER TABLE reading_preferences ADD COLUMN letter_spacing REAL NOT NULL DEFAULT 0.015")


def is_offset(offset, char_count):
    return type(offset) is int and 0 <= offset < char_count


def hash_quote(quote):
    return sha256(quote.encode("utf-8")).hexdigest()


def list_annotations(db, document_id):
    rows = db.execute("""
        SELECT a.start_offset, a.end_offset, a.body, a.color, a.updated_at, a.quote_hash, a.snapshot_hash,
            CASE WHEN a.snapshot_hash = d.text_hash AND a.end_offset <= d.char_count
                THEN substr(d.normalized_text, a.start_offset + 1, a.end_offset - a.start_offset) END AS quote
        FROM reading_annotations a JOIN source_documents d USING (document_id)
        WHERE a.document_id = ?
        ORDER BY a.updated_at DESC, a.start_offset, a.end_offset
    """, (document_id,))
    annotations = []
    for row in rows:
        item = dict(row)
        expected_hash = item.pop("quote_hash")
        raw_color = item.get("color")
        item["color"] = raw_color if raw_color in ANNOTATION_COLOR_LABELS else DEFAULT_ANNOTATION_COLOR
        if item["quote"] is not None and hash_quote(item["quote"]) != expected_hash:
            item["quote"] = None
        annotations.append(item)
    return annotations


def render_annotations_markdown(db, document_id, source, include_quotes):
    if type(include_quotes) is not bool:
        raise ReadingStateError("批注导出选项无效。")
    annotations = sorted(list_annotations(db, document_id), key=lambda row: (row["start_offset"], row["end_offset"]))
    if not annotations:
        raise ReadingStateError("当前版本没有可导出的批注。")

    title = markdown_text(" ".join(source["title"].splitlines()))
    filename = markdown_text(" ".join(source["filename"].splitlines()))
    quote_mode = "包含通过校验的引文" if include_quotes else "本次导出省略引文"
    lines = [
        "# Subtext 个人批注", "",
        f"- 作品 · {title}",
        f"- 本地版本文件 · {filename}",
        f"- 原文快照 ID · {markdown_text(document_id)}",
        f"- 原文快照 SHA-256 · {markdown_text(source['text_hash'])}",
        f"- 原文引文 · {quote_mode}",
    ]
    for index, annotation in enumerate(annotations, start=1):
        start, end = annotation["start_offset"], annotation["end_offset"]
        quote = annotation["quote"]
        lines.extend([
            "", f"## 批注 {index}", "",
            f"- 原文范围 · [{start}, {end})（Unicode 码点）",
            f"- 语义标记 · {ANNOTATION_COLOR_LABELS.get(annotation.get('color'), ANNOTATION_COLOR_LABELS[DEFAULT_ANNOTATION_COLOR])}",
            f"- 更新时间（UTC） · {annotation['updated_at']}",
        ])
        if annotation["snapshot_hash"] != source["text_hash"]:
            lines.append(f"- 批注绑定的 SHA-256 · {markdown_text(annotation['snapshot_hash'])}")
        if quote is not None:
            chapter = chapter_title_at(db, document_id, start)
            if chapter:
                lines.append(f"- 起点最近目录项 · {markdown_text(chapter)}")
        lines.extend(["", "### 个人批注", "", markdown_text(annotation["body"]) or "仅保存高亮。"])
        if quote is None:
            lines.extend(["", "### 原文引文", "", "原文暂无法校验。"])
        elif include_quotes:
            lines.extend(["", "### 原文引文", "", *markdown_quote(quote)])
    return "\n".join(lines) + "\n"


def update_annotations(db, request, scope, char_count):
    start, end = request["start_offset"], request["end_offset"]
    if type(start) is not int or type(end) is not int or not 0 <= start < end:
        raise ReadingStateError("批注范围无效。")
    document_id, snapshot_hash = scope
    if request["command"] == "remove_annotation":
        db.execute("""
            DELETE FROM reading_annotations WHERE document_id = ? AND start_offset = ? AND end_offset = ?
        """, (document_id, start, end))
    else:
        if end > char_count:
            raise ReadingStateError("批注范围已超出当前原文快照。")
        body = request["body"]
        if not isinstance(body, str) or len(body) > MAX_ANNOTATION_LENGTH or "\0" in body:
            raise ReadingStateError(f"批注最多可填写 {MAX_ANNOTATION_LENGTH} 个字符。")
        color = request.get("color", DEFAULT_ANNOTATION_COLOR)
        if not isinstance(color, str) or color not in ANNOTATION_COLOR_LABELS:
            raise ReadingStateError("批注语义颜色无效。")
        if end - start > MAX_ANNOTATION_SPAN:
            raise ReadingStateError("请选择一页正文以内的批注范围。")
        quote = db.execute("""
            SELECT substr(normalized_text, ?, ?) FROM source_documents WHERE document_id = ?
        """, (start + 1, end - start, document_id)).fetchone()[0]
        if quote != request["quote"] or not quote.strip():
            raise ReadingStateError("所选内容与当前快照的原文不匹配。请重新选择正文。")
        updated_at = datetime.now(timezone.utc).isoformat()
        result = db.execute("""
            INSERT INTO reading_annotations
                (document_id, snapshot_hash, start_offset, end_offset, quote_hash, body, color, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (document_id, start_offset, end_offset) DO UPDATE SET
                body = excluded.body,
                color = excluded.color,
                updated_at = CASE
                    WHEN reading_annotations.body = excluded.body AND reading_annotations.color = excluded.color
                    THEN reading_annotations.updated_at
                    ELSE excluded.updated_at
                END
            WHERE reading_annotations.snapshot_hash = excluded.snapshot_hash
                AND reading_annotations.quote_hash = excluded.quote_hash
        """, (document_id, snapshot_hash, start, end, hash_quote(quote), body.strip(), color, updated_at))
        if not result.rowcount:
            raise ReadingStateError("已有批注的原文校验失败。请先检查该批注。")
    return list_annotations(db, document_id)


def load_preferences(db):
    row = db.execute(
        """SELECT font_size, line_spacing, theme, font_family, custom_font_name, page_width, reading_mode,
                  font_size_px, line_height, paragraph_spacing, letter_spacing
           FROM reading_preferences WHERE id = 1"""
    ).fetchone()
    if row is None:
        return DEFAULT_READING_PREFERENCES.copy()
    prefs = {
        key: row[key] if row[key] in options else DEFAULT_READING_PREFERENCES[key]
        for key, options in READING_PREFERENCE_OPTIONS.items()
    }
    raw_custom = row["custom_font_name"] if is_valid_custom_font_name(row["custom_font_name"]) else ""
    prefs["custom_font_name"] = raw_custom.strip()
    if prefs["font_family"] == "system_custom" and not prefs["custom_font_name"]:
        prefs["font_family"] = DEFAULT_READING_PREFERENCES["font_family"]

    fallback_numeric = {
        "font_size_px": FONT_SIZE_TO_PX.get(prefs["font_size"], DEFAULT_READING_PREFERENCES["font_size_px"]),
        "line_height": LINE_SPACING_TO_RATIO.get(prefs["line_spacing"], DEFAULT_READING_PREFERENCES["line_height"]),
        "paragraph_spacing": DEFAULT_READING_PREFERENCES["paragraph_spacing"],
        "letter_spacing": DEFAULT_READING_PREFERENCES["letter_spacing"],
    }
    for key, (minimum, maximum, precision) in NUMERIC_PREFERENCE_SPECS.items():
        parsed = parse_preference_float(row[key], minimum, maximum, precision)
        prefs[key] = parsed if parsed is not None else fallback_numeric[key]
    return prefs


def save_preferences(db, preferences):
    if not isinstance(preferences, dict):
        raise ReadingStateError("阅读设置无效。")
    for req_key in REQUIRED_PREFERENCE_KEYS:
        if req_key not in preferences:
            raise ReadingStateError("阅读设置无效。")
    values = {}
    for key, options in READING_PREFERENCE_OPTIONS.items():
        value = preferences.get(key, DEFAULT_READING_PREFERENCES[key])
        if not isinstance(value, str) or value not in options:
            raise ReadingStateError("阅读设置无效。")
        values[key] = value
    raw_custom = preferences.get("custom_font_name", "")
    if not is_valid_custom_font_name(raw_custom):
        raise ReadingStateError("所选本机字体名称包含不支持的字符。")
    values["custom_font_name"] = raw_custom.strip()
    if values["font_family"] == "system_custom" and not values["custom_font_name"]:
        raise ReadingStateError("请选择一款本机已安装的字体。")

    fallback_numeric = {
        "font_size_px": FONT_SIZE_TO_PX[values["font_size"]],
        "line_height": LINE_SPACING_TO_RATIO[values["line_spacing"]],
        "paragraph_spacing": DEFAULT_READING_PREFERENCES["paragraph_spacing"],
        "letter_spacing": DEFAULT_READING_PREFERENCES["letter_spacing"],
    }
    for key, (minimum, maximum, precision) in NUMERIC_PREFERENCE_SPECS.items():
        if key not in preferences or preferences[key] is None:
            values[key] = fallback_numeric[key]
        else:
            parsed = parse_preference_float(preferences[key], minimum, maximum, precision)
            if parsed is None:
                raise ReadingStateError("阅读设置无效。")
            values[key] = parsed

    db.execute("""
        INSERT INTO reading_preferences (
            id, font_size, line_spacing, theme, font_family, custom_font_name, page_width, reading_mode,
            font_size_px, line_height, paragraph_spacing, letter_spacing
        )
        VALUES (
            1, :font_size, :line_spacing, :theme, :font_family, :custom_font_name, :page_width, :reading_mode,
            :font_size_px, :line_height, :paragraph_spacing, :letter_spacing
        )
        ON CONFLICT (id) DO UPDATE SET
            font_size = excluded.font_size,
            line_spacing = excluded.line_spacing,
            theme = excluded.theme,
            font_family = excluded.font_family,
            custom_font_name = excluded.custom_font_name,
            page_width = excluded.page_width,
            reading_mode = excluded.reading_mode,
            font_size_px = excluded.font_size_px,
            line_height = excluded.line_height,
            paragraph_spacing = excluded.paragraph_spacing,
            letter_spacing = excluded.letter_spacing
    """, values)
    return values


def dispatch(db, request):
    command = request["command"]
    if command == "load_preferences":
        return load_preferences(db)
    if command == "save_preferences":
        return save_preferences(db, request["preferences"])
    document_id = request["document_id"]
    source = db.execute(
        "SELECT title, filename, text_hash, char_count FROM source_documents WHERE document_id = ?", (document_id,),
    ).fetchone()
    if source is None:
        raise ReadingStateError("找不到对应的原文快照。")

    scope = (document_id, source["text_hash"])
    char_count = source["char_count"]
    if command == "export_annotations":
        return render_annotations_markdown(db, document_id, source, request["include_quotes"])
    if command == "list_annotations":
        return list_annotations(db, document_id)
    if command in ("save_annotation", "remove_annotation"):
        return update_annotations(db, request, scope, char_count)
    if command == "load_position":
        row = db.execute("""
            SELECT page_start, offset FROM reading_positions
            WHERE document_id = ? AND snapshot_hash = ? AND offset < ?
        """, (*scope, char_count)).fetchone()
        return dict(row) if row else None
    if command == "list_bookmarks":
        rows = db.execute("""
            SELECT b.offset AS start_offset, b.created_at, substr(d.normalized_text, b.offset + 1, ?) AS quote
            FROM reading_bookmarks b JOIN source_documents d USING (document_id)
            WHERE b.document_id = ? AND b.snapshot_hash = ? AND b.offset < ?
            ORDER BY b.created_at DESC, b.offset
        """, (BOOKMARK_PREVIEW_LENGTH, *scope, char_count))
        return [
            {**dict(row), "end_offset": row["start_offset"] + len(row["quote"])}
            for row in rows
        ]

    offset = request["offset"]
    if not is_offset(offset, char_count):
        raise ReadingStateError("该位置已超出当前原文快照。")
    if command == "save_position":
        page_start = request["page_start"]
        if not is_offset(page_start, char_count) or page_start > offset:
            raise ReadingStateError("该页起点与阅读位置不匹配。")
        db.execute("""
            INSERT INTO reading_positions (document_id, snapshot_hash, page_start, offset)
            VALUES (?, ?, ?, ?) ON CONFLICT (document_id) DO UPDATE
            SET snapshot_hash = excluded.snapshot_hash, page_start = excluded.page_start, offset = excluded.offset
        """, (*scope, page_start, offset))
    elif command == "add_bookmark":
        db.execute("""
            INSERT INTO reading_bookmarks (document_id, snapshot_hash, offset, created_at)
            VALUES (?, ?, ?, ?) ON CONFLICT (document_id, snapshot_hash, offset) DO NOTHING
        """, (*scope, offset, datetime.now(timezone.utc).isoformat()))
    elif command == "remove_bookmark":
        db.execute("""
            DELETE FROM reading_bookmarks WHERE document_id = ? AND snapshot_hash = ? AND offset = ?
        """, (*scope, offset))
    else:
        raise ReadingStateError("不支持的阅读记录操作。")
    return None


def main():
    try:
        request = json.loads(sys.stdin.buffer.read())
        export = request["command"] == "export_annotations"
        uri = Path(sys.argv[1]).resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            prepare_tables(db)
            with db:
                if export:
                    db.execute("BEGIN")
                data = dispatch(db, request)
        if export:
            data = write_markdown(Path(request["path"]), data)
        response = {"status": "success", "data": data}
    except (ReadingStateError, MarkdownExportError) as error:
        response = {"status": "failure", "error": str(error)}
    except (OSError, sqlite3.Error):
        response = {"status": "failure", "error": "无法访问本地阅读记录，请检查磁盘空间和权限后重试。"}
    except (KeyError, TypeError, ValueError, OverflowError):
        response = {"status": "failure", "error": "本地阅读记录请求格式无效。"}
    print(json.dumps(response, ensure_ascii=True))


if __name__ == "__main__":
    main()
