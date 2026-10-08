import { firstLine, fmtBeijing } from "@/lib/format"
import { orderMembers } from "@/lib/memberOrder"
import { cn } from "@/lib/utils"
import type { Member } from "@/types"

const statusColors: Record<string, string> = { 已完成: "#15803D", 进行中: "#A1A1AA", 停滞: "#B45309" }

/** 网站看板的成员概览；导出的 HTML 使用独立栏目，不复用此汇总。 */
export function MemberOverview({ members, meId, onSelect }: {
  members: Member[]
  meId?: number
  onSelect: (memberId: number) => void
}) {
  return <section aria-labelledby="member-overview-title" className="no-print mt-6">
    <div className="flex flex-wrap items-baseline gap-2 pb-3">
      <h2 id="member-overview-title" className="text-[12px] font-semibold tracking-[0.08em] text-zinc-500">成员周报</h2>
      <span className="text-xs text-zinc-500">进展概览 · 点击查看完整周报</span>
    </div>
    <div className="grid gap-3">
      {orderMembers(members).map(m => {
        const updated = [m.summary_updated_at, ...m.items.map(it => it.updated_at)].filter((stamp): stamp is string => !!stamp).sort().pop()
        return <button key={m.id} type="button" aria-label={`查看${m.name}的周报`} onClick={() => onSelect(m.id)}
          className="group grid w-full min-w-0 items-start gap-x-7 gap-y-2 rounded-lg border border-border bg-card px-4 py-5 text-left outline-none transition-colors hover:bg-zinc-50 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring/50 sm:grid-cols-[150px_minmax(0,1fr)_auto] sm:px-5">
          <div className="min-w-0">
            <div className={cn("text-[16px] font-bold [overflow-wrap:anywhere]", !m.items.length && "text-zinc-500")}>
              {m.name}{m.id === meId && <span className="ml-1.5 rounded-full bg-zinc-100 px-1.5 py-px align-middle text-[10px] font-medium text-zinc-500">我</span>}
            </div>
            <p className="mt-1 text-[11.5px] text-zinc-500">{m.items.length ? `有事项 · ${m.items.length} 项` : m.summary.trim() ? "仅总述" : "未填写"}</p>
            {updated && <p className="mt-1 text-xs text-zinc-500">更新于 {fmtBeijing(updated)}</p>}
          </div>
          <div className="min-w-0 [overflow-wrap:anywhere]">
            {m.summary.trim() && <p className="line-clamp-2 text-[13px] leading-[1.75] whitespace-pre-line text-zinc-500">{m.summary}</p>}
            {m.items.length > 0 && <div className={cn("flex flex-col gap-1.5", m.summary.trim() && "mt-2")}>
              {m.items.slice(0, 3).map(it => <div key={it.id} className="flex min-w-0 items-start gap-2 text-[13px]">
                <span className="mt-2 size-1.5 shrink-0 rounded-full" style={{ backgroundColor: statusColors[it.status] ?? statusColors["进行中"] }} aria-hidden="true" />
                <div className="min-w-0"><p className="truncate font-medium">{firstLine(it.title)}</p><p className="line-clamp-2 text-xs text-zinc-500">{firstLine(it.done)}</p></div>
              </div>)}
              {m.items.length > 3 && <p className="text-xs text-zinc-500">… 共 {m.items.length} 项</p>}
            </div>}
            {!m.items.length && !m.summary.trim() && <p className="text-[13px] text-zinc-500">本周尚无汇报事项</p>}
          </div>
          <span className="text-[12.5px] text-zinc-500 group-hover:text-primary-deep">查看周报 →</span>
        </button>
      })}
    </div>
  </section>
}
