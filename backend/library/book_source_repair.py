"""书源本地格式修复与受控 AI 选择器修复模块（T24 / U20）。

在直接导入失败时提供两阶段修复：
1) 零网络、零模型调用的本机确定性修补（移除代码围栏/BOM/尾逗号、还原二次编码规则组、从显式 searchUrl 恢复标识型书源地址）；
2) 仅当用户显式发起「AI 修复并导入」、目标引擎配置与界面授权一致且失败字段旁存在有效选择器线索时，
   剥离 header/cookie 等私密字段后发起单次结构化转换，并强制拦截脚本与越界字段修改。
"""

import json
import re
import urllib.parse

if "BookSourceError" not in globals():
    from book_source_rules import (
        CORE_REQUIRED_RULE_FIELDS,
        MAX_IMPORT_SOURCES,
        BookSourceError,
        _inspect_rule_syntax,
        _parse_legado_url_spec,
        inspect_bundle,
        validate_source_definition,
        web_url,
    )

if "StructuredModel" not in globals():
    from engine_settings import (
        EngineError,
        MeteredModel,
        StructuredModel,
        resolve_task_profile,
    )


_BSR_RULE_GROUPS = ("ruleSearch", "ruleBookInfo", "ruleToc", "ruleContent", "ruleExplore")
_BSR_FIELD_TO_PLAN_KEY = {
    ("ruleSearch", "bookList"): "search_book_list",
    ("ruleSearch", "name"): "search_name",
    ("ruleSearch", "bookUrl"): "search_book_url",
    ("ruleBookInfo", "tocUrl"): "book_info_toc_url",
    ("ruleToc", "chapterList"): "toc_chapter_list",
    ("ruleToc", "chapterName"): "toc_chapter_name",
    ("ruleToc", "chapterUrl"): "toc_chapter_url",
    ("ruleContent", "content"): "content",
}
_BSR_FORBIDDEN_SCRIPT_RE = re.compile(
    r"(?:@js:|<js>|</js>|javascript:|java\.|book\.|source\.|cookie\.|cache\.|@get:|@put:)",
    re.IGNORECASE,
)


def _bsr_profile_fingerprint(profile):
    if not isinstance(profile, dict):
        return None
    return {
        "provider": profile.get("provider"),
        "model": profile.get("model"),
        "compat_base_url": profile.get("compat_base_url"),
    }


def book_source_repair_profile(db):
    """只读查询用于书源规则修复的目标模型配置，不发起任何网络或模型调用。"""
    try:
        resolved = resolve_task_profile(db, "primary")
    except EngineError as error:
        return {"profile": None, "error": str(error)}
    except Exception as error:
        return {"profile": None, "error": f"读取 AI 引擎配置失败：{error}"}
    if not resolved or not resolved.get("provider"):
        return {"profile": None, "error": "尚未配置可用的 AI 引擎。"}
    return {
        "profile": {
            "provider": resolved.get("provider"),
            "model": resolved.get("model"),
            "compat_base_url": resolved.get("compat_base_url"),
        },
        "error": None,
    }


def _bsr_parse_relaxed_json(raw_text):
    text = (raw_text or "").lstrip("\ufeff").strip()
    if not text:
        raise BookSourceError("请输入书源订阅链接或阅读书源 JSON。", "invalid")
    fenced = re.match(r"^```(?:json|JSON)?\s*\n?([\s\S]*?)\n?```\s*$", text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    cleaned = re.sub(r",\s*([}\]])", r"\1", text)
    try:
        return json.loads(cleaned)
    except ValueError as error:
        raise BookSourceError("订阅内容不是有效的 JSON 格式，请检查链接或文件内容。", "invalid") from error


def _bsr_is_script_url(value):
    s = str(value or "").strip().lower()
    return s.startswith(("@js:", "<js>", "javascript:", "data:")) or "<js>" in s or "@js:" in s


def _bsr_extract_origin_from_search_url(search_url):
    if not isinstance(search_url, str) or not search_url.strip() or _bsr_is_script_url(search_url):
        return None
    try:
        url_part, _opts = _parse_legado_url_spec(search_url)
    except BookSourceError:
        return None
    parts = urllib.parse.urlsplit(url_part.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        return None
    return f"{parts.scheme}://{parts.netloc}"


def _bsr_normalize_candidate(item):
    """纯本机格式修补：还原二次编码规则组，尝试从显式绝对 searchUrl 恢复标识型 bookSourceUrl。"""
    candidate = dict(item)
    for group in _BSR_RULE_GROUPS:
        val = candidate.get(group)
        if isinstance(val, str) and val.strip():
            try:
                parsed = json.loads(val)
                if isinstance(parsed, dict):
                    candidate[group] = parsed
            except ValueError:
                pass
        elif isinstance(val, dict):
            candidate[group] = dict(val)

    raw_url = candidate.get("bookSourceUrl")
    has_valid_base = False
    if isinstance(raw_url, str) and raw_url.strip():
        try:
            web_url(raw_url)
            has_valid_base = True
        except BookSourceError:
            has_valid_base = False

    if not has_valid_base:
        search_url = candidate.get("searchUrl")
        if _bsr_is_script_url(search_url):
            return candidate, "书源地址无效且 searchUrl 依赖阅读 App 脚本生成，无法静态解析站点地址。"
        origin = _bsr_extract_origin_from_search_url(search_url)
        if origin:
            candidate["bookSourceUrl"] = origin
        else:
            return candidate, "书源地址必须是有效的 HTTP(S) 链接且不得内嵌凭据。"
    return candidate, None


def _bsr_group_has_usable_clue(rules, exclude_fields):
    if not isinstance(rules, dict):
        return False
    for key, val in rules.items():
        if key in exclude_fields:
            continue
        if not isinstance(val, str) or not val.strip():
            continue
        if _BSR_FORBIDDEN_SCRIPT_RE.search(val):
            continue
        if _inspect_rule_syntax(val) is None:
            return True
    return False


def _bsr_collect_repairable_fields(candidate):
    """找出仅因选择器缺失或不兼容而失败、且所在规则组存在有效线索的可修复字段。"""
    if candidate.get("bookSourceType", 0) != 0:
        return None
    for req in ("bookSourceName", "bookSourceUrl", "searchUrl"):
        val = candidate.get(req)
        if not isinstance(val, str) or not val.strip():
            return None
    try:
        web_url(candidate["bookSourceUrl"])
        url_part, _opts = _parse_legado_url_spec(str(candidate["searchUrl"]))
        cleaned_search = re.sub(r"\{\{\s*(?:key|page)\s*\}\}", "", url_part)
        if _bsr_is_script_url(url_part) or "{{" in cleaned_search:
            return None
    except BookSourceError:
        return None

    allowed = {}
    for group, required_fields in (
        ("ruleSearch", ("bookList", "name", "bookUrl")),
        ("ruleBookInfo", ("tocUrl",)),
        ("ruleToc", ("chapterList", "chapterName", "chapterUrl")),
        ("ruleContent", ("content",)),
    ):
        rules = candidate.get(group)
        if group != "ruleBookInfo" and not isinstance(rules, dict):
            return None
        if not isinstance(rules, dict):
            continue
        bad_fields = []
        for field in required_fields:
            val = rules.get(field)
            is_missing = not isinstance(val, str) or not val.strip()
            if group == "ruleBookInfo" and is_missing:
                continue
            if is_missing or _inspect_rule_syntax(val) is not None:
                bad_fields.append(field)
        if not bad_fields:
            continue
        # 若整组没有任何可用的非脚本选择器线索，绝不向模型瞎猜规则
        if not _bsr_group_has_usable_clue(rules, set(bad_fields)):
            return None
        for field in bad_fields:
            plan_key = _BSR_FIELD_TO_PLAN_KEY.get((group, field))
            if plan_key:
                allowed[plan_key] = (group, field)
    return allowed if allowed else None


def _apply_repair_plan(candidate, plan, allowed_fields):
    """严格白名单应用模型返回的规则修复计划：忽略未授权字段，拦截任何脚本或非法语法。"""
    if not isinstance(candidate, dict) or not isinstance(plan, dict) or not isinstance(allowed_fields, dict):
        return False
    applied = False
    for plan_key, target in allowed_fields.items():
        if plan_key not in plan:
            continue
        proposed = plan.get(plan_key)
        if not isinstance(proposed, str):
            continue
        rule = proposed.strip()
        if not rule or len(rule) > 300:
            continue
        if _BSR_FORBIDDEN_SCRIPT_RE.search(rule):
            continue
        if _inspect_rule_syntax(rule) is not None:
            continue
        group, field = target
        if not isinstance(candidate.get(group), dict):
            candidate[group] = {}
        candidate[group][field] = rule
        applied = True
    return applied


def _bsr_sanitize_for_model(candidate, allowed_fields):
    """剥离 header/cookie/登录等所有私密字段，只向模型发送必要规则结构。"""
    safe_groups = {}
    for group in _BSR_RULE_GROUPS:
        val = candidate.get(group)
        if isinstance(val, dict):
            safe_groups[group] = {
                k: v for k, v in val.items()
                if isinstance(k, str) and isinstance(v, str) and len(v) <= 500
            }
    return {
        "bookSourceName": str(candidate.get("bookSourceName") or "")[:120],
        "searchUrl": str(candidate.get("searchUrl") or "")[:300],
        "targetFields": {k: f"{g}.{f}" for k, (g, f) in allowed_fields.items()},
        "rules": safe_groups,
    }


async def repair_book_sources(db, db_path, content, approved_profile=None):
    """先执行纯本机静态格式修复，仅对具备修复线索的不兼容规则执行单次受控 AI 转换，全部重新静态校验后入库。"""
    read_input = globals().get("read_book_source_input")
    store_import = globals().get("_store_book_source_import")
    if read_input is None or store_import is None:
        import book_sources as _bs
        read_input = _bs.read_book_source_input
        store_import = _bs._store_book_source_import

    raw_text = read_input(content, auto_repair=True)
    data = _bsr_parse_relaxed_json(raw_text)
    items = data if isinstance(data, list) else [data]
    if not items or len(items) > MAX_IMPORT_SOURCES:
        raise BookSourceError(f"每次可导入 1 至 {MAX_IMPORT_SOURCES} 条书源。", "invalid")
    if not isinstance(data, list) and (not isinstance(data, dict) or not data.get("bookSourceName")):
        raise BookSourceError("书源 JSON 缺少 bookSourceName，请确认是否为标准阅读书源文件。", "invalid")

    accepted = []
    rejected = []
    model_client = None
    model_checked = False
    model_block_reason = None

    for index, raw_item in enumerate(items, 1):
        name = str(raw_item.get("bookSourceName") or "未命名书源")[:120] if isinstance(raw_item, dict) else "无效条目"
        if not isinstance(raw_item, dict):
            rejected.append({"index": index, "name": name, "issues": ["书源条目必须是 JSON 对象"]})
            continue

        candidate, fatal_issue = _bsr_normalize_candidate(raw_item)
        if fatal_issue:
            rejected.append({"index": index, "name": name, "issues": [fatal_issue]})
            continue

        ok_list, bad_list = inspect_bundle([candidate])
        if ok_list:
            accepted.append(ok_list[0])
            continue

        base_issues = bad_list[0]["issues"] if bad_list else ["书源规则校验未通过。"]
        allowed_fields = _bsr_collect_repairable_fields(candidate)
        if not allowed_fields:
            rejected.append({"index": index, "name": name, "issues": base_issues})
            continue

        if not model_checked:
            model_checked = True
            current_info = book_source_repair_profile(db)
            current_profile = current_info.get("profile")
            if current_info.get("error") or not current_profile:
                model_block_reason = current_info.get("error") or "尚未配置可用的 AI 引擎。"
            elif approved_profile is not None:
                if _bsr_profile_fingerprint(approved_profile) != _bsr_profile_fingerprint(current_profile):
                    model_block_reason = "AI 引擎配置已变更，请刷新确认当前模型后再试。"
            if model_block_reason is None:
                try:
                    raw_model = StructuredModel(current_profile, timeout=60, max_response=8_000)
                    model_client = MeteredModel(raw_model, db_path, "book_source_repair")
                except Exception as error:
                    model_block_reason = f"初始化 AI 修复引擎失败：{error}"

        if model_block_reason or model_client is None:
            rejected.append({"index": index, "name": name, "issues": [*base_issues, model_block_reason or "AI 修复引擎不可用。"]})
            continue

        sanitized = _bsr_sanitize_for_model(candidate, allowed_fields)
        props = {
            key: {"type": "string", "description": f"转换后的合法静态选择器（对应 {grp}.{fld}，禁止 @js:/<js>/@get:）"}
            for key, (grp, fld) in allowed_fields.items()
        }
        schema = {
            "type": "object",
            "properties": props,
            "required": list(props),
            "additionalProperties": False,
        }
        prompt = (
            "你是 Legado 书源静态选择器转换器。请仅依据下方已脱敏的书源规则 JSON，"
            "将 targetFields 中不兼容或缺失的字段改写为纯静态 CSS/XPath/JSONPath/正则选择器（如 tag.class@text、a@href、div#id@html），"
            "严禁输出 @js:、<js>、@get: 或修改网址。\n\n"
            + json.dumps(sanitized, ensure_ascii=False)
        )
        try:
            plan = await model_client.request(prompt, schema)
        except Exception as error:
            rejected.append({"index": index, "name": name, "issues": [*base_issues, f"AI 修复请求失败：{error}"]})
            continue

        _apply_repair_plan(candidate, plan, allowed_fields)
        re_ok, re_bad = inspect_bundle([candidate])
        if re_ok:
            accepted.append(re_ok[0])
        else:
            rejected.append({
                "index": index,
                "name": name,
                "issues": re_bad[0]["issues"] if re_bad else base_issues,
            })

    return store_import(db, accepted, rejected, len(items))
