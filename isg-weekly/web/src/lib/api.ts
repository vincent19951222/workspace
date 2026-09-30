/* fetch 封装：与一期 app.js 的 api() 行为一致（JSON 体、错误消息、status/code 挂载） */

export class ApiError extends Error {
  status: number
  code?: string
  constructor(message: string, status: number, code?: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

export async function api<T = Record<string, unknown>>(
  path: string,
  options?: { method?: string; body?: unknown }
): Promise<T> {
  const opt: RequestInit = { headers: {}, method: options?.method }
  if (options?.body !== undefined) {
    opt.body = JSON.stringify(options.body)
    ;(opt.headers as Record<string, string>)['Content-Type'] = 'application/json'
  }
  const res = await fetch(path, opt)
  let data: Record<string, unknown> = {}
  try {
    data = await res.json()
  } catch {
    /* 空响应 */
  }
  if (!res.ok) {
    throw new ApiError(
      (data.error as string) || `请求失败（${res.status}）`,
      res.status,
      data.code as string | undefined
    )
  }
  return data as T
}
