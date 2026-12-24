"""
任务板规则纯函数与模型校验单元测试（不依赖数据库）

覆盖：
- 周期点推算（锚点在未来、恰好到点、跨多周期）
- 完成校验：数量 0/N/null、重复、不存在、归属、archived、分组、公共标签、
  标签并集、标题去空格精确/区分大小写、单篇要求不同文章分别满足（含贪心陷阱）、
  reasons 全面性（同篇文章多类违规均列出）与诊断消息
- 请求模型字段级校验（422 语义）与归一化（trim/去重/默认值）
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.models.task import (
    PostRequirement,
    TaskCompleteRequest,
    TaskCreate,
    TaskProgressUpdate,
    TaskScheduleCreate,
)
from app.utils.task_rules import evaluate_task_completion, next_periodic_run

UTC = timezone.utc


def _pid() -> str:
    return str(uuid4())


def _task(**overrides):
    task = {
        "id": str(uuid4()),
        "target_group_id": None,
        "target_tags": [],
        "target_post_count": 1,
        "post_requirements": [],
        "claimer_id": str(uuid4()),
    }
    task.update(overrides)
    return task


def _post(post_id: str, *, author_id: str, title: str = "文章", status: str = "draft", group_id=None):
    return {
        "id": post_id,
        "title": title,
        "author_id": author_id,
        "status": status,
        "group_id": group_id,
    }


def _tag_map(**pairs):
    return {
        post_id: [{"id": f"tag-{name}", "name": name} for name in names]
        for post_id, names in pairs.items()
    }


def _codes(reasons):
    return [reason["code"] for reason in reasons]


# ═══════════════ 周期推算 ═══════════════

def test_next_periodic_run_anchor_future_and_past():
    anchor = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    assert next_periodic_run(anchor, 1, "hour", anchor - timedelta(seconds=1)) == anchor
    assert next_periodic_run(anchor, 1, "hour", anchor) == anchor + timedelta(hours=1)
    assert next_periodic_run(anchor, 1, "hour", anchor + timedelta(minutes=30)) == anchor + timedelta(hours=1)
    assert next_periodic_run(anchor, 1, "hour", anchor + timedelta(hours=1)) == anchor + timedelta(hours=2)
    assert next_periodic_run(anchor, 1, "hour", anchor + timedelta(hours=5, minutes=30)) == anchor + timedelta(hours=6)
    assert next_periodic_run(anchor, 2, "day", anchor + timedelta(days=2)) == anchor + timedelta(days=4)
    assert next_periodic_run(anchor, 1, "week", anchor + timedelta(days=8)) == anchor + timedelta(days=14)


def test_next_periodic_run_naive_treated_as_utc():
    anchor = datetime(2026, 1, 1, 0, 0, 0)
    now = datetime(2026, 1, 1, 0, 30, 0)
    result = next_periodic_run(anchor, 1, "hour", now)
    assert result == datetime(2026, 1, 1, 1, 0, 0, tzinfo=UTC)


# ═══════════════ 完成校验：数量规则 ═══════════════

def test_count_mismatch_finite_positive():
    claimer = "u-claimer"
    p1 = _pid()
    posts = {p1: _post(p1, author_id=claimer)}
    reasons = evaluate_task_completion(_task(target_post_count=2, claimer_id=claimer), [p1], posts, {})
    assert _codes(reasons) == ["COUNT_MISMATCH"]
    assert reasons[0]["expected"] == 2 and reasons[0]["actual"] == 1 and reasons[0]["message"]

    p2, p3 = _pid(), _pid()
    posts.update({p2: _post(p2, author_id=claimer), p3: _post(p3, author_id=claimer)})
    reasons = evaluate_task_completion(_task(target_post_count=2, claimer_id=claimer), [p1, p2, p3], posts, {})
    assert _codes(reasons) == ["COUNT_MISMATCH"]
    assert reasons[0]["expected"] == 2 and reasons[0]["actual"] == 3


def test_count_zero_rule():
    claimer = "u-claimer"
    task = _task(target_post_count=0, claimer_id=claimer)
    assert evaluate_task_completion(task, [], {}, {}) == []

    p1 = _pid()
    posts = {p1: _post(p1, author_id=claimer)}
    reasons = evaluate_task_completion(task, [p1], posts, {})
    assert _codes(reasons) == ["COUNT_MISMATCH"]
    assert reasons[0]["expected"] == 0 and reasons[0]["actual"] == 1


def test_count_unlimited_rule():
    claimer = "u-claimer"
    task = _task(target_post_count=None, claimer_id=claimer)
    reasons = evaluate_task_completion(task, [], {}, {})
    assert _codes(reasons) == ["COUNT_MISMATCH"]
    assert reasons[0]["expected"] is None and reasons[0]["actual"] == 0

    p1 = _pid()
    posts = {p1: _post(p1, author_id=claimer)}
    assert evaluate_task_completion(task, [p1], posts, {}) == []


# ═══════════════ 完成校验：重复/不存在 ═══════════════

def test_duplicate_submitted_ids():
    claimer = "u-claimer"
    p1 = _pid()
    posts = {p1: _post(p1, author_id=claimer)}
    task = _task(target_post_count=2, claimer_id=claimer)
    reasons = evaluate_task_completion(task, [p1, p1], posts, {})
    assert _codes(reasons) == ["DUPLICATE_POST_ID"]
    assert reasons[0]["post_id"] == p1

    # 大小写不同的同一 UUID 也视为重复
    reasons_upper = evaluate_task_completion(task, [p1, p1.upper()], posts, {})
    assert _codes(reasons_upper) == ["DUPLICATE_POST_ID"]


def test_post_not_found_including_invalid_uuid():
    claimer = "u-claimer"
    missing = _pid()
    task = _task(target_post_count=2, claimer_id=claimer)
    reasons = evaluate_task_completion(task, [missing, "not-a-uuid"], {}, {})
    assert _codes(reasons) == ["POST_NOT_FOUND", "POST_NOT_FOUND"]
    assert [r["post_id"] for r in reasons] == [missing, "not-a-uuid"]


# ═══════════════ 完成校验：逐篇与全面性 ═══════════════

def test_comprehensive_reasons_for_single_bad_post():
    claimer = "u-claimer"
    other = "u-other"
    group_id = str(uuid4())
    p1 = _pid()
    posts = {p1: _post(p1, author_id=other, title="A", status="draft", group_id=None)}
    task = _task(
        target_group_id=group_id,
        target_tags=["公共", " 公共 "],
        target_post_count=1,
        post_requirements=[{"title": "A", "tags": []}, {"title": "B", "tags": []}],
        claimer_id=claimer,
    )
    reasons = evaluate_task_completion(task, [p1], posts, {})
    codes = _codes(reasons)
    assert codes == [
        "POST_NOT_OWNED",
        "GROUP_MISMATCH",
        "MISSING_GLOBAL_TAG",
        "REQUIREMENT_UNMATCHED",
        "REQUIREMENT_UNMATCHED",
    ]
    missing = [r for r in reasons if r["code"] == "MISSING_GLOBAL_TAG"][0]
    assert missing["post_id"] == p1 and missing["missing_tags"] == ["公共"]
    unmatched = [r for r in reasons if r["code"] == "REQUIREMENT_UNMATCHED"]
    assert [r["requirement_index"] for r in unmatched] == [0, 1]


def test_archived_post_rejected_and_excluded_from_matching():
    claimer = "u-claimer"
    p1 = _pid()
    posts = {p1: _post(p1, author_id=claimer, title="A", status="archived")}
    task = _task(target_post_count=1, post_requirements=[{"title": "A"}], claimer_id=claimer)
    reasons = evaluate_task_completion(task, [p1], posts, {})
    assert _codes(reasons) == ["POST_ARCHIVED", "REQUIREMENT_UNMATCHED"]


def test_group_mismatch_is_independent_of_requirement_matching():
    claimer = "u-claimer"
    target_group = str(uuid4())
    other_group = str(uuid4())
    p1 = _pid()
    posts = {p1: _post(p1, author_id=claimer, title="A", status="published", group_id=other_group)}
    task = _task(
        target_group_id=target_group,
        target_post_count=1,
        post_requirements=[{"title": "A", "tags": ["甲"]}],
        claimer_id=claimer,
    )
    tags = {p1: [{"id": "t1", "name": "甲"}]}
    reasons = evaluate_task_completion(task, [p1], posts, tags)
    assert _codes(reasons) == ["GROUP_MISMATCH"]


def test_global_tags_union_with_requirement_tags():
    claimer = "u-claimer"
    p1 = _pid()
    task = _task(
        target_tags=[" 公共 "],
        target_post_count=1,
        post_requirements=[{"tags": [" 甲 "]}],
        claimer_id=claimer,
    )
    # 只有要求标签、缺公共标签：公共标签与并集要求均不满足
    posts1 = {p1: _post(p1, author_id=claimer, title="任意")}
    reasons1 = evaluate_task_completion(task, [p1], posts1, {p1: [{"id": "t1", "name": "甲"}]})
    assert _codes(reasons1) == ["MISSING_GLOBAL_TAG", "REQUIREMENT_UNMATCHED"]
    assert reasons1[0]["missing_tags"] == ["公共"]
    assert reasons1[1]["expected_tags"] == ["甲", "公共"]

    # 只有公共标签、缺要求标签
    reasons2 = evaluate_task_completion(task, [p1], posts1, {p1: [{"id": "t2", "name": "公共"}]})
    assert _codes(reasons2) == ["REQUIREMENT_UNMATCHED"]
    assert reasons2[0]["expected_tags"] == ["甲", "公共"]

    # 并集齐全
    tags_ok = {p1: [{"id": "t1", "name": "甲"}, {"id": "t2", "name": " 公共 "}]}
    assert evaluate_task_completion(task, [p1], posts1, tags_ok) == []


def test_tag_comparison_strips_and_is_case_sensitive():
    claimer = "u-claimer"
    p1 = _pid()
    posts = {p1: _post(p1, author_id=claimer)}
    task = _task(target_tags=["Tag"], target_post_count=1, claimer_id=claimer)
    reasons = evaluate_task_completion(task, [p1], posts, {p1: [{"id": "t1", "name": "tag"}]})
    assert _codes(reasons) == ["MISSING_GLOBAL_TAG"]
    assert reasons[0]["missing_tags"] == ["Tag"]

    ok_task = _task(target_tags=["Tag"], target_post_count=1, claimer_id=claimer)
    assert evaluate_task_completion(ok_task, [p1], posts, {p1: [{"id": "t1", "name": " Tag "}]}) == []


def test_requirement_title_trim_exact_and_unspecified():
    claimer = "u-claimer"
    p1 = _pid()
    posts = {p1: _post(p1, author_id=claimer, title=" 报告 ")}
    task = _task(
        target_post_count=1,
        post_requirements=[{"title": "报告"}],
        claimer_id=claimer,
    )
    assert evaluate_task_completion(task, [p1], posts, {}) == []

    # 区分大小写、不是包含匹配
    task_case = _task(target_post_count=1, post_requirements=[{"title": "Report"}], claimer_id=claimer)
    posts_case = {p1: _post(p1, author_id=claimer, title="report")}
    reasons = evaluate_task_completion(task_case, [p1], posts_case, {})
    assert _codes(reasons) == ["REQUIREMENT_UNMATCHED"]
    assert reasons[0]["expected_title"] == "Report"
    assert reasons[0]["requirement_index"] == 0
    assert "Report" in reasons[0]["message"]

    posts_contains = {p1: _post(p1, author_id=claimer, title="Report 2026")}
    reasons2 = evaluate_task_completion(task_case, [p1], posts_contains, {})
    assert _codes(reasons2) == ["REQUIREMENT_UNMATCHED"]

    # 未指定标题：不校验标题，只看标签
    task_no_title = _task(target_post_count=1, post_requirements=[{"tags": ["x"]}], claimer_id=claimer)
    posts_any = {p1: _post(p1, author_id=claimer, title="随便什么标题")}
    assert evaluate_task_completion(task_no_title, [p1], posts_any, {p1: [{"id": "t", "name": "x"}]}) == []
    reasons3 = evaluate_task_completion(task_no_title, [p1], posts_any, {})
    assert _codes(reasons3) == ["REQUIREMENT_UNMATCHED"]
    assert reasons3[0]["expected_title"] is None and reasons3[0]["expected_tags"] == ["x"]


def test_requirements_need_distinct_posts():
    claimer = "u-claimer"
    p1 = _pid()
    posts = {p1: _post(p1, author_id=claimer, title="A")}
    task = _task(
        target_post_count=2,
        post_requirements=[{"title": "A"}, {"title": "A"}],
        claimer_id=claimer,
    )
    # 数量不匹配时仍判定单篇要求：单一合格文章只能满足一项
    reasons = evaluate_task_completion(task, [p1], posts, {})
    assert _codes(reasons) == ["COUNT_MISMATCH", "REQUIREMENT_UNMATCHED"]
    unmatched = [r for r in reasons if r["code"] == "REQUIREMENT_UNMATCHED"]
    assert [r["requirement_index"] for r in unmatched] == [1]
    assert "占用" in unmatched[0]["message"]

    p2 = _pid()
    posts[p2] = _post(p2, author_id=claimer, title="A")
    assert evaluate_task_completion(task, [p1, p2], posts, {}) == []


def test_bipartite_matching_beats_greedy_assignment():
    claimer = "u-claimer"
    p1, p2 = _pid(), _pid()
    posts = {
        p1: _post(p1, author_id=claimer, title="A"),
        p2: _post(p2, author_id=claimer, title="B"),
    }
    tags = {
        p1: [{"id": "t1", "name": "x"}, {"id": "t2", "name": "y"}],
        p2: [{"id": "t3", "name": "x"}],
    }
    # req0 可由 P1/P2 满足（只要 x）；req1 只能由 P1 满足（x + y）
    task = _task(
        target_post_count=2,
        post_requirements=[{"tags": ["x"]}, {"tags": ["x", "y"]}],
        claimer_id=claimer,
    )
    assert evaluate_task_completion(task, [p1, p2], posts, tags) == []


def test_two_requirements_two_posts_with_tags():
    claimer = "u-claimer"
    p1, p2 = _pid(), _pid()
    posts = {
        p1: _post(p1, author_id=claimer, title="首篇"),
        p2: _post(p2, author_id=claimer, title="次篇"),
    }
    tags = {
        p1: [{"id": "t1", "name": "甲"}],
        p2: [{"id": "t2", "name": "乙"}],
    }
    task = _task(
        target_post_count=2,
        post_requirements=[{"title": "首篇", "tags": ["甲"]}, {"title": "次篇", "tags": ["乙"]}],
        claimer_id=claimer,
    )
    assert evaluate_task_completion(task, [p1, p2], posts, tags) == []
    # 顺序无关
    assert evaluate_task_completion(task, [p2, p1], posts, tags) == []


def test_requirement_unmatched_diagnostic_messages():
    claimer = "u-claimer"
    p1 = _pid()
    posts = {p1: _post(p1, author_id=claimer, title="A")}
    # 标题匹配但缺标签
    task_tag = _task(
        target_post_count=1, post_requirements=[{"title": "A", "tags": ["甲"]}], claimer_id=claimer
    )
    reasons = evaluate_task_completion(task_tag, [p1], posts, {})
    assert _codes(reasons) == ["REQUIREMENT_UNMATCHED"]
    assert "缺少所需标签" in reasons[0]["message"] and "甲" in reasons[0]["message"]
    # 标题不匹配
    task_title = _task(target_post_count=1, post_requirements=[{"title": "B"}], claimer_id=claimer)
    reasons2 = evaluate_task_completion(task_title, [p1], posts, {})
    assert "标题" in reasons2[0]["message"] and "B" in reasons2[0]["message"]
    # 没有合格文章可用
    task_empty = _task(target_post_count=1, post_requirements=[{"title": "A"}], claimer_id=claimer)
    reasons3 = evaluate_task_completion(task_empty, [], {}, {})
    assert _codes(reasons3) == ["COUNT_MISMATCH", "REQUIREMENT_UNMATCHED"]
    assert "基础校验" in reasons3[1]["message"]


# ═══════════════ 请求模型字段级校验（422） ═══════════════

def test_task_create_defaults_and_normalization():
    payload = TaskCreate(title="  任务  ", description=" 描述 ", target_tags=[" 甲 ", "甲", "乙"])
    assert payload.title == "任务"
    assert payload.description == " 描述 "
    assert payload.target_post_count == 1
    assert payload.target_tags == ["甲", "乙"]
    assert payload.post_requirements == []
    assert payload.allowed_user_ids == []
    assert TaskCreate(title="T", description="D", target_post_count=None).target_post_count is None
    assert TaskCreate(title="T", description="D", target_post_count=0).target_post_count == 0


def test_post_requirement_normalization():
    req = PostRequirement(title="  ", tags=[" 甲 ", "甲", "乙"])
    assert req.title is None and req.tags == ["甲", "乙"]
    req2 = PostRequirement(title=" 标题 ", tags=[])
    assert req2.title == "标题" and req2.tags == []


@pytest.mark.parametrize(
    "payload",
    [
        {"title": "", "description": "D"},
        {"title": "   ", "description": "D"},
        {"title": "T", "description": ""},
        {"title": "T", "description": "   "},
        {"title": "T", "description": "D", "target_group_id": "not-a-uuid"},
        {"title": "T", "description": "D", "target_tags": "not-a-list"},
        {"title": "T", "description": "D", "target_tags": ["", "a"]},
        {"title": "T", "description": "D", "target_tags": ["a" * 51]},
        {"title": "T", "description": "D", "target_tags": [f"t{i}" for i in range(51)]},
        {"title": "T", "description": "D", "post_requirements": None},
        {"title": "T", "description": "D", "post_requirements": [{}]},
        {"title": "T", "description": "D", "post_requirements": [{"title": "  ", "tags": []}]},
        {"title": "T", "description": "D", "post_requirements": [{"title": "a", "tags": ["x" * 51]}]},
        {"title": "T", "description": "D", "post_requirements": [{"title": "a", "tags": [f"t{i}" for i in range(21)]}]},
        {"title": "T", "description": "D", "post_requirements": [{"title": "a" * 201}]},
        {"title": "T", "description": "D", "post_requirements": [{"title": "a"}] * 51},
        {"title": "T", "description": "D", "target_post_count": -1},
        {"title": "T", "description": "D", "target_post_count": 10001},
        {"title": "T", "description": "D", "allowed_user_ids": ["bad"]},
        {"title": "T", "description": "D", "allowed_user_ids": [str(uuid4()) for _ in range(101)]},
        {"title": "T", "description": "D", "allowed_user_ids": None},
    ],
)
def test_task_create_field_validation_rejects(payload):
    with pytest.raises(ValidationError):
        TaskCreate(**payload)


def test_task_progress_and_complete_request_validation():
    assert TaskProgressUpdate(progress="").progress == ""
    assert TaskProgressUpdate(progress="x" * 2000).progress == "x" * 2000
    with pytest.raises(ValidationError):
        TaskProgressUpdate(progress="x" * 2001)
    with pytest.raises(ValidationError):
        TaskProgressUpdate(progress=None)
    with pytest.raises(ValidationError):
        TaskProgressUpdate()
    assert TaskCompleteRequest(post_ids=[]).post_ids == []
    with pytest.raises(ValidationError):
        TaskCompleteRequest()


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "bad", "title": "T", "description": "D", "run_at": "2026-12-25T00:00:00Z"},
        {"kind": "once", "title": "T", "description": "D"},
        {"kind": "once", "title": "T", "description": "D", "run_at": "not-a-date"},
        {"kind": "periodic", "title": "T", "description": "D", "run_at": "2026-12-25T00:00:00Z", "interval": 0, "unit": "hour"},
        {"kind": "periodic", "title": "T", "description": "D", "run_at": "2026-12-25T00:00:00Z", "interval": 10001, "unit": "hour"},
        {"kind": "periodic", "title": "T", "description": "D", "run_at": "2026-12-25T00:00:00Z", "interval": 1, "unit": "minute"},
        {"kind": "once", "title": "T", "description": "D", "run_at": "2026-12-25T00:00:00Z", "unique": "maybe"},
    ],
)
def test_schedule_create_field_validation_rejects(payload):
    with pytest.raises(ValidationError):
        TaskScheduleCreate(**payload)


def test_schedule_create_defaults():
    payload = TaskScheduleCreate(
        kind="periodic",
        title="  周期  ",
        description="描述",
        run_at="2026-12-25T00:00:00+08:00",
        interval=2,
        unit="day",
    )
    assert payload.title == "周期"
    assert payload.target_post_count == 1
    assert payload.target_tags == []
    assert payload.post_requirements == []
    assert payload.allowed_user_ids == []
    assert payload.unique is False and payload.enabled is True


def test_quantity_zero_and_boundaries_for_task_and_schedule_models():
    """文章数量回归：默认 1、允许 0–10000/null，越界 422（模板由服务层校验 0 时要求为空）"""
    assert TaskCreate(title="T", description="D", target_post_count=0).target_post_count == 0
    assert TaskCreate(title="T", description="D", target_post_count=10000).target_post_count == 10000
    assert TaskCreate(title="T", description="D", target_post_count=None).target_post_count is None
    zero_schedule = TaskScheduleCreate(
        kind="once",
        title="T",
        description="D",
        run_at="2026-12-25T00:00:00Z",
        target_post_count=0,
    )
    assert zero_schedule.target_post_count == 0
    max_schedule = TaskScheduleCreate(
        kind="periodic",
        title="T",
        description="D",
        run_at="2026-12-25T00:00:00Z",
        interval=1,
        unit="hour",
        target_post_count=10000,
    )
    assert max_schedule.target_post_count == 10000
    null_schedule = TaskScheduleCreate(
        kind="once",
        title="T",
        description="D",
        run_at="2026-12-25T00:00:00Z",
        target_post_count=None,
    )
    assert null_schedule.target_post_count is None
    for bad_count in (-1, 10001):
        with pytest.raises(ValidationError):
            TaskCreate(title="T", description="D", target_post_count=bad_count)
        with pytest.raises(ValidationError):
            TaskScheduleCreate(
                kind="once",
                title="T",
                description="D",
                run_at="2026-12-25T00:00:00Z",
                target_post_count=bad_count,
            )
