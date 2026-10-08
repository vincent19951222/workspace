/*
 * 小组工作看板（方案 §11 商务工作台）：首页即工作台
 * 页头 + 事项统计与分布（默认展开）+ 成员概览 + 本周需关注。
 * 成员完整周报通过概览入口或顶部姓名菜单查看。
 */
import { useEffect } from "react"
import { CaretDown, ChartBar } from "@phosphor-icons/react"
import { CatDot } from "@/components/CatChip"
import { StatusBadge } from "@/components/StatusBadge"
import { Skeleton } from "@/components/ui/skeleton"
import { PageHeader, PageHeaderSkeleton } from "@/components/PageHeader"
import { useBoard } from "@/store"
import { firstLine } from "@/lib/format"
import { cn } from "@/lib/utils"
import { Button } from "@/components/ui/button"
import { MemberOverview } from "@/components/MemberOverview"

/* 区块小标题 */
function SectionHead({ zh, note }: { zh: string; note?: string }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 pb-3">
      <h2 className="text-[12px] font-semibold tracking-[0.08em] text-zinc-500">{zh}</h2>
      {note && <span className="text-xs text-zinc-500">{note}</span>}
    </div>
  )
}

export function DashboardPage() {
  const { board, boardError, weekId, setRoute, me, writeMyReport } = useBoard()

  useEffect(() => {
    if (board) document.title = `小组看板 · ${board.week.label} 周`
  }, [board])

  if (boardError && !board) {
    return <div className="py-20 text-center text-sm text-zinc-500">{boardError}</div>
  }
  if (!board) return <BoardSkeleton />

  const { week, stats } = board
  const sc = stats.statusCounts
  const notFilled = stats.totalMembers - stats.filledMembers
  const goMember = (mid: number) => weekId != null && setRoute(weekId, mid)

  /* 数字行（5 格：本周事项/已完成/进行中/停滞/人已填写） */
  const figures: { n: number; label: string; cls?: string }[] = [
    { n: stats.itemCount, label: "本周事项" },
    { n: sc["已完成"] ?? 0, label: "已完成", cls: "text-[#15803D]" },
    { n: sc["进行中"] ?? 0, label: "进行中" },
    { n: sc["停滞"] ?? 0, label: "停滞", cls: "text-[#B45309]" },
  ]

  /* 本周需关注：停滞 或 有卡点（服务端已去重），可下钻 */
  const catById = (id: number) =>
    board.cats.find((c) => c.id === id) || { id: 0, name: "未分类", color: "#52525B" }
  const attentionRows = stats.attention.map((a, i) => (
    <button
      key={a.id}
      type="button"
      onClick={() => goMember(a.user_id)}
      className={cn(
        "flex w-full flex-wrap items-center gap-x-3 gap-y-1 rounded-md py-3 text-left outline-none transition-colors hover:bg-zinc-50 focus-visible:ring-2 focus-visible:ring-ring/50",
        i > 0 && "border-t border-dashed border-border"
      )}
    >
      <StatusBadge status={a.status} />
      <span className="text-[14px] font-semibold">{firstLine(a.title)}</span>
      <span
        className="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 font-sans text-xs font-medium"
        style={{
          backgroundColor: `color-mix(in srgb, ${catById(a.cat_id).color} 11%, white)`,
          color: catById(a.cat_id).color,
        }}
      >
        {a.cat_name}
      </span>
      <span className="text-[12.5px] text-zinc-500">
        {a.user_name}
        {a.block && <> · 卡点：{firstLine(a.block)}</>}
      </span>
      <span className="ml-auto text-[12.5px] text-zinc-500">查看周报 →</span>
    </button>
  ))

  /* 工作类目分布（墨色条 + 8px 色点） */
  const maxCat = Math.max(1, ...stats.byCategory.map((c) => c.count))
  const catRows = stats.byCategory.map((c, i) => (
    <div
      key={c.id}
      className={cn(
        "flex items-center gap-3 border-t border-dashed border-border py-2.5",
        i === stats.byCategory.length - 1 && "border-b"
      )}
    >
      <span className="flex w-[120px] flex-none items-center gap-2 text-[13px]">
        <CatDot color={c.color} />
        {c.name}
      </span>
      <span className="h-[3px] flex-1 overflow-hidden rounded-sm bg-zinc-200">
        <span
          className="block h-full rounded-sm bg-zinc-900"
          style={{ width: `${Math.round((c.count / maxCat) * 100)}%` }}
        />
      </span>
      <span className="num w-6 flex-none text-right text-[13px] font-semibold">{c.count}</span>
    </div>
  ))

  /* 成员事项分布（三段堆叠条） */
  const memberRows = board.members.map((m, i) => {
    const c = (st: string) => m.items.filter((x) => x.status === st).length
    const total = m.items.length
    const pct = (n: number) => `${(n / total) * 100}%`
    return (
      <button
        key={m.id}
        type="button"
        onClick={() => goMember(m.id)}
        className={cn(
          "flex w-full items-center gap-3 border-t border-dashed border-border py-2.5 text-left outline-none transition-colors hover:bg-zinc-50 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring/50",
          i === board.members.length - 1 && "border-b"
        )}
      >
        <span className={cn("w-[120px] flex-none text-[13px]", !total && "text-zinc-500")}>
          {m.name}
        </span>
        {total ? (
          <span className="flex h-[5px] flex-1 overflow-hidden rounded-sm bg-zinc-200">
            <i style={{ width: pct(c("已完成")), background: "#15803D" }} />
            <i style={{ width: pct(c("进行中")), background: "#D4D4D8" }} />
            <i style={{ width: pct(c("停滞")), background: "#B45309" }} />
          </span>
        ) : (
          <span className="flex-1 text-[12px] text-zinc-500">{m.summary.trim() ? "仅总述" : "未填写"}</span>
        )}
        <span
          className={cn(
            "num w-6 flex-none text-right text-[13px] font-semibold",
            !total && "text-zinc-500"
          )}
        >
          {total || "-"}
        </span>
      </button>
    )
  })

  return (
    <div>
      {/* 打印题头（导出 PDF 用） */}
      <div className="print-only hidden">
        <div className="print-title">
          <div className="t">信息系统组工作看板</div>
          <div className="s num">
            {week.label} 周 · {stats.itemCount} 项事项 · {stats.filledMembers}/
            {stats.totalMembers} 人有事项
          </div>
        </div>
      </div>

      {/* 页头 */}
      <PageHeader
        title="小组工作看板"
        description="查看全组事项统计、成员进展与卡点 · 点击成员概览查看完整周报"
        actions={<>
          <Button onClick={() => void writeMyReport()}>写我的本周周报</Button>
          {notFilled > 0 && (
          <span className="num rounded-full bg-status-stop-soft px-2.5 py-1 text-[13px] font-medium text-status-stop">
            {stats.filledMembers} / {stats.totalMembers} 人有事项
          </span>
          )}
        </>}
      />

      <details open className="group no-print mt-6 rounded-lg border border-zinc-300 bg-card">
        <summary className="flex cursor-pointer list-none items-center gap-2.5 rounded-lg bg-zinc-50 px-4 py-4 text-sm font-semibold outline-none transition-colors hover:bg-zinc-100 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring group-open:rounded-b-none group-open:border-b group-open:border-border sm:px-6 [&::-webkit-details-marker]:hidden">
          <ChartBar size={18} weight="bold" className="shrink-0 text-primary" aria-hidden="true" />
          <span>查看事项统计与分布</span>
          <span className="ml-auto flex shrink-0 items-center gap-1.5 text-xs font-normal text-zinc-500">
            <span className="hidden group-open:inline">收起</span>
            <span className="group-open:hidden">展开</span>
            <CaretDown size={14} className="group-open:rotate-180" aria-hidden="true" />
          </span>
        </summary>
      {/* 数字行 */}
      <section className="no-print grid grid-cols-2 border-b border-border sm:grid-cols-5">
        {figures.map((f, i) => (
          <div
            key={f.label}
            className={cn("py-6 text-center sm:py-7", i > 0 && "sm:border-l sm:border-border")}
          >
            <div className={cn("num text-[38px] leading-none font-bold sm:text-[44px]", f.cls)}>
              {f.n}
            </div>
            <div className="mt-2.5 text-[11px] tracking-[0.18em] text-zinc-500">{f.label}</div>
          </div>
        ))}
        <div
          className={cn(
            "col-span-2 border-t border-border py-6 text-center sm:col-span-1 sm:border-t-0 sm:border-l sm:py-7",
            notFilled > 0 && "bg-status-stop-soft"
          )}
        >
          <div className="num text-[38px] leading-none font-bold sm:text-[44px]">
            {stats.filledMembers}
            <small className="text-[20px] font-normal text-zinc-500">
              {" "}
              / {stats.totalMembers}
            </small>
          </div>
          <div
            className={cn(
              "mt-2.5 text-[11px] tracking-[0.18em]",
              notFilled > 0 ? "text-status-stop" : "text-zinc-500"
            )}
          >
            人有事项
          </div>
        </div>
      </section>

      {/* 工作类目分布 / 成员事项分布 */}
      <section className="no-print grid gap-x-8 gap-y-2 px-4 pb-5 sm:grid-cols-2 sm:px-6 sm:pb-6 lg:gap-x-12">
        <div>
          <h3 className="pt-5 pb-3 text-[12px] font-semibold tracking-[0.14em] text-zinc-500">
            工作类目分布
          </h3>
          {stats.byCategory.length ? (
            catRows
          ) : (
            <div className="border-t border-dashed border-border py-5 text-center text-[13px] text-zinc-500">
              本周暂无事项
            </div>
          )}
        </div>
        <div>
          <h3 className="pt-5 pb-3 text-[12px] font-semibold tracking-[0.14em] text-zinc-500">
            成员事项分布
            <span className="ml-2 text-xs font-normal tracking-normal text-zinc-500">
              条数不代表投入时长
            </span>
          </h3>
          {memberRows}
        </div>
      </section>

      </details>

      <MemberOverview members={board.members} meId={me?.id} onSelect={mid => { void goMember(mid) }} />

      {/* 本周需关注 */}
      <section className="no-print">
        <div className="pt-6">
          <SectionHead zh="本周需关注" note="停滞或有卡点的事项" />
        </div>
        {attentionRows.length ? (
          <div className="pb-2">{attentionRows}</div>
        ) : (
          <div className="py-5 text-center text-[13px] text-zinc-500">
            本周没有停滞或有卡点的事项
          </div>
        )}
      </section>

      <div className="no-print mt-8 text-xs text-zinc-500">
        每周一（北京时间）自动创建空白新周 · 事项保存后全组可见
      </div>
    </div>
  )
}

function BoardSkeleton() {
  return (
    <div>
      <PageHeaderSkeleton />
      <div className="grid grid-cols-2 border-b border-border sm:grid-cols-5">
        {Array.from({ length: 5 }).map((_, i) => (
          <div
            key={i}
            className={cn(
              "py-6 sm:py-7",
              i > 0 && "sm:border-l sm:border-border",
              i === 4 && "col-span-2 border-t border-border sm:col-span-1 sm:border-t-0"
            )}
          >
            <Skeleton className="mx-auto h-[38px] w-14 sm:h-11" />
            <Skeleton className="mx-auto mt-2.5 h-[19px] w-16" />
          </div>
        ))}
      </div>
      <Skeleton className="mt-6 h-4 w-40" />
      <Skeleton className="mt-4 h-8 w-full max-w-md" />
      <div className="mt-6 grid gap-x-12 border-t border-border sm:grid-cols-2">
        <Skeleton className="mt-5 h-36 w-full" />
        <Skeleton className="mt-5 h-36 w-full" />
      </div>
      <Skeleton className="mt-8 h-4 w-32" />
      <div className="mt-4 grid gap-5">
        {Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} className="h-14 w-full" />)}
      </div>
    </div>
  )
}
