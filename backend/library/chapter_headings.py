"""TXT 标题识别，与原文快照解析及全书地图共用。"""

import re


_CHAPTER_NUMERALS = r"[0-9０-９零〇一二三四五六七八九十百千万两]+"
_CHAPTER_LEGACY_TITLE = re.compile(rf"第{_CHAPTER_NUMERALS}[章节回卷部篇幕].*")
_CHAPTER_VOLUME_TITLE = re.compile(rf"(?:第{_CHAPTER_NUMERALS}[卷部篇]|卷[ \t]*{_CHAPTER_NUMERALS}).*")
_CHAPTER_STANDALONE_TITLE = re.compile(
    rf"(?:楔子|序幕|序章|序言|序|前言|译者序|作者序|尾声|后记|跋|致谢|鸣谢|终章|(?:番外|外传)篇?(?:第?{_CHAPTER_NUMERALS}[章回节幕]?)?|"
    r"感言|附录|设定|请假(?:请假)?)"
    r"(?:[ \t　：:·—―、，,.。~～！!（(\[【]+.*)?"
)
_CHAPTER_NON_NARRATIVE_TITLE = re.compile(r"^(?:番外|外传|感言|附录|设定|请假|序言|序(?:$|[ 　：:])|前言|后记|跋|译者序|作者序|鸣谢|致谢|Appendix|Preface|Afterword|Acknowledg)", re.I)
_CHAPTER_TOP_LEVEL_TITLE = re.compile(r"楔子|序|尾声|后记")


def is_paratext_title(title):
    return _CHAPTER_NON_NARRATIVE_TITLE.search(title) is not None


def is_main_narrative_title(title):
    return not is_paratext_title(title)


def is_legacy_txt_heading(title):
    return _CHAPTER_LEGACY_TITLE.fullmatch(title) is not None


def has_custom_chapter_catalog(db, document_id):
    table = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'document_catalog_overrides'").fetchone()
    return table is not None and db.execute(
        "SELECT 1 FROM document_catalog_overrides WHERE document_id = ?", (document_id,),
    ).fetchone() is not None


def iter_txt_chapter_headings(text):
    """逐行生成绝对码点坐标，卷标题与卷内章回分层。"""
    offset = 0
    in_volume = False
    while offset < len(text):
        start = offset
        newline = text.find("\n", start)
        end = len(text) if newline == -1 else newline
        offset = end + 1
        title = text[start:end].strip()
        if not 1 <= len(title) <= 120:
            continue
        if _CHAPTER_VOLUME_TITLE.fullmatch(title):
            in_volume = True
            yield start, title, 1
        elif is_legacy_txt_heading(title):
            yield start, title, 2 if in_volume else 1
        elif _CHAPTER_STANDALONE_TITLE.fullmatch(title):
            if _CHAPTER_TOP_LEVEL_TITLE.match(title):
                in_volume = False
            yield start, title, 2 if in_volume else 1
