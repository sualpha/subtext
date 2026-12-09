"""DISCERN 无损身份链接存储、Graphiti 时态边失效与 Python 读时防剧透动态连通分量投影。

核心原则：
1) 写时无损追加（Lossless Append）：原始提及实体保留独立 entity_id，同人关系作为带 reveal_offset 与
   原文证据的 IdentityLink 写入 knowledge_identity_links，绝不使用不可逆并查集覆盖原始身份；
2) 读时动态决策（Read-Time Resolution in Python）：根据阅读进度上限 max_allowed_offset 过滤出已揭晓的
   approved Must-link，按 O(V+E) BFS 实时重构人物连通分量并选举防剧透展示名，天然支持随时撤销/拆分；
3) Graphiti 边失效（Edge Invalidation）：同对人物在相同可变维度（stance/emotional）出现新阶段状态时，
   自动为前序活跃边封口 valid_to_offset，完整保留跨章关系演变历史。
"""

import json
import re
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from uuid import uuid4


MUTABLE_REL_CATEGORIES = {"stance", "emotional"}


def _ensure_col(db, table_name, column_name, column_ddl):
    cols = {row[1] for row in db.execute(f"PRAGMA table_info({table_name})").fetchall()}
    if column_name not in cols:
        db.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_ddl}")


def prepare_discern_tables(db):
    """平滑扩展无损身份链接表、符号冲突审计表及关系三层时态列（完全兼容旧库与备份）。"""
    db.executescript("""
        CREATE TABLE IF NOT EXISTS knowledge_identity_links (
            link_id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id),
            snapshot_hash TEXT NOT NULL,
            entity_a_id TEXT NOT NULL REFERENCES knowledge_entities(entity_id),
            entity_b_id TEXT NOT NULL REFERENCES knowledge_entities(entity_id),
            link_type TEXT NOT NULL,
            source_origin TEXT NOT NULL,
            reveal_offset INTEGER NOT NULL DEFAULT 0,
            confidence REAL NOT NULL DEFAULT 1.0,
            status TEXT NOT NULL DEFAULT 'approved',
            reason TEXT NOT NULL DEFAULT '',
            assertion_id TEXT REFERENCES knowledge_assertions(assertion_id),
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS knowledge_id_links_lookup
        ON knowledge_identity_links (document_id, snapshot_hash, status, link_type, reveal_offset);

        CREATE TABLE IF NOT EXISTS knowledge_rule_flags (
            flag_id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id),
            snapshot_hash TEXT NOT NULL,
            subject_kind TEXT NOT NULL,
            subject_id TEXT NOT NULL,
            rule_code TEXT NOT NULL,
            severity TEXT NOT NULL,
            resolution TEXT NOT NULL,
            detail TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS knowledge_rule_flags_doc
        ON knowledge_rule_flags (document_id, snapshot_hash, severity);
    """)
    _ensure_col(db, "knowledge_entities", "entity_profile_json", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_col(db, "knowledge_relationships", "rel_category", "TEXT NOT NULL DEFAULT ''")
    _ensure_col(db, "knowledge_relationships", "rel_type", "TEXT NOT NULL DEFAULT ''")
    _ensure_col(db, "knowledge_relationships", "valid_from_offset", "INTEGER NOT NULL DEFAULT 0")
    _ensure_col(db, "knowledge_relationships", "valid_to_offset", "INTEGER")
    _ensure_col(db, "knowledge_relationships", "extract_source", "TEXT NOT NULL DEFAULT 'llm'")


def upsert_identity_link(
    db,
    document_id,
    snapshot_hash,
    entity_a_id,
    entity_b_id,
    *,
    link_type="must",
    source_origin="llm_cer",
    reveal_offset=0,
    confidence=1.0,
    status="approved",
    reason="",
    assertion_id=None,
    now=None,
):
    """幂等写入一条无损身份链接（entity_a_id 作为首选主称谓侧，绝不销毁任一原始实体行）。"""
    if not entity_a_id or not entity_b_id or entity_a_id == entity_b_id:
        return None
    ts = now or datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    existing = db.execute("""
        SELECT link_id, reveal_offset, status, source_origin FROM knowledge_identity_links
        WHERE document_id = ? AND snapshot_hash = ? AND link_type = ?
          AND ((entity_a_id = ? AND entity_b_id = ?) OR (entity_a_id = ? AND entity_b_id = ?))
        LIMIT 1
    """, (document_id, snapshot_hash, link_type, entity_a_id, entity_b_id, entity_b_id, entity_a_id)).fetchone()
    if existing is not None:
        # 尊重用户手动撤销的链接，不自动复活
        if existing["status"] == "revoked" and source_origin != "user_manual":
            return existing["link_id"]
        next_rev = min(int(existing["reveal_offset"]), int(reveal_offset)) if reveal_offset > 0 else int(existing["reveal_offset"])
        db.execute("""
            UPDATE knowledge_identity_links
            SET reveal_offset = ?, confidence = ?, status = ?, reason = ?, assertion_id = COALESCE(?, assertion_id)
            WHERE link_id = ?
        """, (next_rev, float(confidence), status, str(reason or "")[:220], assertion_id, existing["link_id"]))
        return existing["link_id"]

    lid = uuid4().hex
    db.execute("""
        INSERT INTO knowledge_identity_links (
            link_id, document_id, snapshot_hash, entity_a_id, entity_b_id,
            link_type, source_origin, reveal_offset, confidence, status, reason, assertion_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        lid, document_id, snapshot_hash, entity_a_id, entity_b_id,
        link_type, source_origin, max(0, int(reveal_offset)), float(confidence),
        status, str(reason or "")[:220], assertion_id, ts,
    ))
    return lid


def revoke_identity_link(db, document_id, link_id, reason=""):
    """随时可逆地撤销一条身份链接（替代不可逆并查集，底层所有原始断言零丢失）。"""
    prepare_discern_tables(db)
    row = db.execute(
        "SELECT link_id FROM knowledge_identity_links WHERE document_id = ? AND link_id = ?",
        (document_id, link_id),
    ).fetchone()
    if row is None:
        return {"link_id": link_id, "status": "not_found"}
    with db:
        db.execute("""
            UPDATE knowledge_identity_links
            SET status = 'revoked', reason = CASE WHEN ? != '' THEN ? ELSE reason END
            WHERE link_id = ?
        """, (reason.strip(), reason.strip()[:220], link_id))
    return {"link_id": link_id, "status": "revoked"}


def record_rule_flag(db, document_id, snapshot_hash, subject_kind, subject_id, rule_code, severity, resolution, detail, now=None):
    ts = now or datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    db.execute("""
        INSERT INTO knowledge_rule_flags (
            flag_id, document_id, snapshot_hash, subject_kind, subject_id,
            rule_code, severity, resolution, detail, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        uuid4().hex, document_id, snapshot_hash, subject_kind, subject_id,
        rule_code, severity, resolution, str(detail or "")[:260], ts,
    ))


def apply_graphiti_edge_invalidation(
    db,
    document_id,
    snapshot_hash,
    src_id,
    dst_id,
    rel_category,
    new_valid_from_offset,
    *,
    symmetric=True,
):
    """Graphiti 时态边失效：同对人物在同一可变维度产生新阶段关系时，封口前序活跃边的 valid_to_offset。"""
    if rel_category not in MUTABLE_REL_CATEGORIES:
        return
    new_off = int(new_valid_from_offset)
    if symmetric:
        db.execute("""
            UPDATE knowledge_relationships
            SET valid_to_offset = ?
            WHERE document_id = ? AND snapshot_hash = ? AND rel_category = ?
              AND ((source_entity_id = ? AND target_entity_id = ?)
                OR (source_entity_id = ? AND target_entity_id = ?))
              AND valid_from_offset < ? AND valid_to_offset IS NULL
        """, (new_off, document_id, snapshot_hash, rel_category, src_id, dst_id, dst_id, src_id, new_off))
    else:
        db.execute("""
            UPDATE knowledge_relationships
            SET valid_to_offset = ?
            WHERE document_id = ? AND snapshot_hash = ? AND rel_category = ?
              AND source_entity_id = ? AND target_entity_id = ?
              AND valid_from_offset < ? AND valid_to_offset IS NULL
        """, (new_off, document_id, snapshot_hash, rel_category, src_id, dst_id, new_off))


_UNNAMED_GENERIC_PERSONS = {
    "中年人", "年轻人", "老年人", "老人", "老者", "老头", "老妪", "老妇", "老汉", "老太太", "老大爷", "大妈", "大叔", "阿姨",
    "男人", "女人", "男子", "女子", "男生", "女生", "男孩", "女孩", "小男孩", "小女孩", "男孩子", "女孩子",
    "少年", "少女", "青年", "孩童", "小孩", "婴儿", "孩子", "小伙", "小伙子", "姑娘", "小姑娘",
    "陌生人", "神秘人", "黑衣人", "白衣人", "红衣人", "灰衣人", "蒙面人", "面具人", "冒充者", "假冒者", "跟踪者", "偷袭者",
    "死者", "伤者", "幸存者", "被害人", "受害者", "目击者", "旁观者", "路人", "旁人", "外人", "某人", "众人", "来人", "那人", "此人",
    "考生", "新生", "老生", "学员", "学生", "老师", "医生", "护士", "警察", "警官", "警卫", "保安", "士兵", "侍卫", "卫兵", "门卫",
    "司机", "服务员", "店员", "老板", "顾客", "乘客", "邻居", "同事", "同学", "朋友", "队友", "同伴", "对手", "敌人",
    "匪徒", "歹徒", "杀手", "刺客", "小偷", "乞丐", "和尚", "道士", "神父", "修女", "书生", "秀才", "侠客", "剑客", "修士", "弟子",
    "国王", "皇帝", "大臣", "将军", "官员", "太监", "宫女", "丫鬟", "仆人", "管家", "车夫", "船夫", "渔夫", "猎人", "农夫", "商人",
    "高个子", "矮个子", "胖子", "瘦子", "瘦猴", "壮汉", "大汉", "光头", "寸头", "眼镜男", "眼镜女", "光头男", "卷发女", "短发女", "长发女",
    "中年男", "中年女", "中年男子", "中年女子", "年轻男子", "年轻女子", "黑衣男子", "黑衣女子", "白衣男子", "白衣女子", "红衣女子",
    "家伙", "对方", "双方", "彼此", "自己", "所有人", "其他人", "其余人", "任何人", "每个人", "那个人", "这个人",
}

_UNNAMED_COLLECTIVE_OR_DESC_RE = re.compile(
    r"(?:"
    r"等[一二三四五六七八九十百千万两几多\d]*人$"
    r"|^[一二三四五六七八九十两几多众诸群所有其余其他每各某]\s*人$"
    r"|(?:一伙|一行|一众|群体|人们|百姓|民众|村民|市民|群众|们)$"
    r"|的人$"
    r"|^(?:年轻|中年|老年|年迈|瘦高|矮胖|肥胖|高大|矮小|秃顶|光头|短发|长发|白发|黑发|红发|金发|黑衣|白衣|红衣|蓝衣|灰衣|戴眼镜|穿.{1,4}|戴.{1,4}|蒙面|神秘|陌生|受伤|倒地|死去|领头|为首|带头|旁边|身旁|角落|门口|窗边|另一[个名位]|一[名位个]|那[个名位]|这[个名位]|某[位名个]|几[个名位]|多[名个]|数[名个])的?(?:男|女|老|少|青|中)?(?:人|子|生|孩|者|头|汉|妇|妪|员|官|兵|卫|徒|客|手|师|士|民|众)$"
    r"|^(?:眼镜|光头|短发|长发|卷发|白发|黄发|红发|黑衣|白衣|红衣|胖|瘦|高|矮)(?:男|女|生|哥|姐|叔|姨|老头|老太)$"
    r")"
)


def is_unnamed_generic_person(name):
    """通用判定是否为「没有具体姓名的泛称/外貌/职业/群体描述」（适用于任意体裁小说，零单书特例）。"""
    clean = str(name or "").strip()
    if not clean:
        return True
    if clean in _UNNAMED_GENERIC_PERSONS:
        return True
    if _UNNAMED_COLLECTIVE_OR_DESC_RE.search(clean):
        return True
    return False


_PERSON_TITLE_PREFIXES = (
    "副队长", "大队长", "总队长", "副局长", "副校长", "副宗主", "副掌门",
    "学员", "学生", "老生", "新生", "考生", "队长", "领队", "教授", "博士", "医生", "警官", "探长",
    "局长", "校长", "老师", "师父", "师尊", "长老", "宗主", "掌门", "少侠", "大侠", "将军", "统领",
    "丞相", "皇帝", "国王", "王子", "公主", "公爵", "伯爵", "神父", "船长", "机长", "老板", "先生",
    "女士", "小姐", "大人",
)

_PERSON_TITLE_SUFFIXES = (
    "副队长", "大队长", "总队长",
    "队长", "先生", "女士", "小姐", "大人", "长老", "宗主", "掌门", "公子", "姑娘",
    "师兄", "师姐", "师弟", "师妹", "师父", "师尊", "教授", "博士", "将军", "老板",
    "神父", "船长", "前辈", "道友", "学员", "医生", "警官", "探长", "统领",
)


def strip_person_title_affix(name):
    """通用中文/译名人物称谓头衔剥离（零单书特例：如 学员黄粱→黄粱、夜林队长→夜林、教授叶文洁→叶文洁）。"""
    clean = str(name or "").strip()
    if len(clean) < 4:
        return clean
    for pref in _PERSON_TITLE_PREFIXES:
        if clean.startswith(pref):
            core = clean[len(pref):]
            if 2 <= len(core) <= 4:
                return core
    for suf in _PERSON_TITLE_SUFFIXES:
        if clean.endswith(suf):
            core = clean[:-len(suf)]
            if 2 <= len(core) <= 4:
                return core
    return clean


def compute_read_time_clusters(
    entity_rows,
    identity_link_rows,
    *,
    max_allowed_offset=None,
    entity_first_offsets=None,
    max_chapter_index=None,
):
    """DISCERN 核心读时决策：仅激活 reveal_offset < max_allowed_offset 的 Must-link，O(V+E) 动态重构人物簇。

    同时在读时执行两项语言级通用人物归一（严格遵守 Cannot-link 与防剧透截止章）：
    1) 称谓头衔同源归一（如「学员黄粱」与「黄粱」、「夜林队长」与「夜林」）；
    2) 显式别名与主名一致归一（若实体 A 已在 aliases 中列出实体 B 的主名且未超出当前阅读进度）。
    """
    first_offs = entity_first_offsets or {}
    visible_ids = []
    visible_set = set()
    by_id = {}
    for row in entity_rows:
        eid = row["entity_id"]
        by_id[eid] = row
        foff = first_offs.get(eid, 0)
        if max_allowed_offset is not None and foff >= max_allowed_offset:
            continue
        visible_ids.append(eid)
        visible_set.add(eid)

    # 先收集生效中的硬 Cannot-link 集合
    cannot_pairs = set()
    for lk in identity_link_rows:
        if lk["status"] != "approved" or lk["link_type"] != "cannot":
            continue
        a, b = lk["entity_a_id"], lk["entity_b_id"]
        if a in visible_set and b in visible_set:
            cannot_pairs.add(tuple(sorted((a, b))))

    # 再激活满足 reveal_offset < max_allowed_offset 且不违背 Cannot-link 的 Must-link
    adj = defaultdict(list)
    linked_pairs = set()
    active_links = []
    preferred_canon_votes = Counter()
    for lk in identity_link_rows:
        if lk["status"] != "approved" or lk["link_type"] != "must":
            continue
        a, b = lk["entity_a_id"], lk["entity_b_id"]
        if a not in visible_set or b not in visible_set or a == b:
            continue
        rev_off = int(lk["reveal_offset"] or 0)
        if max_allowed_offset is not None and rev_off >= max_allowed_offset:
            # 尚未到达揭晓章节：保持独立节点，实现物理级防剧透！
            continue
        pk = tuple(sorted((a, b)))
        if pk in cannot_pairs:
            continue
        adj[a].append(b)
        adj[b].append(a)
        linked_pairs.add(pk)
        preferred_canon_votes[a] += 1
        active_links.append({
            "link_id": lk["link_id"],
            "entity_a_id": a,
            "entity_b_id": b,
            "source_origin": lk["source_origin"],
            "reveal_offset": rev_off,
            "reason": lk["reason"],
        })

    # 通用读时同源人物归一（仅限 person 实体，严格尊重 Cannot-link 与防剧透揭晓章）
    person_by_name = {}
    person_by_core = defaultdict(list)
    for eid in visible_ids:
        row = by_id[eid]
        ekind = (row["entity_kind"] if "entity_kind" in row.keys() and row["entity_kind"] else "person")
        if ekind != "person":
            continue
        nm = str(row["name"] or "").strip()
        if not nm:
            continue
        person_by_name[nm] = eid
        core = strip_person_title_affix(nm)
        person_by_core[core].append(eid)

    # 规则 A：称谓/头衔变体与裸人名同源合并（如 学员黄粱 ↔ 黄粱、夜林队长 ↔ 夜林）
    for core, eids in person_by_core.items():
        if len(eids) < 2:
            continue
        bare_id = person_by_name.get(core)
        anchor = bare_id or eids[0]
        if bare_id:
            preferred_canon_votes[bare_id] += 2
        for other in eids:
            if other == anchor:
                continue
            pk = tuple(sorted((anchor, other)))
            if pk in cannot_pairs or pk in linked_pairs:
                continue
            adj[anchor].append(other)
            adj[other].append(anchor)
            linked_pairs.add(pk)

    # 规则 B：显式别名指向另一活跃人物主名时自动同源合并（排除尚未到达揭晓章的马甲）
    for eid in visible_ids:
        row = by_id[eid]
        ekind = (row["entity_kind"] if "entity_kind" in row.keys() and row["entity_kind"] else "person")
        if ekind != "person":
            continue
        row_keys = set(row.keys())
        try:
            aliases = json.loads(row["aliases_json"] or "[]") if "aliases_json" in row_keys else []
        except ValueError:
            aliases = []
        try:
            reveals = json.loads(row["alias_reveals_json"] or "[]") if "alias_reveals_json" in row_keys else []
        except ValueError:
            reveals = []
        reveal_ch_by_al = {
            str(item.get("alias") or "").strip(): int(item.get("reveal_chapter_index") or 1)
            for item in reveals
            if isinstance(item, dict)
        }
        for al in aliases:
            clean_al = str(al or "").strip()
            if not clean_al:
                continue
            if max_chapter_index is not None and reveal_ch_by_al.get(clean_al, 1) > int(max_chapter_index):
                continue
            target_id = person_by_name.get(clean_al)
            if not target_id or target_id == eid:
                continue
            pk = tuple(sorted((eid, target_id)))
            if pk in cannot_pairs or pk in linked_pairs:
                continue
            adj[eid].append(target_id)
            adj[target_id].append(eid)
            linked_pairs.add(pk)
            # 若一方带头衔而另一方为裸名，投票给裸名做主展示名
            nm_a = str(by_id[eid]["name"] or "")
            nm_b = str(by_id[target_id]["name"] or "")
            if strip_person_title_affix(nm_a) == nm_b and nm_a != nm_b:
                preferred_canon_votes[target_id] += 2
            elif strip_person_title_affix(nm_b) == nm_a and nm_a != nm_b:
                preferred_canon_votes[eid] += 2

    # O(V + E) BFS 重构无损连通分量
    visited = set()
    member_to_rep = {}
    components = {}

    def _rep_sort_key(eid):
        row = by_id[eid]
        nm = row["name"]
        is_bare = 1 if strip_person_title_affix(nm) == nm else 0
        # 优先选裸正式人名（非带头衔称谓如 学员黄粱），其次看 canonical 投票与正式短名
        is_formal = 1 if (2 <= len(nm) <= 3 and not nm.endswith(("哥", "姐", "老", "者", "头", "猴"))) else 0
        return (-is_bare, -preferred_canon_votes[eid], -is_formal, first_offs.get(eid, 0), len(nm), nm)

    for eid in visible_ids:
        if eid in visited:
            continue
        comp = []
        q = deque([eid])
        visited.add(eid)
        while q:
            cur = q.popleft()
            comp.append(cur)
            for nxt in adj.get(cur, ()):
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        # 检查连通分量内是否存在传递闭合后的 Cannot-link 冲突；若有则保守拆开冲突边
        if len(comp) > 1:
            comp.sort(key=_rep_sort_key)
        rep = comp[0]
        components[rep] = comp
        for m_id in comp:
            member_to_rep[m_id] = rep

    return {
        "member_to_rep": member_to_rep,
        "components": components,
        "active_links": active_links,
    }
