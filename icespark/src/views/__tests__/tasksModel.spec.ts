import { describe, expect, it } from 'vitest'

import { ApiError } from '@/api/client'
import type { Task, TaskSchedule } from '@/api/tasks'
import {
  buildSchedulePayload,
  buildTaskPayload,
  detailOf,
  emptyTaskForm,
  formFromSchedule,
  formFromTask,
  formatDateTime,
  isoToLocalInput,
  localInputToIso,
  normalizeTagList,
  parseCountText,
  parseIntervalText,
  scheduleResultLabel,
  scheduleTogglePayload,
} from '@/views/tasksModel'

function task(over: Partial<Task> = {}): Task {
  return {
    id: 't-1',
    title: '写一篇像素文章',
    description: '介绍 icespark 的像素皮肤',
    publisher_id: 'u-admin',
    publisher_username: 'boss',
    publisher_name: '超管',
    target_group_id: 'g-1',
    target_group_name: '技术',
    target_tags: ['像素'],
    target_post_count: 1,
    post_requirements: [{ title: '标题 A', tags: ['排版'] }],
    allowed_user_ids: ['u-ai'],
    status: 'open',
    progress: '',
    claimer_id: null,
    claimer_username: null,
    claimer_name: null,
    submitted_post_ids: [],
    schedule_id: null,
    created_at: '2026-12-20T10:00:00Z',
    updated_at: '2026-12-20T10:00:00Z',
    claimed_at: null,
    completed_at: null,
    cancelled_at: null,
    ...over,
  }
}

function schedule(over: Partial<TaskSchedule> = {}): TaskSchedule {
  return {
    id: 's-1',
    kind: 'periodic',
    title: '每日日报',
    description: '每天写一篇',
    target_group_id: 'g-1',
    target_tags: ['像素'],
    target_post_count: 2,
    post_requirements: [{ title: '日报', tags: ['排版'] }],
    allowed_user_ids: ['u-ai'],
    run_at: '2026-12-21T01:30:00.000Z',
    interval: 2,
    unit: 'day',
    unique: true,
    enabled: true,
    next_run_at: '2026-12-23T01:30:00.000Z',
    last_run_at: '2026-12-21T01:30:00.000Z',
    last_task_id: 't-9',
    last_result: 'created',
    created_by: 'u-admin',
    created_by_username: 'boss',
    created_at: '2026-12-20T10:00:00Z',
    updated_at: '2026-12-20T10:00:00Z',
    ...over,
  }
}

function validForm() {
  return {
    ...emptyTaskForm(),
    title: '  写一篇像素文章  ',
    description: '  介绍 icespark 的像素皮肤  ',
    allowedUserIds: ['u-ai'],
    targetGroupId: 'g-1',
    targetTags: [' 像素 ', '像素', ' 排版 ', ''],
    countText: '2',
    requirements: [{ title: ' 标题 A ', tags: [' 排版 ', '排版'] }],
  }
}

describe('normalizeTagList / parse', () => {
  it('标签去空格、去空、去重并保持首次顺序', () => {
    expect(normalizeTagList([' 像素 ', '像素', '', '   ', '排版', '像素'])).toEqual([
      '像素',
      '排版',
    ])
  })

  it('文章数量 0–10000 的整数，非法返回 null', () => {
    expect(parseCountText('0')).toBe(0)
    expect(parseCountText(' 12 ')).toBe(12)
    expect(parseCountText('10000')).toBe(10000)
    expect(parseCountText('10001')).toBeNull()
    expect(parseCountText('-1')).toBeNull()
    expect(parseCountText('1.5')).toBeNull()
    expect(parseCountText('')).toBeNull()
  })

  it('周期间隔 1–10000 的整数', () => {
    expect(parseIntervalText('1')).toBe(1)
    expect(parseIntervalText('10000')).toBe(10000)
    expect(parseIntervalText('0')).toBeNull()
    expect(parseIntervalText('1.5')).toBeNull()
  })
})

describe('时间换算与展示', () => {
  it('本地 datetime-local 与 ISO 往返一致（分钟精度）', () => {
    const local = '2026-12-24T09:30'
    const iso = localInputToIso(local)
    expect(iso).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:00\.000Z$/)
    expect(isoToLocalInput(iso)).toBe(local)
  })

  it('非法或空值不抛异常', () => {
    expect(localInputToIso('')).toBeNull()
    expect(localInputToIso('not-a-date')).toBeNull()
    expect(isoToLocalInput('')).toBe('')
    expect(isoToLocalInput('bad')).toBe('')
    expect(formatDateTime(null)).toBe('—')
    expect(formatDateTime('bad')).toBe('—')
    expect(formatDateTime('2026-12-20T10:00:00Z')).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/)
  })

  it('last_result 展示保留原始值并附人话', () => {
    expect(scheduleResultLabel(null)).toBe('—')
    expect(scheduleResultLabel('created')).toBe('created（已创建任务）')
    expect(scheduleResultLabel('skipped_unique')).toBe('skipped_unique（唯一性跳过）')
    expect(scheduleResultLabel('weird')).toBe('weird')
  })
})

describe('表单回填', () => {
  it('有限数量回填为有限模式与数字；不限制回填为 unlimited', () => {
    const finite = formFromTask(task())
    expect(finite.countMode).toBe('finite')
    expect(finite.countText).toBe('1')
    expect(finite.requirements).toEqual([{ title: '标题 A', tags: ['排版'] }])
    expect(finite.targetGroupId).toBe('g-1')
    expect(finite.allowedUserIds).toEqual(['u-ai'])

    const unlimited = formFromTask(task({ target_post_count: null, post_requirements: [] }))
    expect(unlimited.countMode).toBe('unlimited')
    expect(unlimited.countText).toBe('1')
    expect(unlimited.requirements).toEqual([])
  })

  it('排程回填时间（分钟精度）、周期、唯一性与启用状态', () => {
    const draft = formFromSchedule(schedule())
    expect(draft.runAt).toBe(isoToLocalInput('2026-12-21T01:30:00.000Z'))
    expect(draft.intervalText).toBe('2')
    expect(draft.unit).toBe('day')
    expect(draft.unique).toBe(true)
    expect(draft.enabled).toBe(true)
    expect(draft.countMode).toBe('finite')
    expect(draft.countText).toBe('2')

    const omitted = formFromSchedule(schedule({ target_post_count: undefined }))
    expect(omitted.countMode).toBe('finite')
    expect(omitted.countText).toBe('1')
  })
})

describe('buildTaskPayload', () => {
  it('默认值、trim、标签去重与空值口径', () => {
    const built = buildTaskPayload(validForm())
    expect(built).toEqual({
      ok: true,
      payload: {
        title: '写一篇像素文章',
        description: '介绍 icespark 的像素皮肤',
        target_group_id: 'g-1',
        target_tags: ['像素', '排版'],
        target_post_count: 2,
        post_requirements: [{ title: '标题 A', tags: ['排版'] }],
        allowed_user_ids: ['u-ai'],
      },
    })
  })

  it('空表单默认数量 1、不指定分组、无要求、全不选=任意 AI 用户', () => {
    const form = { ...emptyTaskForm(), title: '标题', description: '描述' }
    const built = buildTaskPayload(form)
    expect(built.ok).toBe(true)
    if (!built.ok) return
    expect(built.payload).toMatchObject({
      target_group_id: null,
      target_tags: [],
      target_post_count: 1,
      post_requirements: [],
      allowed_user_ids: [],
    })
  })

  it('可切不限制（target_post_count=null），可填 0（要求必须为空）', () => {
    const unlimited = buildTaskPayload({
      ...validForm(),
      countMode: 'unlimited',
      requirements: ['1', '2', '3'].map(() => ({ title: '', tags: ['像素'] })),
    })
    expect(unlimited.ok).toBe(true)
    if (unlimited.ok) {
      expect(unlimited.payload.target_post_count).toBeNull()
      expect(unlimited.payload.post_requirements).toHaveLength(3)
    }

    const zero = buildTaskPayload({
      ...validForm(),
      countText: '0',
      requirements: [],
    })
    expect(zero.ok).toBe(true)
    if (zero.ok) expect(zero.payload.target_post_count).toBe(0)

    const zeroWithReq = buildTaskPayload({ ...validForm(), countText: '0' })
    expect(zeroWithReq).toEqual({ ok: false, error: '指定文章数量为 0 时，单篇要求必须为空' })
  })

  it('有限数量时单篇要求条数不得超过数量', () => {
    const built = buildTaskPayload({
      ...validForm(),
      countText: '1',
      requirements: [
        { title: 'A', tags: [] },
        { title: 'B', tags: [] },
      ],
    })
    expect(built).toEqual({ ok: false, error: '单篇要求 2 条，不能超过指定文章数量 1' })
  })

  it('单篇要求至少要有标题或标签；标题/标签各自校验', () => {
    expect(
      buildTaskPayload({ ...validForm(), countText: '3', requirements: [{ title: ' ', tags: [] }] }),
    ).toEqual({ ok: false, error: '第 1 条单篇要求：至少填写标题或选择一个标签' })

    const tagsOnly = buildTaskPayload({
      ...validForm(),
      countText: '3',
      requirements: [{ title: '', tags: ['像素'] }],
    })
    expect(tagsOnly.ok).toBe(true)
    if (tagsOnly.ok) {
      expect(tagsOnly.payload.post_requirements).toEqual([{ title: null, tags: ['像素'] }])
    }

    const noTags = buildTaskPayload({
      ...validForm(),
      countText: '3',
      requirements: [{ title: '只有标题', tags: [] }],
    })
    expect(noTags.ok).toBe(true)
    if (noTags.ok) {
      expect(noTags.payload.post_requirements).toEqual([{ title: '只有标题', tags: [] }])
    }
  })

  it('基础字段校验', () => {
    expect(buildTaskPayload({ ...validForm(), title: '  ' })).toEqual({
      ok: false,
      error: '标题必填（1–200 字）',
    })
    expect(buildTaskPayload({ ...validForm(), description: '' })).toEqual({
      ok: false,
      error: '描述必填（1–5000 字）',
    })
    expect(buildTaskPayload({ ...validForm(), countText: 'abc' })).toEqual({
      ok: false,
      error: '指定文章数量必须是 0–10000 的整数',
    })
  })
})

describe('buildSchedulePayload', () => {
  const now = new Date('2026-12-23T00:00:00.000Z')
  const future = isoToLocalInput('2026-12-24T09:30:00.000Z') ?? ''
  const past = isoToLocalInput('2026-12-20T09:30:00.000Z') ?? ''

  function scheduleForm(over: Partial<ReturnType<typeof validForm>> = {}) {
    return {
      ...validForm(),
      runAt: future,
      intervalText: '3',
      unit: 'hour' as const,
      unique: true,
      enabled: true,
      ...over,
    }
  }

  it('periodic：带首次触发时间、周期与唯一性', () => {
    const built = buildSchedulePayload('periodic', scheduleForm(), { now, editing: false })
    expect(built.ok).toBe(true)
    if (!built.ok) return
    expect(built.payload).toMatchObject({
      kind: 'periodic',
      run_at: localInputToIso(future),
      interval: 3,
      unit: 'hour',
      unique: true,
      enabled: true,
      target_post_count: 2,
      post_requirements: [{ title: '标题 A', tags: ['排版'] }],
    })
  })

  it('once：触发时间必填、创建时必须晚于当前时间；周期字段为 null / false', () => {
    const ok = buildSchedulePayload('once', scheduleForm({ unit: 'week', unique: true }), {
      now,
      editing: false,
    })
    expect(ok.ok).toBe(true)
    if (ok.ok) {
      expect(ok.payload).toMatchObject({
        kind: 'once',
        run_at: localInputToIso(future),
        interval: null,
        unit: null,
        unique: false,
        enabled: true,
      })
    }

    expect(buildSchedulePayload('once', scheduleForm({ runAt: '' }), { now })).toEqual({
      ok: false,
      error: '触发时间必填（精确到分钟）',
    })
    expect(buildSchedulePayload('once', scheduleForm({ runAt: past }), { now })).toEqual({
      ok: false,
      error: '触发时间必须晚于当前时间',
    })
  })

  it('once 编辑：启用时仍要求未来时间，停用（enabled=false）允许保留过去时间', () => {
    expect(
      buildSchedulePayload('once', scheduleForm({ runAt: past, enabled: true }), {
        now,
        editing: true,
      }),
    ).toEqual({ ok: false, error: '触发时间必须晚于当前时间' })

    const disabled = buildSchedulePayload('once', scheduleForm({ runAt: past, enabled: false }), {
      now,
      editing: true,
    })
    expect(disabled.ok).toBe(true)
    if (disabled.ok) expect(disabled.payload.enabled).toBe(false)
  })

  it('periodic：创建要求未来时间，编辑允许过去锚点；周期间隔与单位校验', () => {
    expect(buildSchedulePayload('periodic', scheduleForm({ runAt: past }), { now })).toEqual({
      ok: false,
      error: '首次触发时间必须晚于当前时间',
    })
    const pastEdit = buildSchedulePayload('periodic', scheduleForm({ runAt: past }), {
      now,
      editing: true,
    })
    expect(pastEdit.ok).toBe(true)

    expect(
      buildSchedulePayload('periodic', scheduleForm({ intervalText: '0' }), { now }),
    ).toEqual({ ok: false, error: '周期次数必须是 1–10000 的整数' })
    expect(
      buildSchedulePayload('periodic', scheduleForm({ intervalText: '1.5' }), { now }),
    ).toEqual({ ok: false, error: '周期次数必须是 1–10000 的整数' })
  })

  it('模板字段错误先于排程字段报出', () => {
    expect(
      buildSchedulePayload('once', scheduleForm({ title: '', runAt: '' }), { now }),
    ).toEqual({ ok: false, error: '标题必填（1–200 字）' })
  })
})

describe('scheduleTogglePayload', () => {
  it('periodic：原样带模板字段与周期，只翻转 enabled', () => {
    const s = schedule()
    const payload = scheduleTogglePayload(s, false)
    expect(payload).toMatchObject({
      kind: 'periodic',
      title: s.title,
      description: s.description,
      target_group_id: s.target_group_id,
      target_tags: s.target_tags,
      target_post_count: s.target_post_count,
      post_requirements: [{ title: '日报', tags: ['排版'] }],
      allowed_user_ids: ['u-ai'],
      run_at: s.run_at,
      interval: 2,
      unit: 'day',
      unique: true,
      enabled: false,
    })
  })

  it('once：周期字段归零，启用/停用按传入值', () => {
    const s = schedule({
      kind: 'once',
      interval: null,
      unit: null,
      unique: false,
      run_at: '2026-12-25T01:30:00.000Z',
    })
    const payload = scheduleTogglePayload(s, true)
    expect(payload).toMatchObject({
      kind: 'once',
      run_at: '2026-12-25T01:30:00.000Z',
      interval: null,
      unit: null,
      unique: false,
      enabled: true,
    })
    expect(scheduleTogglePayload(schedule({ target_post_count: undefined }), true)).toMatchObject({
      target_post_count: 1,
    })
  })
})

describe('detailOf', () => {
  it('字符串 detail / 422 数组 / 对象 message 都取原文', () => {
    expect(detailOf(new ApiError(400, '/x', { detail: '标题不能为空' }, '标题不能为空'))).toBe(
      '标题不能为空',
    )
    expect(
      detailOf(new ApiError(422, '/x', { detail: [{ msg: '字段缺失' }] }, '字段缺失')),
    ).toBe('字段缺失')
    expect(
      detailOf(
        new ApiError(
          409,
          '/x',
          { detail: { message: '任务已不是待接取状态', code: 'CONFLICT' } },
          '请求失败（HTTP 409）',
        ),
      ),
    ).toBe('任务已不是待接取状态')
    expect(detailOf(new Error('网络错误'))).toBe('网络错误')
    expect(detailOf('boom')).toBe('boom')
  })
})
