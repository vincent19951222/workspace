/* fetch 封装：与一期 app.js 的 api() 行为一致（JSON 体、错误消息、status/code 挂载） */

export class ApiError extends Error {
  status: number
  code?: string
  existingItemId?: number
  constructor(message: string, status: number, code?: string, existingItemId?: number) {
    super(message)
    this.status = status
    this.code = code
    this.existingItemId = existingItemId
  }
}

export async function api<T = Record<string, unknown>>(
  path: string,
  options?: { method?: string; body?: unknown }
): Promise<T> {
  const opt: RequestInit = { headers: {}, method: options?.method, cache: 'no-store' }
  if (options?.body !== undefined) {
    opt.body = JSON.stringify(options.body)
    ;(opt.headers as Record<string, string>)['Content-Type'] = 'application/json'
  }
  const res = await fetch(path, opt)
  let data: Record<string, unknown> = {}
  try {
    data = await res.json()
  } catch {
    if (res.ok) throw new Error('服务器响应无法读取，请重试')
  }
  if (!res.ok) {
    if (res.status === 401 && path !== '/api/login') window.dispatchEvent(new Event('session-expired'))
    throw new ApiError(
      (data.error as string) || `请求失败（${res.status}）`,
      res.status,
      data.code as string | undefined,
      data.existing_item_id as number | undefined
    )
  }
  return data as T
}
