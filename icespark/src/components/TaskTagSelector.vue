<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'

import { createTag } from '@/api/tags'
import type { Tag } from '@/api/types'
import { detailOf, tagSuggestions } from '@/views/tasksModel'

defineOptions({ name: 'TaskTagSelector' })

const props = withDefaults(
  defineProps<{
    modelValue: string[]
    options: string[]
    variant: 'public' | 'req'
    reqIndex?: number
    emptyLimit?: number
  }>(),
  { reqIndex: 0, emptyLimit: 8 },
)

const emit = defineEmits<{
  (e: 'update:modelValue', value: string[]): void
  (e: 'created', tag: Tag): void
}>()

const isReq = computed(() => props.variant === 'req')
const chipTestId = computed(() => (isReq.value ? 'task-req-tag-chip' : 'task-tag-chip'))
const inputTestId = computed(() =>
  isReq.value ? `task-req-tag-input-${props.reqIndex}` : 'task-tag-input',
)
const addTestId = computed(() =>
  isReq.value ? `task-req-tag-add-${props.reqIndex}` : 'task-tag-add',
)
const errorTestId = computed(() =>
  isReq.value ? `task-req-tag-error-${props.reqIndex}` : 'tag-create-error',
)
const newHintTestId = computed(() =>
  isReq.value ? `task-req-tag-new-hint-${props.reqIndex}` : 'task-tag-new-hint',
)

function removeTestId(name: string): string {
  return isReq.value
    ? `task-req-tag-remove-${props.reqIndex}-${name}`
    : `task-tag-remove-${name}`
}

function suggestTestId(name: string): string {
  return isReq.value
    ? `task-req-tag-suggest-${props.reqIndex}-${name}`
    : `task-tag-suggest-${name}`
}

const input = ref('')
const cursor = ref(-1)
const creating = ref(false)
const error = ref('')
const inputEl = ref<HTMLInputElement | null>(null)
let alive = true

onUnmounted(() => {
  alive = false
})

const suggestions = computed(() =>
  tagSuggestions(props.options, props.modelValue, input.value, props.emptyLimit),
)

watch([input, suggestions], () => {
  cursor.value = -1
})

function focusInput(): void {
  void nextTick(() => inputEl.value?.focus({ preventScroll: true }))
}

function selectTag(name: string): void {
  if (!props.modelValue.includes(name)) {
    emit('update:modelValue', [...props.modelValue, name])
  }
}

function removeTag(name: string): void {
  emit(
    'update:modelValue',
    props.modelValue.filter((item) => item !== name),
  )
  focusInput()
}

function chooseSuggestion(name: string): void {
  selectTag(name)
  input.value = ''
  error.value = ''
  cursor.value = -1
  focusInput()
}

function moveCursor(step: number): void {
  const last = suggestions.value.length - 1
  if (last < 0) return
  const next = cursor.value + step
  cursor.value = next < 0 ? last : next > last ? 0 : next
}

function onInput(): void {
  error.value = ''
}

async function commit(): Promise<void> {
  if (creating.value) return
  const typed = input.value.trim()
  if (!typed) return
  error.value = ''
  const picked = suggestions.value[cursor.value]
  if (picked) {
    chooseSuggestion(picked)
    return
  }
  if (props.options.includes(typed)) {
    chooseSuggestion(typed)
    return
  }
  creating.value = true
  try {
    const created = await createTag(typed)
    const createdName = String(created.name ?? typed).trim() || typed
    emit('created', created)
    if (alive) {
      selectTag(createdName)
      input.value = ''
      cursor.value = -1
      focusInput()
    }
  } catch (err) {
    if (alive) error.value = detailOf(err)
  } finally {
    creating.value = false
  }
}
</script>

<template>
  <div class="tag-selector">
    <div class="tag-row">
      <span
        v-for="name in modelValue"
        :key="name"
        class="tag"
        :data-testid="chipTestId"
        :data-tag="name"
      >
        {{ name }}
        <button
          type="button"
          class="tag-x focusable"
          :aria-label="`移除标签 ${name}`"
          :data-testid="removeTestId(name)"
          @click="removeTag(name)"
        >
          ✕
        </button>
      </span>
      <input
        ref="inputEl"
        v-model="input"
        class="field px is-small focusable"
        :data-testid="inputTestId"
        type="text"
        maxlength="50"
        placeholder="加标签…"
        :aria-label="isReq ? `第 ${reqIndex + 1} 条单篇要求标签` : '给任务加标签'"
        @input="onInput"
        @keydown.enter.prevent="commit"
        @keydown.down.prevent="moveCursor(1)"
        @keydown.up.prevent="moveCursor(-1)"
      />
      <button
        type="button"
        class="chip focusable"
        :data-testid="addTestId"
        :disabled="creating"
        @click="commit"
      >
        {{ creating ? '添加中…' : '加' }}
      </button>
    </div>

    <div v-if="suggestions.length" class="tag-suggest">
      <span class="tag-suggest-note">{{ input.trim() ? '匹配到' : '从已有标签选' }}</span>
      <button
        v-for="(name, index) in suggestions"
        :key="name"
        type="button"
        class="chip focusable"
        :class="{ on: index === cursor }"
        :data-testid="suggestTestId(name)"
        @click="chooseSuggestion(name)"
      >
        {{ name }}
      </button>
    </div>
    <p v-else-if="input.trim()" class="meta-note" :data-testid="newHintTestId">
      按 <i class="kbd">Enter</i> 新建「{{ input.trim() }}」
    </p>

    <p v-if="error" class="err" role="alert" :data-testid="errorTestId">✕ {{ error }}</p>
  </div>
</template>

<style scoped>
.tag-selector {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.tag-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  background: var(--blue-100);
  border: 2px solid var(--blue-300);
  color: var(--blue-700);
  padding: 1px 4px 1px 6px;
}

.tag-x {
  font: inherit;
  font-size: 11px;
  background: none;
  border: 0;
  color: var(--blue-600);
  cursor: pointer;
  padding: 0 2px;
}

.field {
  font: inherit;
  font-size: 12px;
  background: var(--paper);
  color: var(--ink);
  border: 2px solid var(--blue-400);
  padding: 3px 6px;
  outline: none;
}

.field.is-small {
  width: 120px;
  max-width: 100%;
}

.chip {
  font: inherit;
  font-size: 12px;
  background: var(--paper);
  color: var(--blue-700);
  border: 2px solid var(--blue-400);
  padding: 2px 8px;
  cursor: pointer;
}

.chip:hover {
  background: var(--blue-200);
}

.chip.on {
  background: var(--blue-500);
  color: var(--paper);
  border-color: var(--blue-600);
}

.chip:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.tag-suggest {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}

.tag-suggest-note {
  font-size: 12px;
  color: var(--ink-faint);
}

.tag-suggest .chip.on {
  background: var(--blue-500);
  border-color: var(--blue-600);
  color: var(--paper);
}

.meta-note {
  font-size: 12px;
  color: var(--ink-faint);
  margin: 0;
}

.err {
  margin: 0;
  padding: 3px 10px;
  background: var(--blue-100);
  border-left: 8px solid var(--ink);
  color: var(--blue-700);
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 12.5px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
</style>
