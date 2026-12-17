import { requestRaw } from './client'

/**
 * 上传接口（P6 写作页新增）：`POST /api/upload/image`，登录用户，multipart/form-data。
 *
 * 契约里这个端点的 200 是**匿名对象**（`{[key: string]: unknown}`，没有具名 schema），
 * 所以字段只能按实测写一份 —— `UploadResponse` 同时用于头像上传（`api/admin.ts`）。
 * 实测来源：`backend/app/routers/upload.py` 的返回体。
 *
 * 走 `requestRaw()`（不经过 JSON 序列化，也不手写 Content-Type）：
 * 文件上传必须让浏览器自己带 `multipart/form-data; boundary=…`；超时 / 网络异常 /
 * 非 JSON 200 / HTTP 错误由请求层统一归一化成 `ApiError`。
 */
export interface UploadResponse {
  success: boolean
  filename: string
  /**
   * 站内路径，形如 `/api/download/{user_id}/images/{filename}`。
   * 可以直接塞进 markdown 的 `![]()`（同源，不需要拼主机名）。
   */
  url: string
  size: number
  content_type: string
}

/** 单张图上限，与后端 `MAX_FILE_SIZE` 一致（10MB）。超了不发请求，直接当场告诉用户 */
export const MAX_IMAGE_BYTES = 10 * 1024 * 1024

/** 是不是图片。前端这一层只为省一次注定失败的往返，**判定权仍在后端** */
export function isImageFile(file: File): boolean {
  return file.type.startsWith('image/')
}

/** 上传前的本地校验、或 2xx 但响应缺必要字段时抛的错；网络/超时/非 JSON/HTTP 错误由请求层抛 `ApiError` */
export class UploadError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'UploadError'
  }
}

/**
 * 上传一张图（正文插图与封面共用这一个端点）。
 *
 * 网络 / 超时 / 非 JSON 200 / HTTP 错误由请求层抛 `ApiError`（`message` 是后端 detail 原文
 * 或归一化文案）；本地校验与「200 但没有 url」抛 `UploadError` —— 页面把它原样显示出来。
 */
export async function uploadImage(file: File): Promise<UploadResponse> {
  if (!isImageFile(file)) throw new UploadError('只能上传图片文件')
  if (file.size > MAX_IMAGE_BYTES) throw new UploadError('图片大小不能超过 10MB')

  const form = new FormData()
  form.append('file', file)

  const data =
    (await requestRaw<Partial<UploadResponse> | undefined>('/upload/image', {
      method: 'POST',
      body: form,
      auth: true,
    })) ?? {}
  if (typeof data.url !== 'string' || !data.url) {
    // 后端 200 但没给 url：这种情况必须显式报错，否则页面会插入一个 `![]()` 空链接
    throw new UploadError('上传接口没有返回 url')
  }

  return {
    success: data.success === true,
    filename: typeof data.filename === 'string' ? data.filename : file.name,
    url: data.url,
    size: typeof data.size === 'number' ? data.size : file.size,
    content_type: typeof data.content_type === 'string' ? data.content_type : file.type,
  }
}
