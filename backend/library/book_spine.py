"""Deterministic, rebuildable navigation for an immutable book snapshot."""
import bisect
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from types import SimpleNamespace

from chapter_headings import (
    has_custom_chapter_catalog, is_legacy_txt_heading, is_paratext_title,
    iter_txt_chapter_headings,
)

_VERSION = 3
_LEGACY_LIMIT = 2001
_TAIL = re.compile(r"(?im)^[\t 　]*(?:[（(【\[]\s*)?(?:[pｐ][sｓ][\t ]*[:：.．、]|作者(?:的话|有话说|按)\s*[:：])")
_WHITESPACE = re.compile(r"\s*")
_SEPARATORS = " \n\r\t　—-_=＊*"
_SPEECH_VERBS = (
    r"说道|答道|问道|笑道|冷笑道|苦笑道|微笑道|喊道|叫道|叹道|喝道|吼道|回道|骂道|哼道|"
    r"低声说|低声道|轻声道|沉声道|冷声道|小声说|大声说|高声道|自语道|心想|想道|暗想|"
    r"(?:回答|反问|追问|质问|解释|补充|吩咐|喃喃|自语)道?"
)
_PRE_CUE = re.compile(
    rf"(?:{_SPEECH_VERBS}|(?:说|问)(?:[：:，,“「『]|完[，,])|问(?:我|他|她|你)[：:，,]?)"
)
_POST_CUE = re.compile(
    rf"[”」』]\s*([\u3400-\u9fff·]{{2,14}}?)(?:{_SPEECH_VERBS}|说|问|答)(?=[，,。！？；：:\s]|$)"
)
_CLAUSE_SPLIT = re.compile(r"[，,。！？；：:\n\r\t　“”「」『』（）()《》—…]+")
_MOD_TAIL = re.compile(
    r"(?:"
    r"[\u3400-\u9fff]{1,4}地|"
    r"(?:回过|转过|别过|扭过|偏过)(?:头|身)(?:来|去)?|"
    r"(?:抬起|低下)(?:头|身)(?:来|去)?|"
    r"摇(?:了|着)?(?:摇)?头|点(?:了|着)?(?:点)?头|"
    r"皱(?:着|了皱|起)?眉(?:头)?|挑(?:了挑|起)?眉|"
    r"叹(?:了)?(?:一)?口气|松(?:了)?(?:一)?口气|深吸(?:了)?(?:一)?口气|"
    r"耸(?:了耸)?肩|摊(?:了摊)?手|摆(?:了摆)?手|挥(?:了挥)?手|"
    r"顿了顿|停了停|愣了(?:一下|片刻)?|沉默(?:了)?(?:片刻|一会儿)?|犹豫(?:了)?(?:一下|片刻)?|"
    r"(?:微微|轻轻|淡淡|冷冷|苦苦)一[笑愣怔顿叹惊]|"
    r"(?:微|苦|冷|轻|淡|大|狞|讪|失)?笑(?:了笑|着|了一下|了一声)?|"
    r"(?:走|迎|跑|冲|凑|靠|围|追|跟|跳|扑|爬|站)?(?:上来|下来|过来|过去|出来|进来|起来|回去)|"
    r"(?:望着|看着|盯着|瞥了|指着|朝着|对着|向着|冲着)[\u3400-\u9fff·]{0,5}|"
    r"(?:对|向|朝|冲|跟|同|替|给)(?:我|你|他|她|它|自己|众人|大家|他们|她们|我们|你们)|"
    r"忍(?:不住)?|不由(?:得|自主)?|禁不住|不禁|忽然|突然|猛然|顿时|随即|立刻|马上|连忙|急忙|赶紧|"
    r"终于|缓缓|慢慢|轻轻|淡淡|冷冷|静静|默默|悄悄|暗暗|微微|"
    r"低声|轻声|小声|大声|高声|沉声|冷声|厉声|柔声|朗声|齐声|失声|随口|顺口|脱口|"
    r"开口|接口|插口|接话|插话|追问|反问|回答|回应|解释|补充|吩咐|叮嘱|喃喃|自语|"
    r"抬头|低头|回头|转头|扭头|偏头|转身|起身|上前|退后|继续|接着|再次|重新|"
    r"[又也却便就才只都还再先忙冷微轻低高大小正已曾刚仍]"
    r")+$"
)
_TARGET_PREP = re.compile(r"^([\u3400-\u9fff·]{2,10}?)(?:对|向|朝|冲|望着|看着|盯着)[\u3400-\u9fff·]{1,6}$")
_DOT_NAME = re.compile(r"[\u3400-\u9fff]{2,6}(?:·[\u3400-\u9fff]{2,6})+")
_CJK_NAME = re.compile(r"[\u3400-\u9fff]{2,8}$")
_BAD_START = frozenset("的一不是了能有会也还在说都好又就让使当把对被给看着吗吧呢和但嗯然后随直到向从只便正这那你我他她它却而并或若如因所以虽既即很更最太真刚已曾仍再先忙么个")
_BAD_END = frozenset("地的得着了不没在有吗吧呢啊呀哦嗯么们无非未说道问答笑想看望听喊叫叹喝吼骂哼")
_BAD_NAME = {
    "自己", "众人", "对方", "主角", "老者", "少女", "少年", "男人", "女人", "老人", "女子", "男子",
    "主人", "有人", "旁人", "别人", "他人", "世人", "常人", "凡人", "某人", "无人", "何人",
    "其他人", "所有人", "那个人", "这个人", "一些人", "不少人", "许多人", "很多人", "大多数",
    "年轻人", "中年人", "老年人", "一人", "两人", "三人", "几人", "数人", "二人", "大家",
    "他们", "她们", "我们", "你们", "声音", "知道", "摇头", "点头", "开口", "微微", "终于",
    "没有", "忍不住", "忽然", "如此", "立刻", "回过头", "过头", "回头", "低头", "抬头", "转头",
    "扭头", "偏头", "眉头", "心头", "继续", "不由", "禁不住", "赶紧", "轻声", "低声", "沉声",
    "小声", "大声", "高声", "冷声", "厉声", "柔声", "朗声", "齐声", "失声", "出声", "缓缓",
    "慢慢", "静静", "冷冷", "淡淡", "轻轻", "默默", "悄悄", "接着", "忍不", "这么", "那么",
    "怎么", "什么", "摇了摇头", "点了点头", "皱着眉头", "叹了口气", "没好气", "好气", "口气",
    "心里", "心中", "脑海", "同时", "此时", "这时", "那时", "顿时", "随即", "片刻", "忽然间",
    "突然间", "一下子", "无法", "不能", "不敢", "不想", "不会", "不知", "不用", "不必",
    "可以", "能够", "应该", "必须", "需要", "想要", "打算", "准备", "试图", "似乎",
    "眼睛", "眼神", "目光", "脸色", "表情", "神色", "嘴角", "微微一",
    "上来", "下来", "过来", "过去", "出来", "进来", "起来", "回去", "二话", "话没",
}
_LABEL = re.compile(r"[「『《“](.{2,10}?)[」』》”][：:]|(?:所谓|称为)[「『“](.{2,10}?)[」』”]")
_ALIAS = re.compile(r"(?:你|我|他|她)(?:原本|原来)?是([\u3400-\u9fff]{2,5})[，,、](?:但)?(?:也|同样)是([\u3400-\u9fff]{2,5})(?=[，,。！？、；”」\s]|$)")
_LANDMARK = re.compile(r"序章|序幕|楔子|终章|最终章|尾声|结局|终局|转折|结算|结语|余论")
_VIEW = re.compile(r"^(?:视角[：:]\s*|([^：:]{2,8})的视角$)")


def clean_speaker_clause(clause):
    """Strip trailing adverbs, gestures and addressee phrases from a pre-speech clause."""
    clause = (clause or "").strip()
    if not clause:
        return ""
    for _ in range(3):
        stripped = _MOD_TAIL.sub("", clause)
        if stripped == clause:
            break
        clause = stripped
    match = _TARGET_PREP.match(clause)
    if match:
        clause = match.group(1)
        for _ in range(2):
            stripped = _MOD_TAIL.sub("", clause)
            if stripped == clause:
                break
            clause = stripped
    return clause


def is_valid_person_candidate(candidate):
    if not candidate or len(candidate) < 2:
        return False
    if candidate in _BAD_NAME or "地" in candidate:
        return False
    if candidate[0] in _BAD_START or candidate[-1] in _BAD_END:
        return False
    return True


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def stratum(offset, size, count=5):
    return min(count, 1 + offset * count // max(1, size))


def stratum_bounds(index, size, count=5):
    return ((size * (index - 1) + count - 1) // count, (size * index + count - 1) // count)


def _catalog(db, document_id):
    rows = [tuple(row) for row in db.execute(
        "SELECT start_offset,title,level FROM document_chapters WHERE document_id=? ORDER BY start_offset",
        (document_id,),
    )] if _table(db, "document_chapters") else []
    nav = db.execute("SELECT navigation_json FROM epub_navigation WHERE document_id=?", (document_id,)).fetchone() if _table(db, "epub_navigation") else None
    return rows, nav[0] if nav else "", has_custom_chapter_catalog(db, document_id)


def _headings(text, filename, rows, navigation, custom):
    if filename.lower().endswith(".txt") and not custom:
        detected = list(iter_txt_chapter_headings(text))
        legacy = [entry[:2] + (1,) for entry in detected if is_legacy_txt_heading(entry[1])]
        if not rows or rows == legacy[:_LEGACY_LIMIT] or rows == detected[:_LEGACY_LIMIT]:
            return detected
    if navigation and not custom:
        try:
            entries = json.loads(navigation).get("entries", [])
        except (TypeError, ValueError, AttributeError):
            entries = []
        # EPUB often has several TOC labels pointing at the same paragraph.
        if entries and all(len(entry) == 3 for entry in entries):
            return sorted(((int(s), str(t), int(level)) for s, t, level in entries), key=lambda item: item[0])
    return rows


def _chapters(text, entries, rows):
    by_offset = defaultdict(list)
    for start, title, level in entries:
        if 0 <= start < len(text):
            by_offset[start].append((title, level))
    if 0 not in by_offset:
        by_offset[0].append(("正文", 1))
    offsets = sorted(by_offset)
    toc = [row[0] for row in rows]
    stack = []
    chapters = []
    for start, end in zip(offsets, offsets[1:] + [len(text)]):
        if start == end:
            continue
        same_offset = by_offset[start]
        for title, level in same_offset:
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
        title, level = same_offset[-1]
        line_end = text.find("\n", start, end)
        line_end = end if line_end < 0 else line_end
        body_start = start
        if line_end - start < 180 and text[start:line_end].strip("# \t　\r") == title:
            body_start = min(end, line_end + 1)
        body_start = _WHITESPACE.match(text, body_start, end).end()
        if not text[body_start:end].strip(_SEPARATORS):
            continue
        role = "paratext" if any(is_paratext_title(name) for _, name in stack) else "main_text"
        ps = _TAIL.search(text, body_start, end) if role == "main_text" else None
        body_end = ps.start() if ps else end
        if ps:
            body_end = body_start + len(text[body_start:body_end].rstrip())
        path = [name for _, name in stack]
        chapters.append({
            "global_index": len(chapters) + 1, "chapter_index": len(chapters) + 1,
            "toc_chapter_index": max(1, bisect.bisect_right(toc, start)),
            "title": title, "path": path, "volume": path[0] if len(path) > 1 else "",
            "level": level, "start_offset": start, "end_offset": end,
            "body_start": body_start, "body_end": body_end, "discourse_role": role,
            "progress_pct": round(start * 100 / max(1, len(text)), 1), "stratum_id": f"S{stratum(start, len(text))}",
        })
    for chapter in chapters:
        chapter["total_chapters"] = len(chapters)
    return chapters


def _record_speaker_candidates(names, raw_clause, *, from_post=False):
    cleaned = clean_speaker_clause(raw_clause)
    if not cleaned:
        return
    dot = _DOT_NAME.search(cleaned)
    if dot:
        if is_valid_person_candidate(dot[0]):
            names[dot[0]] += 1
        return
    if from_post:
        if 2 <= len(cleaned) <= 5 and all("\u3400" <= ch <= "\u9fff" for ch in cleaned):
            if is_valid_person_candidate(cleaned):
                names[cleaned] += 2
        return
    match = _CJK_NAME.search(cleaned)
    if not match:
        return
    token = match[0]
    if token in _BAD_NAME:
        return
    for size in (2, 3, 4, 5):
        if len(token) >= size:
            candidate = token[-size:]
            if is_valid_person_candidate(candidate):
                names[candidate] += 1


def _entities(text, chapters):
    names, labels = Counter(), Counter()
    aliases = []
    for chapter in chapters:
        if chapter["discourse_role"] != "main_text":
            continue
        start, end = chapter["body_start"], chapter["body_end"]
        for cue in _PRE_CUE.finditer(text, start, end):
            window = text[max(start, cue.start() - 18):cue.start()]
            clause = _CLAUSE_SPLIT.split(window)[-1]
            _record_speaker_candidates(names, clause, from_post=False)
        for post in _POST_CUE.finditer(text, start, end):
            _record_speaker_candidates(names, post.group(1), from_post=True)
        for match in _LABEL.finditer(text, start, end):
            term = match[1] or match[2]
            if not any(c in term for c in "。！？\n，"):
                labels[term] += 1
        for match in _ALIAS.finditer(text, start, end):
            first, second = match.groups()
            if first != second and first not in _BAD_NAME and second not in _BAD_NAME:
                aliases.append({"names": [first, second], "start_offset": match.start(), "end_offset": match.end(),
                                "global_index": chapter["global_index"], "toc_chapter_index": chapter["toc_chapter_index"],
                                "quote_hash": _hash(match[0]), "kind": "explicit_co_reference"})
    # Drop broken fragments dominated by a longer candidate in cue counts or full-text counts.
    raw_candidates = [name for name, count in names.most_common(120) if count >= 4]
    raw_candidates = [name for name in raw_candidates if not any(
        len(other) > len(name) and other.endswith(name) and names[other] >= names[name] * 0.75
        for other in raw_candidates
    )]
    min_text_hits = 4 if len(text) >= 15000 else 1
    person_hits = {}
    for term in raw_candidates:
        hits = [[ch["global_index"], count] for ch in chapters if ch["discourse_role"] == "main_text"
                and (count := text.count(term, ch["body_start"], ch["body_end"]))]
        total = sum(hit[1] for hit in hits)
        if total >= min_text_hits:
            person_hits[term] = (total, hits)
    candidates = [
        name for name in person_hits
        if not any(
            len(other) > len(name) and name in other and person_hits[other][0] >= person_hits[name][0] * 0.85
            for other in person_hits
        )
    ]
    candidates = sorted(candidates, key=lambda item: (-person_hits[item][0], item))[:30]
    for alias in aliases[:20]:
        for name in alias["names"]:
            if name not in candidates:
                candidates.append(name)
    terms = candidates + [term for term, count in labels.most_common(12) if count >= 2 and term not in candidates]
    entities = []
    for term in terms:
        if term in person_hits:
            total, hits = person_hits[term]
        else:
            hits = [[ch["global_index"], count] for ch in chapters if ch["discourse_role"] == "main_text"
                    and (count := text.count(term, ch["body_start"], ch["body_end"]))]
            total = sum(hit[1] for hit in hits)
        if not hits:
            continue
        entities.append({
            "name": term, "kind": "person" if term in candidates else "concept", "count": total,
            "first_chapter": hits[0][0], "last_chapter": hits[-1][0], "chapters": hits,
        })
    return sorted(entities, key=lambda item: (-item["count"], item["name"])), aliases[:20]


def build_book_spine(text, filename, rows=(), navigation="", custom=False):
    chapters = _chapters(text, _headings(text, filename, list(rows), navigation, custom), rows)
    main = [ch for ch in chapters if ch["discourse_role"] == "main_text"]
    landmarks = {}
    volumes = defaultdict(list)
    viewpoints = []
    for chapter in main:
        if chapter["volume"]:
            volumes[chapter["volume"]].append(chapter)
        if _LANDMARK.search(chapter["title"]):
            landmarks[chapter["global_index"]] = "title"
        if (marker := _VIEW.search(chapter["title"])):
            viewpoint = marker[1] or chapter["title"][marker.end():]
            if viewpoint:
                viewpoints.append({"global_index": chapter["global_index"], "label": viewpoint.strip()})
    for group in volumes.values():
        landmarks.setdefault(group[0]["global_index"], "volume_open")
        landmarks.setdefault(group[-1]["global_index"], "volume_close")
    if main:
        landmarks.setdefault(main[0]["global_index"], "book_open")
        landmarks.setdefault(main[-1]["global_index"], "book_close")
    entities, aliases = _entities(text, chapters)
    return {
        "char_count": len(text), "chapters": chapters, "entities": entities, "aliases": aliases,
        "viewpoint_markers": viewpoints, "landmarks": [{"global_index": i, "kind": kind}
                                                      for i, kind in sorted(landmarks.items())],
    }


def _store_entities(db, document_id, snapshot_hash, spine):
    # Preserve historical rows and the desktop dictionary's legacy read contract.
    db.execute("""CREATE TABLE IF NOT EXISTS knowledge_entities (
        entity_id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES source_documents(document_id),
        snapshot_hash TEXT NOT NULL, name TEXT NOT NULL, aliases_json TEXT NOT NULL, entity_kind TEXT NOT NULL,
        role_summary TEXT NOT NULL, lifecycle TEXT NOT NULL, alias_reveals_json TEXT NOT NULL DEFAULT '[]')""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(knowledge_entities)")}
    if "alias_reveals_json" not in columns:
        db.execute("ALTER TABLE knowledge_entities ADD COLUMN alias_reveals_json TEXT NOT NULL DEFAULT '[]'")
    db.execute("DELETE FROM knowledge_entities WHERE document_id=? AND entity_id LIKE 'spine:%'", (document_id,))
    chapter_index = {row["global_index"]: row["toc_chapter_index"] for row in spine["chapters"]}
    by_name = {entity["name"]: entity for entity in spine["entities"]}
    seen = set()
    for entity in spine["entities"]:
        name = entity["name"]
        if name in seen:
            continue
        matches = {alias["names"][0] if alias["names"][1] == name else alias["names"][1]: alias["toc_chapter_index"]
                   for alias in reversed(spine["aliases"]) if name in alias["names"]}
        matches = {other: reveal for other, reveal in matches.items() if other in by_name and other not in seen}
        seen.update(matches)
        first = chapter_index[entity["first_chapter"]]
        reveals = [{"alias": name, "first_chapter_index": first,
                    "reveal_chapter_index": max(first, min(matches.values(), default=first))}]
        for alias, reveal in matches.items():
            appeared = chapter_index[by_name[alias]["first_chapter"]]
            reveals.append({"alias": alias, "first_chapter_index": appeared, "reveal_chapter_index": max(appeared, reveal)})
        if not db.execute("SELECT 1 FROM knowledge_entities WHERE document_id=? AND snapshot_hash=? AND name=? AND lifecycle='active'",
                          (document_id, snapshot_hash, name)).fetchone():
            fields = ["entity_id", "document_id", "snapshot_hash", "name", "aliases_json",
                      "entity_kind", "role_summary", "lifecycle", "alias_reveals_json"]
            values = ["spine:" + _hash(f"{document_id}:{name}"), document_id, snapshot_hash, name,
                      json.dumps(list(matches), ensure_ascii=False), entity["kind"], "", "active",
                      json.dumps(reveals, ensure_ascii=False)]
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            for field in ("created_at", "updated_at"):
                if field in columns:
                    fields.append(field)
                    values.append(now)
            placeholders = ",".join("?" for _ in fields)
            db.execute(f"INSERT INTO knowledge_entities ({','.join(fields)}) VALUES ({placeholders})", values)



def load_book_spine(db, doc, text, *, persist=True):
    document_id, snapshot_hash, filename = doc.document_id, doc.snapshot_hash, doc.filename
    rows, nav, custom = _catalog(db, document_id)
    key = _hash(json.dumps([_VERSION, rows, nav, custom], ensure_ascii=False))
    if _table(db, "book_spines"):
        cached = db.execute("SELECT payload FROM book_spines WHERE document_id=? AND snapshot_hash=? AND catalog_hash=?",
                            (document_id, snapshot_hash, key)).fetchone()
        if cached:
            return json.loads(cached[0])
    spine = build_book_spine(text, filename, rows, nav, custom)
    if persist:
        db.execute("SAVEPOINT save_book_spine")
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS book_spines (
                document_id TEXT PRIMARY KEY REFERENCES source_documents(document_id) ON DELETE CASCADE,
                snapshot_hash TEXT NOT NULL, catalog_hash TEXT NOT NULL, payload TEXT NOT NULL)""")
            _store_entities(db, document_id, snapshot_hash, spine)
            db.execute("INSERT OR REPLACE INTO book_spines VALUES (?,?,?,?)",
                       (document_id, snapshot_hash, key, json.dumps(spine, ensure_ascii=False, separators=(",", ":"))))
        except sqlite3.Error as exc:
            db.execute("ROLLBACK TO save_book_spine")
            # Derivations can still be computed with an explicitly read-only database.
            if getattr(exc, "sqlite_errorcode", 0) & 255 not in {sqlite3.SQLITE_READONLY, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise
        finally:
            db.execute("RELEASE save_book_spine")
    return spine


def chapter_at(chapters, offset):
    i = bisect.bisect_right(chapters, offset, key=lambda ch: ch["start_offset"]) - 1
    return chapters[i] if i >= 0 and offset < chapters[i].get("end_offset", float("inf")) else None


def coordinate(chapter, offset, size):
    pct, sid = round(100 * offset / max(1, size), 1), f"S{stratum(offset, size)}"
    if chapter is None:
        return {"progress_pct": pct, "stratum_id": sid, "label": f"正文 | 进度 {pct:.1f}% | 分位 {sid}"}
    return {"path": chapter["path"], "global_index": chapter["global_index"], "total_chapters": chapter["total_chapters"],
            "progress_pct": pct, "stratum_id": sid, "discourse_role": chapter["discourse_role"],
            "label": f"{' › '.join(chapter['path'])} | 第 {chapter['global_index']}/{chapter['total_chapters']} 章 | 进度 {pct:.1f}% | 分位 {sid}"}



def ensure_book_spine(db, document_id):
    """Populate the local navigation and dictionary rows on import or opening a book."""
    row = db.execute("SELECT text_hash,filename FROM source_documents WHERE document_id=?", (document_id,)).fetchone()
    if not row:
        return
    rows, nav, custom = _catalog(db, document_id)
    key = _hash(json.dumps([_VERSION, rows, nav, custom], ensure_ascii=False))
    if _table(db, "book_spines") and db.execute(
        "SELECT 1 FROM book_spines WHERE document_id=? AND snapshot_hash=? AND catalog_hash=?",
        (document_id, row[0], key),
    ).fetchone():
        return
    text = db.execute("SELECT normalized_text FROM source_documents WHERE document_id=?", (document_id,)).fetchone()
    if text:
        load_book_spine(db, SimpleNamespace(document_id=document_id, snapshot_hash=row[0], filename=row[1]), text[0])
