import { describe, expect, it } from 'vitest'

import { ApiError } from '@/api/client'
import type { Task, TaskSchedule } from '@/api/tasks'
import {
  adaptivePageSize,
  buildSchedulePayload,
  buildTaskPayload,
  detailOf,
  emptyTaskForm,
  formFromSchedule,
  formFromTask,
  formatDateTime,
  isoToLocalInput,
  jumpPageTarget,
  localInputToIso,
  normalizeTagList,
  parseCountText,
  parseIntervalText,
  parseTaskListQuery,
  scheduleActionKinds,
  scheduleResultLabel,
  scheduleState,
  SCHEDULE_STATE_LABELS,
  scheduleTogglePayload,
  TASK_CARD_HEIGHT,
  TASK_GRID_GAP,
  taskListPageCount,
  taskListQueryParams,
  taskListStatusFor,
  tagSuggestions,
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

describe('tagSuggestions（标签选择器建议）', () => {
  const options = [
    'Alpha',
    'beta',
    'Gamma',
    'delta',
    'Epsilon',
    'Zeta',
    'Eta',
    'Theta',
    'Iota',
    'Kappa',
  ]

  it('空输入：未选标签前 8 个；单篇要求可传 5 个；输入空白视为空', () => {
    expect(tagSuggestions(options, [], '')).toEqual([
      'Alpha',
      'beta',
      'Gamma',
      'delta',
      'Epsilon',
      'Zeta',
      'Eta',
      'Theta',
    ])
    expect(tagSuggestions(options, ['Alpha', 'beta'], '  ', 5)).toEqual([
      'Gamma',
      'delta',
      'Epsilon',
      'Zeta',
      'Eta',
    ])
  })

  it('非空输入：按名称包含忽略大小写过滤、已选排除、最多 5 个', () => {
    expect(tagSuggestions(options, [], 'a')).toEqual(['Alpha', 'beta', 'Gamma', 'delta', 'Zeta'])
    expect(tagSuggestions(options, ['Alpha'], 'a')).toEqual(['beta', 'Gamma', 'delta', 'Zeta', 'Eta'])
    expect(tagSuggestions(options, [], 'IOTA')).toEqual(['Iota'])
    expect(tagSuggestions(options, [], '不存在')).toEqual([])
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

  it('数量 0 回归：once / periodic 模板默认 1、可发 0 且要求为空；0 + 要求本地报错', () => {
    expect(emptyTaskForm().countText).toBe('1')
    const defaultOnce = buildSchedulePayload(
      'once',
      scheduleForm({ countText: '1', requirements: [] }),
      { now },
    )
    expect(defaultOnce).toMatchObject({
      ok: true,
      payload: { target_post_count: 1, post_requirements: [] },
    })
    expect(
      buildSchedulePayload(
        'periodic',
        scheduleForm({ countText: '1', requirements: [] }),
        { now },
      ),
    ).toMatchObject({ ok: true, payload: { target_post_count: 1, post_requirements: [] } })

    for (const kind of ['once', 'periodic'] as const) {
      const zero = buildSchedulePayload(
        kind,
        scheduleForm({ countText: '0', requirements: [] }),
        { now },
      )
      expect(zero.ok).toBe(true)
      if (zero.ok) {
        expect(zero.payload).toMatchObject({ target_post_count: 0, post_requirements: [] })
      }
      expect(
        buildSchedulePayload(kind, scheduleForm({ countText: '0' }), { now }),
      ).toEqual({ ok: false, error: '指定文章数量为 0 时，单篇要求必须为空' })
    }
  })

  it('once 编辑（含停用/已发布再次发布）都要求未来时间；未来时间停用仍可保存', () => {
    expect(
      buildSchedulePayload('once', scheduleForm({ runAt: past, enabled: true }), {
        now,
        editing: true,
      }),
    ).toEqual({ ok: false, error: '触发时间必须晚于当前时间' })

    expect(
      buildSchedulePayload('once', scheduleForm({ runAt: past, enabled: false }), {
        now,
        editing: true,
      }),
    ).toEqual({ ok: false, error: '触发时间必须晚于当前时间' })

    const disabled = buildSchedulePayload('once', scheduleForm({ runAt: future, enabled: false }), {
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

describe('adaptivePageSize', () => {
  it('默认两列：按可用高度算整行数（行长 + 行距恰好填满）', () => {
    expect(adaptivePageSize(TASK_CARD_HEIGHT, 2)).toBe(2)
    expect(adaptivePageSize(TASK_CARD_HEIGHT * 2 + TASK_GRID_GAP, 2)).toBe(4)
    expect(adaptivePageSize(TASK_CARD_HEIGHT * 3 + TASK_GRID_GAP * 2, 2)).toBe(6)
    expect(adaptivePageSize(TASK_CARD_HEIGHT * 3 + TASK_GRID_GAP * 2 - 1, 2)).toBe(4)
  })

  it('窄屏 1 列：行数不变但每页条数减半', () => {
    const height = TASK_CARD_HEIGHT * 3 + TASK_GRID_GAP * 2
    expect(adaptivePageSize(height, 1)).toBe(3)
    expect(adaptivePageSize(height, 2)).toBe(6)
  })

  it('高度不足一行时至少 1 行；异常输入回落到列数', () => {
    expect(adaptivePageSize(1, 2)).toBe(2)
    expect(adaptivePageSize(0, 2)).toBe(2)
    expect(adaptivePageSize(Number.NaN, 2)).toBe(2)
    expect(adaptivePageSize(1000, 0)).toBe(6)
    expect(adaptivePageSize(100000, 2)).toBe(100)
  })
})

describe('taskListPageCount', () => {
  it('总数 / 每页条数向上取整，空数据与非法值至少 1 页', () => {
    expect(taskListPageCount(0, 4)).toBe(1)
    expect(taskListPageCount(-5, 4)).toBe(1)
    expect(taskListPageCount(4, 4)).toBe(1)
    expect(taskListPageCount(5, 4)).toBe(2)
    expect(taskListPageCount(12, 4)).toBe(3)
    expect(taskListPageCount(Number.NaN, 4)).toBe(1)
    expect(taskListPageCount(10, 0)).toBe(1)
  })
})

describe('parseTaskListQuery / taskListQueryParams', () => {
  it('默认值：cat=tasks / status=all / page=1，且不需要归一', () => {
    expect(parseTaskListQuery({})).toEqual({
      cat: 'tasks',
      status: 'all',
      page: 1,
      needsNormalize: false,
    })
  })

  it('合法组合原样解析且不需要归一', () => {
    expect(parseTaskListQuery({ cat: 'once', status: 'enabled', page: '3' })).toEqual({
      cat: 'once',
      status: 'enabled',
      page: 3,
      needsNormalize: false,
    })
    expect(parseTaskListQuery({ status: 'in_progress' })).toEqual({
      cat: 'tasks',
      status: 'in_progress',
      page: 1,
      needsNormalize: false,
    })
    expect(parseTaskListQuery({ cat: 'periodic' })).toEqual({
      cat: 'periodic',
      status: 'all',
      page: 1,
      needsNormalize: false,
    })
    expect(parseTaskListQuery({ cat: 'once', status: 'published', page: '2' })).toEqual({
      cat: 'once',
      status: 'published',
      page: 2,
      needsNormalize: false,
    })
  })

  it('显式默认值需要归一（URL 里不写 cat=tasks / status=all / page=1）', () => {
    expect(parseTaskListQuery({ cat: 'tasks' })).toMatchObject({
      cat: 'tasks',
      needsNormalize: true,
    })
    expect(parseTaskListQuery({ status: 'all' })).toMatchObject({
      status: 'all',
      needsNormalize: true,
    })
    expect(parseTaskListQuery({ page: '1' })).toMatchObject({ page: 1, needsNormalize: true })
    expect(parseTaskListQuery({ cat: 'tasks', status: 'all', page: '1' }).needsNormalize).toBe(true)
  })

  it('非法 cat / page 归一；非规范数字写法也要归一', () => {
    expect(parseTaskListQuery({ cat: 'bogus' })).toEqual({
      cat: 'tasks',
      status: 'all',
      page: 1,
      needsNormalize: true,
    })
    expect(parseTaskListQuery({ cat: ['once'] })).toMatchObject({ cat: 'tasks', needsNormalize: true })
    expect(parseTaskListQuery({ page: 'abc' })).toMatchObject({ page: 1, needsNormalize: true })
    expect(parseTaskListQuery({ page: '0' })).toMatchObject({ page: 1, needsNormalize: true })
    expect(parseTaskListQuery({ page: '-2' })).toMatchObject({ page: 1, needsNormalize: true })
    expect(parseTaskListQuery({ page: '1.5' })).toMatchObject({ page: 1, needsNormalize: true })
    expect(parseTaskListQuery({ page: '2.0' })).toMatchObject({ page: 2, needsNormalize: true })
    expect(parseTaskListQuery({ page: '02' })).toMatchObject({ page: 2, needsNormalize: true })
    expect(parseTaskListQuery({ page: '99' })).toEqual({
      cat: 'tasks',
      status: 'all',
      page: 99,
      needsNormalize: false,
    })
  })

  it('status 不适用于当前分类 → 归一为 all 并标记需要归一', () => {
    expect(parseTaskListQuery({ cat: 'once', status: 'open' })).toEqual({
      cat: 'once',
      status: 'all',
      page: 1,
      needsNormalize: true,
    })
    expect(parseTaskListQuery({ cat: 'periodic', status: 'in_progress' })).toMatchObject({
      cat: 'periodic',
      status: 'all',
      needsNormalize: true,
    })
    expect(parseTaskListQuery({ cat: 'periodic', status: 'published' })).toEqual({
      cat: 'periodic',
      status: 'all',
      page: 1,
      needsNormalize: true,
    })
    expect(parseTaskListQuery({ cat: 'once', status: 'enabled' })).toEqual({
      cat: 'once',
      status: 'enabled',
      page: 1,
      needsNormalize: false,
    })
    expect(parseTaskListQuery({ cat: 'tasks', status: 'published' })).toEqual({
      cat: 'tasks',
      status: 'all',
      page: 1,
      needsNormalize: true,
    })
    expect(parseTaskListQuery({ cat: 'tasks', status: 'enabled' })).toMatchObject({
      cat: 'tasks',
      status: 'all',
      needsNormalize: true,
    })
    expect(parseTaskListQuery({ cat: 'tasks', status: 'bogus' })).toMatchObject({
      status: 'all',
      needsNormalize: true,
    })
  })

  it('规范查询参数：默认值省略，不适用 status 丢弃，非法 page 省略', () => {
    expect(taskListQueryParams('tasks', 'all', 1)).toEqual({})
    expect(taskListQueryParams('tasks', 'open', 1)).toEqual({ status: 'open' })
    expect(taskListQueryParams('tasks', 'in_progress', 2)).toEqual({
      status: 'in_progress',
      page: '2',
    })
    expect(taskListQueryParams('once', 'all', 1)).toEqual({ cat: 'once' })
    expect(taskListQueryParams('once', 'published', 2)).toEqual({
      cat: 'once',
      status: 'published',
      page: '2',
    })
    expect(taskListQueryParams('periodic', 'published', 1)).toEqual({ cat: 'periodic' })
    expect(taskListQueryParams('periodic', 'disabled', 3)).toEqual({
      cat: 'periodic',
      status: 'disabled',
      page: '3',
    })
    expect(taskListQueryParams('periodic', 'open', 1)).toEqual({ cat: 'periodic' })
    expect(taskListQueryParams('tasks', 'all', 0)).toEqual({})
    expect(taskListQueryParams('tasks', 'all', 2.5)).toEqual({})
    expect(parseTaskListQuery(taskListQueryParams('periodic', 'enabled', 4))).toEqual({
      cat: 'periodic',
      status: 'enabled',
      page: 4,
      needsNormalize: false,
    })
  })

  it('taskListStatusFor 只认当前分类的取值', () => {
    expect(taskListStatusFor('tasks', 'completed')).toBe('completed')
    expect(taskListStatusFor('tasks', 'enabled')).toBe('all')
    expect(taskListStatusFor('tasks', 'published')).toBe('all')
    expect(taskListStatusFor('once', 'enabled')).toBe('enabled')
    expect(taskListStatusFor('once', 'published')).toBe('published')
    expect(taskListStatusFor('once', 'disabled')).toBe('disabled')
    expect(taskListStatusFor('once', 'open')).toBe('all')
    expect(taskListStatusFor('once', 'completed')).toBe('all')
    expect(taskListStatusFor('periodic', 'published')).toBe('all')
    expect(taskListStatusFor('periodic', 123)).toBe('all')
  })
})

describe('scheduleState（三态派生）', () => {
  it('once：启用中 / 已发布（已触发且停用）/ 已停用（未触发且停用）', () => {
    const runAt = '2026-12-25T01:30:00.000Z'
    const lastRunAt = '2026-12-23T01:30:00.000Z'
    expect(scheduleState(schedule({ kind: 'once', enabled: true, last_run_at: null }))).toBe(
      'enabled',
    )
    expect(
      scheduleState(schedule({ kind: 'once', enabled: false, last_run_at: lastRunAt })),
    ).toBe('published')
    expect(scheduleState(schedule({ kind: 'once', enabled: false, last_run_at: null }))).toBe(
      'disabled',
    )
    expect(scheduleState(schedule({ kind: 'once', enabled: true, run_at: runAt }))).toBe(
      'enabled',
    )
  })

  it('periodic 仅两态：启用中 / 已停用（即便有 last_run_at 也不派生已发布）', () => {
    expect(scheduleState(schedule({ kind: 'periodic', enabled: true, last_run_at: null }))).toBe(
      'enabled',
    )
    expect(
      scheduleState(
        schedule({ kind: 'periodic', enabled: false, last_run_at: '2026-12-23T01:30:00.000Z' }),
      ),
    ).toBe('disabled')
    expect(scheduleState(schedule({ kind: 'periodic', enabled: false, last_run_at: null }))).toBe(
      'disabled',
    )
  })

  it('状态文案：启用中 / 已发布 / 已停用', () => {
    expect(SCHEDULE_STATE_LABELS).toEqual({
      enabled: '启用中',
      published: '已发布',
      disabled: '已停用',
    })
  })
})

describe('scheduleActionKinds（动作表）', () => {
  it('once 首次待触发（last_run_at 空）：启用中/已停用都有启停；从未生成任务才可删', () => {
    expect(
      scheduleActionKinds(
        schedule({ kind: 'once', enabled: true, last_run_at: null, last_task_id: null }),
      ),
    ).toEqual(['view', 'edit', 'toggle', 'delete'])
    expect(
      scheduleActionKinds(
        schedule({ kind: 'once', enabled: true, last_run_at: null, last_task_id: 't-done' }),
      ),
    ).toEqual(['view', 'edit', 'toggle'])
    expect(
      scheduleActionKinds(
        schedule({ kind: 'once', enabled: false, last_run_at: null, last_task_id: null }),
      ),
    ).toEqual(['view', 'edit', 'toggle', 'delete'])
    expect(
      scheduleActionKinds(
        schedule({ kind: 'once', enabled: false, last_run_at: null, last_task_id: 't-done' }),
      ),
    ).toEqual(['view', 'edit', 'toggle'])
  })

  it('once 已触发过（last_run_at 非空）：已发布与再次发布后的启用中都只留查看/编辑，无停用与删除', () => {
    const lastRunAt = '2026-12-23T01:30:00.000Z'
    expect(
      scheduleActionKinds(
        schedule({ kind: 'once', enabled: false, last_run_at: lastRunAt, last_task_id: 't-done' }),
      ),
    ).toEqual(['view', 'edit'])
    expect(
      scheduleActionKinds(
        schedule({ kind: 'once', enabled: true, last_run_at: lastRunAt, last_task_id: 't-done' }),
      ),
    ).toEqual(['view', 'edit'])
    expect(
      scheduleActionKinds(
        schedule({ kind: 'once', enabled: true, last_run_at: lastRunAt, last_task_id: null }),
      ),
    ).toEqual(['view', 'edit'])
  })

  it('periodic：两态都有启停；仅从未生成过任务可删（已触发过也保持）', () => {
    expect(
      scheduleActionKinds(
        schedule({
          kind: 'periodic',
          enabled: true,
          last_run_at: '2026-12-23T01:30:00.000Z',
          last_task_id: null,
        }),
      ),
    ).toEqual(['view', 'edit', 'toggle', 'delete'])
    expect(
      scheduleActionKinds(
        schedule({
          kind: 'periodic',
          enabled: false,
          last_run_at: null,
          last_task_id: 't-sched',
        }),
      ),
    ).toEqual(['view', 'edit', 'toggle'])
  })
})

describe('jumpPageTarget', () => {
  it('非数字或小于 1 视为无效；大于末页收敛到末页；小数截断', () => {
    expect(jumpPageTarget('2', 3)).toBe(2)
    expect(jumpPageTarget('99', 3)).toBe(3)
    expect(jumpPageTarget('3', 3)).toBe(3)
    expect(jumpPageTarget('2.9', 5)).toBe(2)
    expect(jumpPageTarget(' 1 ', 5)).toBe(1)
    expect(jumpPageTarget('0', 5)).toBeNull()
    expect(jumpPageTarget('-3', 5)).toBeNull()
    expect(jumpPageTarget('abc', 5)).toBeNull()
    expect(jumpPageTarget('', 5)).toBeNull()
    expect(jumpPageTarget('2', 0)).toBe(1)
  })
})
