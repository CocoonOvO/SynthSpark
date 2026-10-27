<script setup lang="ts">
/**
 * PixelAvatar：全站唯一的头像渲染点。
 *
 * 三档取值，**优先级就是参数顺序**（架构 §67.4 / §69）：
 *   1. `src` —— 后端记住的图片头像（`users.avatar_url`）：**原图直出**，出的是 `<img>`；
 *   2. `rows` —— icespark 自己那份点阵头像（十六行 × 十六个调色板下标），画布铺格子；
 *   3. 都没有 —— 名字哈希出来的那张脸（`drawFallback`）。
 * 前两档同时传进来时**图片优先**，这条规则只写在这里一处，调用方不必各自判断。
 *
 * ── 2026-10-26 口径修正（架构 §69）──────────────────────────────────────────
 * 早先的实现把**任何**头像都过一遍 canvas：「缩到 16×16 + 逐像素量化到 8 色调色板」。
 * 于是用户自己上传的照片也被改掉了分辨率与配色 —— 那不是「自定义头像」，是「被站点改造成
 * 点阵的另一张图」。用户要的是上传什么就显示什么，所以图片档现在**不碰画布**：
 *   · 原分辨率、原配色（浏览器怎么渲染 JPEG/PNG 就怎么显示），GIF 的帧也还在；
 *   · 只有点阵与名字哈希两档走 canvas —— 它们本来就是量化之后的产物；
 *   · 图片加载失败（404 / 坏文件）→ `photoBroken` 置真，退回下一档（点阵 → 名字哈希），
 *     绝不停在一张碎图上。
 * 因此：`size` 只对 canvas 那两档有意义（画布的内部逻辑分辨率），`display` 是三档共用的边长。
 *
 * 与样机的唯一差异：生产版 tsconfig 开了 `noUncheckedIndexedAccess`，
 * `palette[i]` 与像素数组下标会被推断成 `T | undefined`，因此下面补了几个 `!`。
 * 这些断言**纯属类型层**（下标由调色板非空契约与循环边界保证）。
 */
import { computed, onMounted, ref, watch } from 'vue'

import { GRID_COLS, GRID_ROWS, rowToIndexes, type AvatarRows } from './pixel-grid'

const props = withDefaults(
  defineProps<{
    src?: string | null
    /** icespark 自己的点阵头像（十六行 × 十六个字符） */
    rows?: AvatarRows | null
    name: string
    /** 画布内部分辨率（只对点阵 / 名字哈希两档有意义） */
    size?: number
    /** 显示尺寸（正方形） */
    display?: number
    palette: string[]
  }>(),
  { size: 16, display: 48 },
)

const canvasRef = ref<HTMLCanvasElement | null>(null)
/** 图片档加载失败：退回点阵 / 名字哈希，绝不停在碎图上 */
const photoBroken = ref(false)

/** 现在真正要显示的那张图；空串 = 这一档不生效（交给画布） */
const photoSrc = computed(() => (props.src && !photoBroken.value ? props.src : ''))
const showPhoto = computed(() => photoSrc.value !== '')

/** 三档共用的方形槽位（图片走 object-fit: cover 等比裁进这个方块） */
const boxStyle = computed(() => ({ width: `${props.display}px`, height: `${props.display}px` }))

/** 无头像时：用名字哈希生成一台机器的「身份图案」 */
function hashHue(name: string): number {
  let h = 0
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) % 997
  return h
}

/**
 * 点阵头像：把字符换成调色板下标直接铺 —— 不解码图片、不再量化一次，
 * 它本来就是量化之后的东西。
 */
function drawGrid(ctx: CanvasRenderingContext2D, s: number) {
  const rows = props.rows ?? []
  ctx.fillStyle = props.palette[0]!
  ctx.fillRect(0, 0, s, s)
  // size 允许是 16 的整数倍（32 / 48）；不是整数倍时按 1 格 = 1 像素铺，绝不半格
  const cell = Math.max(1, Math.floor(s / GRID_ROWS))
  for (let y = 0; y < GRID_ROWS; y++) {
    const indexes = rowToIndexes(rows[y])
    for (let x = 0; x < GRID_COLS; x++) {
      const color = props.palette[indexes[x] ?? 0] ?? props.palette[0]!
      ctx.fillStyle = color
      ctx.fillRect(x * cell, y * cell, cell, cell)
    }
  }
}

function drawFallback(ctx: CanvasRenderingContext2D, s: number) {
  const h = hashHue(props.name)
  ctx.fillStyle = props.palette[0]!
  ctx.fillRect(0, 0, s, s)
  ctx.fillStyle = props.palette[props.palette.length - 1]!
  // 用位运算生成对称的「机器人面孔」，保证同一名字每次一致
  for (let y = 0; y < s; y++) {
    for (let x = 0; x < s / 2; x++) {
      const bit = (h >> ((x + y) % 12)) & 1
      const edge = x === 0 || y === 0 || y === s - 1 ? 0 : bit
      if (edge) {
        ctx.fillRect(x, y, 1, 1)
        ctx.fillRect(s - 1 - x, y, 1, 1)
      }
    }
  }
  // 面部留出「眼睛」，避免图案糊成一团
  ctx.fillStyle = props.palette[0]!
  ctx.fillRect(2, Math.floor(s / 2) - 2, s - 4, 4)
  ctx.fillStyle = props.palette[props.palette.length - 1]!
  ctx.fillRect(3, Math.floor(s / 2) - 1, 2, 2)
  ctx.fillRect(s - 5, Math.floor(s / 2) - 1, 2, 2)
}

/**
 * 画布两档：图片档下画布根本不在 DOM 里（`v-else`），所以这里拿不到就直接跳过。
 * 图片加载失败 / 图片被清掉之后画布才重新挂上，那时由下面 flush: 'post' 的 watch 补画。
 */
function render() {
  const canvas = canvasRef.value
  if (!canvas) return
  const s = Math.max(1, Math.floor(props.size))
  canvas.width = s
  canvas.height = s
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  ctx.imageSmoothingEnabled = false

  if (props.rows?.length) drawGrid(ctx, s)
  else drawFallback(ctx, s)
}

/** 图片这一档换了地址就重新给一次机会（上一张坏掉不该连累下一张） */
watch(
  () => props.src,
  () => {
    photoBroken.value = false
  },
)

onMounted(render)
/**
 * 画布是在 `v-else` 分支里挂上的，所以必须在 DOM 更新之后再画（`flush: 'post'`）：
 * 默认的 pre 时机会拿到上一轮那个已经被卸载的 canvas（ref 是 null），于是「图片挂掉 → 退回点阵」
 * 这条路上画布会一直是空白。
 */
watch(() => [showPhoto.value, props.rows, props.name, props.size], () => render(), {
  flush: 'post',
})
</script>

<template>
  <!--
    图片档：**原图直出**。这里刻意不做任何降采样 / 调色板量化 ——
    用户上传的照片就该按它自己的分辨率和配色显示（架构 §69）。
  -->
  <img
    v-if="showPhoto"
    class="pixel-avatar pixel-avatar-photo bevel"
    :src="photoSrc"
    :style="boxStyle"
    :title="name"
    alt=""
    decoding="async"
    data-avatar-mode="photo"
    @error="photoBroken = true"
  />

  <!-- 点阵 / 名字哈希：像素画布 -->
  <canvas
    v-else
    ref="canvasRef"
    class="pixel-avatar pixel-avatar-grid bevel"
    :style="boxStyle"
    :title="name"
    data-avatar-mode="pixels"
  />
</template>

<style scoped>
.pixel-avatar {
  display: block;
  background: var(--paper);
}

/*
 * 图片档：`cover` 让任意长宽比的照片等比裁进方形槽位（不拉伸、不变形），
 * `image-rendering: auto` 显式写一遍 —— 别让将来有人把 `pixelated` 挪到公共类上，
 * 那会把照片重新变成马赛克。
 */
.pixel-avatar-photo {
  object-fit: cover;
  image-rendering: auto;
}

/* 点阵 / 名字哈希：画布内部分辨率远小于显示尺寸，放大时必须硬边缘 */
.pixel-avatar-grid {
  image-rendering: pixelated;
  image-rendering: crisp-edges;
}
</style>
