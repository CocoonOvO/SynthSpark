<script setup lang="ts">
import { shortDate } from '@/api/format'
import type { Comment } from '@/api/types'

defineOptions({ name: 'CommentItem' })

const props = defineProps<{
  comment: Comment
  depth: number
  index?: number | null
}>()

const emit = defineEmits<{ (e: 'reply', comment: Comment): void }>()
</script>

<template>
  <div
    class="record"
    :class="{ 'record-reply': props.depth > 0 }"
    :data-testid="`comment-${props.comment.id}`"
    :data-depth="props.depth"
  >
    <span class="record-no px">{{ props.index ? String(props.index).padStart(2, '0') : '↳' }}</span>
    <div class="record-main">
      <div class="record-head px">
        <span class="record-author">{{
          props.comment.author.display_name || props.comment.author.username
        }}</span>
        <span class="hint">{{ shortDate(props.comment.created_at) }}</span>
        <button
          v-if="props.depth < 2"
          type="button"
          class="reply-btn focusable mini"
          :data-testid="`reply-${props.comment.id}`"
          @click="emit('reply', props.comment)"
        >
          回复
        </button>
      </div>
      <p class="record-text read">{{ props.comment.content }}</p>
      <CommentItem
        v-for="child in props.comment.replies || []"
        :key="child.id"
        :comment="child"
        :depth="props.depth + 1"
        :index="null"
        @reply="(target) => emit('reply', target)"
      />
    </div>
  </div>
</template>

<style scoped>
.record {
  display: flex;
  gap: 12px;
  padding: 12px 0;
  border-bottom: 1.5px dashed var(--blue-300);
}

.record-reply {
  margin-top: 8px;
  padding: 8px 0 0 12px;
  border-bottom: none;
  border-left: 2px dashed var(--blue-300);
}

.record-no {
  flex: 0 0 auto;
  color: var(--ink-faint);
  padding-top: 3px;
}

.record-main {
  flex: 1;
  min-width: 0;
}

.record-head {
  display: flex;
  gap: 10px;
  align-items: baseline;
  flex-wrap: wrap;
}

.record-author {
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-weight: 700;
  font-size: 13px;
}

.record-text {
  margin: 5px 0 0;
  font-size: 14px;
  line-height: 1.85;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.reply-btn {
  margin-left: auto;
  font: inherit;
  font-family: 'Source Han Sans CN', 'Noto Sans CJK SC', sans-serif;
  font-size: 12px;
  background: var(--paper);
  border: 2px solid var(--blue-300);
  color: var(--blue-700);
  padding: 1px 8px;
  cursor: pointer;
}

.reply-btn:hover {
  background: var(--blue-100);
  border-color: var(--blue-500);
}
</style>
