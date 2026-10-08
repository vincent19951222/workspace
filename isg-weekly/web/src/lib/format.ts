/* 展示格式化工具（与一期 app.js 口径一致） */

export function esc(s: unknown): string {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
}

/* ISO 时间 → 北京时间 'YYYY-MM-DD HH:mm'（旧数据无时间戳返回 ''，不伪造） */
export function fmtBeijing(iso: string | null | undefined, withDate = true): string {
  if (!iso) return ""
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ""
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(d)
  const g = (t: string) => parts.find((x) => x.type === t)?.value || ""
  return withDate
    ? `${g("year")}-${g("month")}-${g("day")} ${g("hour")}:${g("minute")}`
    : `${g("hour")}:${g("minute")}`
}

export function firstLine(s: unknown): string {
  return String(s == null ? "" : s).split("\n")[0]
}

export function currentMonday(): string {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(new Date())
  const get = (name: string) => parts.find(p => p.type === name)!.value
  const date = new Date(`${get("year")}-${get("month")}-${get("day")}T00:00:00Z`)
  date.setUTCDate(date.getUTCDate() - (date.getUTCDay() + 6) % 7)
  return date.toISOString().slice(0, 10)
}
