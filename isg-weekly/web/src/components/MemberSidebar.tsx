import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { StatusBadge } from "@/components/StatusBadge"
import { fmtBeijing, firstLine } from "@/lib/format"
import type { Item } from "@/types"

/* 概览和目录使用当前周真实事项，与正文保持同一汇报顺序。 */
export function MemberSidebar({
  items,
  updated,
  onSelectItem,
}: {
  items: Item[]
  updated: string
  onSelectItem: (id: number) => void
}) {
  const blocked = items.filter((item) => item.block.trim())

  return (
    <aside aria-label="周报概览与导航" className="no-print min-w-0 space-y-4 lg:sticky lg:top-[131px] lg:self-start">
      <Card className="gap-0 rounded-lg py-0 shadow-none">
        <CardHeader className="grid-rows-1 border-b border-border px-5 py-4">
          <CardTitle className="text-[13px] leading-5"><h2>本周概览</h2></CardTitle>
        </CardHeader>
        <CardContent className="px-5 py-5">
          <div className="flex items-baseline gap-2">
            <span className="num text-[28px] leading-8 font-semibold tracking-tight">{items.length}</span>
            <span className="text-[13px] text-zinc-500">项工作事项</span>
          </div>
          <dl className="mt-4 space-y-3">
            {["进行中", "已完成", "停滞"].map((status) => (
              <div key={status} className="flex items-center justify-between">
                <dt><StatusBadge status={status} /></dt>
                <dd className="num text-[13px] font-medium">{items.filter((item) => item.status === status).length}</dd>
              </div>
            ))}
          </dl>
          {blocked.length > 0 && (
            <button
              type="button"
              className="mt-4 flex w-full items-center justify-between rounded-md bg-status-stop-soft px-3 py-2 text-[13px] text-status-stop outline-none transition-colors hover:bg-amber-100 focus-visible:ring-2 focus-visible:ring-ring/50"
              onClick={() => onSelectItem(blocked[0].id)}
            >
              <span>有卡点的事项</span>
              <span className="num font-semibold">{blocked.length} 项 →</span>
            </button>
          )}
        </CardContent>
        <div className="border-t border-border px-5 py-4">
          <div className="text-xs text-zinc-500">最后更新</div>
          <div className="num mt-1 text-[13px]">{updated ? fmtBeijing(updated) : "尚未保存周报"}</div>
        </div>
      </Card>

      <Card className="gap-0 rounded-lg py-0 shadow-none">
        <CardHeader className="grid-rows-1 border-b border-border px-5 py-4">
          <CardTitle className="text-[13px] leading-5"><h2>事项导航</h2></CardTitle>
        </CardHeader>
        <CardContent className="px-3 py-3">
          {items.length ? (
            <nav aria-label="本周事项导航" className="max-h-[360px] overflow-y-auto">
              {items.map((item, index) => (
                <button
                  key={item.id}
                  type="button"
                  className="group flex w-full items-start gap-2.5 rounded-md px-2 py-2 text-left outline-none transition-colors hover:bg-zinc-100 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring/50"
                  onClick={() => onSelectItem(item.id)}
                >
                  <span className="num flex size-5 shrink-0 items-center justify-center rounded bg-zinc-100 text-[11px] font-medium text-zinc-500 group-hover:bg-zinc-200">{index + 1}</span>
                  <span className="min-w-0 flex-1 text-[13px] leading-5 text-zinc-600 group-hover:text-foreground">{firstLine(item.title)}</span>
                </button>
              ))}
            </nav>
          ) : (
            <p className="px-2 py-2 text-[13px] text-zinc-500">保存事项后，会在这里显示目录。</p>
          )}
        </CardContent>
      </Card>
    </aside>
  )
}
