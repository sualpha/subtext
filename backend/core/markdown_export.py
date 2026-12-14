"""本地 Markdown 导出的文本转义与文件写入。"""

import os
import re
from pathlib import Path
from tempfile import mkstemp


class MarkdownExportError(Exception):
    pass


_INLINE_CITE_CLUSTER_RE = re.compile(r"\[[EW]\d+\](?:[ \t,，、;；·]*\[[EW]\d+\])*")
_CJK_SPACE_BEFORE_PUNCT_RE = re.compile(
    r"([\u4E00-\u9FFF\u3000-\u303F\uFF00-\uFFEF])[ \t]+(?=[。，；：、！？）》」』】.,;:!?)\n]|$)"
)
_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+(?=[。，；：、！？）》」』】.,;:!?)])")


def strip_inline_citations(text):
    """移除导出正文中的行内 [E1]/[W1] 内部证据编号并清理多余空格。"""
    if not text:
        return ""
    cleaned = _INLINE_CITE_CLUSTER_RE.sub("", str(text))
    cleaned = _CJK_SPACE_BEFORE_PUNCT_RE.sub(r"\1", cleaned)
    cleaned = _SPACE_BEFORE_PUNCT_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    return cleaned.strip()


def markdown_text(text):
    # 将原始 HTML、链接和 Markdown 语法作为普通文字呈现。
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"([\\\x60*_{}\[\]()#+.!|\-~])", r"\\\1", text)


def markdown_quote(text):
    return ["> " + line if line else ">" for line in markdown_text(text).split("\n")]


def chapter_title_at(db, document_id, offset):
    row = db.execute("""
        SELECT title FROM document_chapters WHERE document_id = ? AND start_offset <= ?
        ORDER BY start_offset DESC LIMIT 1
    """, (document_id, offset)).fetchone()
    return " ".join(row["title"].splitlines()) if row else None


def write_markdown(path, text):
    if path.suffix.lower() not in {".md", ".markdown"}:
        raise MarkdownExportError("请使用 .md 或 .markdown 作为导出文件扩展名。")
    try:
        fd, temporary = mkstemp(prefix=".subtext-export-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
                output.write(text)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
    except OSError as error:
        raise MarkdownExportError("无法写入 Markdown 文件，请检查所选位置与磁盘空间。") from error
    return {"filename": path.name}
