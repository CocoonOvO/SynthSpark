"""
任务板规则纯函数（时间换算、周期推算、完成校验判定）

只做无副作用的计算与判定，便于路由、调度器与单元测试共用。
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from uuid import UUID

UTC = timezone.utc

# 周期任务允许的最小单位与小时换算（最小总周期 1 小时）
UNIT_HOURS = {"hour": 1, "day": 24, "week": 168}


def to_aware_utc(value: datetime) -> datetime:
    """无时区按 UTC 解释，带时区换算为 UTC"""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def canonical_uuid(value: Any) -> Optional[str]:
    """尝试把值规范化为标准小写 UUID 文本；非法返回 None"""
    try:
        return str(UUID(str(value).strip()))
    except (ValueError, TypeError, AttributeError):
        return None


def is_valid_uuid(value: Any) -> bool:
    """是否为合法 UUID 文本"""
    return canonical_uuid(value) is not None


def periodic_period(interval: int, unit: str) -> timedelta:
    """周期长度 = interval × unit"""
    return timedelta(hours=int(interval) * UNIT_HOURS[unit])


def next_periodic_run(anchor: datetime, interval: int, unit: str, now: datetime) -> datetime:
    """
    以 run_at 为锚点，计算严格晚于 now 的首个周期点

    - 锚点在未来：直接返回锚点
    - 锚点不在未来：跳过所有已到/错过的周期点，返回 now 之后的下一个周期点
    """
    anchor_utc = to_aware_utc(anchor)
    now_utc = to_aware_utc(now)
    period = periodic_period(interval, unit)
    if anchor_utc > now_utc:
        return anchor_utc
    steps = (now_utc - anchor_utc) // period + 1
    return anchor_utc + steps * period


def _strip_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _unique_stripped(values: Iterable[Any]) -> List[str]:
    """去首尾空格、去空、去重并保持首次出现顺序"""
    result: List[str] = []
    seen: Set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        trimmed = value.strip()
        if trimmed and trimmed not in seen:
            seen.add(trimmed)
            result.append(trimmed)
    return result


def _normalize_requirement(raw: Any) -> Tuple[Optional[str], List[str]]:
    if not isinstance(raw, dict):
        return None, []
    title_value = raw.get("title")
    title = title_value.strip() if isinstance(title_value, str) and title_value.strip() else None
    tags = _unique_stripped(raw.get("tags") or [])
    return title, tags


def _describe_unmatched_requirement(
    req_index: int,
    title: Optional[str],
    effective_tags: List[str],
    eligible_posts: List[Dict[str, Any]],
    edge_indices: List[int],
) -> str:
    """生成带要求内容与未匹配原因的中文消息"""
    parts: List[str] = []
    if title is not None:
        parts.append(f"标题须与「{title}」完全一致")
    if effective_tags:
        parts.append(f"且包含标签 {effective_tags}")
    requirement_desc = "，".join(parts) if parts else "无标题/标签限制"

    if not eligible_posts:
        cause = "没有通过基础校验（存在、归属、状态）的有效提交文章可用于匹配"
    elif not edge_indices:
        if title is not None:
            title_matched = [post for post in eligible_posts if post["title"] == title]
            if not title_matched:
                cause = "没有提交文章标题与要求标题完全一致（去首尾空格、区分大小写）"
            else:
                min_missing = min(
                    ([tag for tag in effective_tags if tag not in post["tags"]] for post in title_matched),
                    key=len,
                )
                cause = f"标题匹配的文章缺少所需标签 {min_missing}"
        else:
            min_missing = min(
                ([tag for tag in effective_tags if tag not in post["tags"]] for post in eligible_posts),
                key=len,
            )
            cause = f"提交文章缺少所需标签 {min_missing}"
    else:
        cause = "满足该要求的文章已被其他单篇要求占用（每项单篇要求须由不同文章分别满足）"
    return f"第 {req_index + 1} 项单篇要求未被满足（{requirement_desc}）：{cause}"


def evaluate_task_completion(
    task: Dict[str, Any],
    post_ids: Sequence[str],
    posts_by_id: Dict[str, Dict[str, Any]],
    tags_by_post: Dict[str, List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """
    任务完成校验（严格口径），返回全部未满足原因（空列表表示通过）

    规则：
    - 数量：有限 0/正整数按原始提交列表长度判定；null 时至少 1 篇
    - 逐篇：存在、属于接取者、状态仅 draft/published（archived 拒绝）、
      满足全局分组与全局标签（标签按名称去空格精确比较）
    - 单篇要求：每项须由不同的合格文章分别满足（标题去空格完全一致 + 标签取并集）；
      按二分图最大匹配判定，对未匹配的每一项各给一条 REQUIREMENT_UNMATCHED
    """
    reasons: List[Dict[str, Any]] = []
    raw_ids = list(post_ids)
    raw_count = len(raw_ids)
    expected_count = task.get("target_post_count")

    if expected_count == 0:
        if raw_count != 0:
            reasons.append({
                "code": "COUNT_MISMATCH",
                "message": f"任务要求不提交任何文章（target_post_count=0），实际提交 {raw_count} 篇",
                "expected": 0,
                "actual": raw_count,
            })
    elif expected_count is None:
        if raw_count == 0:
            reasons.append({
                "code": "COUNT_MISMATCH",
                "message": "任务不限制文章数量时必须至少提交 1 篇文章，实际提交 0 篇",
                "expected": None,
                "actual": 0,
            })
    elif isinstance(expected_count, int) and expected_count > 0:
        if raw_count != expected_count:
            reasons.append({
                "code": "COUNT_MISMATCH",
                "message": f"任务要求提交 {expected_count} 篇文章，实际提交 {raw_count} 篇",
                "expected": expected_count,
                "actual": raw_count,
            })

    # 重复提交：按规范化 UUID 判重（非法 ID 按原文判重）
    seen_keys: Set[str] = set()
    unique_entries: List[Tuple[str, Optional[str]]] = []
    for raw_pid in raw_ids:
        pid_text = raw_pid if isinstance(raw_pid, str) else str(raw_pid)
        canonical = canonical_uuid(pid_text)
        dedupe_key = canonical if canonical is not None else pid_text.strip()
        if dedupe_key in seen_keys:
            reasons.append({
                "code": "DUPLICATE_POST_ID",
                "message": f"提交列表中存在重复的文章 ID：{pid_text}",
                "post_id": pid_text,
            })
            continue
        seen_keys.add(dedupe_key)
        unique_entries.append((pid_text, canonical))

    target_group_id = task.get("target_group_id")
    target_group_key = str(target_group_id).lower() if target_group_id else None
    target_tags = _unique_stripped(task.get("target_tags") or [])
    claimer_id = task.get("claimer_id")
    claimer_key = str(claimer_id).lower() if claimer_id else None

    # 通过基础校验（存在、归属、状态非 archived）的文章，可参与单篇要求匹配
    eligible_posts: List[Dict[str, Any]] = []

    for original_pid, canonical in unique_entries:
        post = posts_by_id.get(canonical) if canonical is not None else None
        if post is None:
            reasons.append({
                "code": "POST_NOT_FOUND",
                "message": f"提交的文章不存在：{original_pid}",
                "post_id": original_pid,
            })
            continue
        post_canonical = canonical or str(post.get("id"))
        post_author_key = str(post.get("author_id") or "").lower()
        owned = claimer_key is not None and post_author_key == claimer_key
        if not owned:
            reasons.append({
                "code": "POST_NOT_OWNED",
                "message": f"提交的文章不属于任务接取者：{original_pid}",
                "post_id": original_pid,
            })
        status_value = post.get("status")
        if status_value not in ("draft", "published"):
            reasons.append({
                "code": "POST_ARCHIVED",
                "message": f"提交的文章状态为 {status_value}，仅 draft/published 可用于完成任务：{original_pid}",
                "post_id": original_pid,
            })
        if target_group_key is not None:
            actual_group = post.get("group_id")
            if actual_group is None or str(actual_group).lower() != target_group_key:
                reasons.append({
                    "code": "GROUP_MISMATCH",
                    "message": f"提交文章的分组与任务指定分组不一致：{original_pid}",
                    "post_id": original_pid,
                })
        post_tags = _unique_stripped(
            item.get("name") for item in (tags_by_post.get(post_canonical) or []) if isinstance(item, dict)
        )
        post_tag_set = set(post_tags)
        missing_global = [tag for tag in target_tags if tag not in post_tag_set]
        if missing_global:
            reasons.append({
                "code": "MISSING_GLOBAL_TAG",
                "message": f"提交文章缺少公共标签：{', '.join(missing_global)}：{original_pid}",
                "post_id": original_pid,
                "missing_tags": missing_global,
            })
        if owned and status_value in ("draft", "published"):
            eligible_posts.append({
                "canonical": post_canonical,
                "title": _strip_text(post.get("title")),
                "tags": post_tag_set,
            })

    requirements = task.get("post_requirements") or []
    if requirements:
        normalized_reqs: List[Tuple[Optional[str], List[str]]] = []
        for raw_req in requirements:
            req_title, req_tags = _normalize_requirement(raw_req)
            effective_tags = list(dict.fromkeys(req_tags + target_tags))
            normalized_reqs.append((req_title, effective_tags))

        edges: List[List[int]] = []
        for req_title, effective_tags in normalized_reqs:
            matched_indices: List[int] = []
            for post_index, post_info in enumerate(eligible_posts):
                if req_title is not None and post_info["title"] != req_title:
                    continue
                if any(tag not in post_info["tags"] for tag in effective_tags):
                    continue
                matched_indices.append(post_index)
            edges.append(matched_indices)

        # 二分图最大匹配（Kuhn 算法）：每项要求须由不同文章分别满足
        match_post_to_req: Dict[int, int] = {}

        def _augment(req_index: int, visited: Set[int]) -> bool:
            for post_index in edges[req_index]:
                if post_index in visited:
                    continue
                visited.add(post_index)
                current_owner = match_post_to_req.get(post_index)
                if current_owner is None or _augment(current_owner, visited):
                    match_post_to_req[post_index] = req_index
                    return True
            return False

        for req_index in range(len(normalized_reqs)):
            _augment(req_index, set())
        matched_req_indices = set(match_post_to_req.values())

        for req_index, (req_title, effective_tags) in enumerate(normalized_reqs):
            if req_index in matched_req_indices:
                continue
            reasons.append({
                "code": "REQUIREMENT_UNMATCHED",
                "message": _describe_unmatched_requirement(
                    req_index, req_title, effective_tags, eligible_posts, edges[req_index]
                ),
                "requirement_index": req_index,
                "expected_title": req_title,
                "expected_tags": list(effective_tags),
            })

    return reasons
