/*
 * 小组工作看板（方案 §11 商务工作台）：首页即工作台
 * 页头 + 数字行（栏线分隔，未填齐琥珀托底）+ 本周需关注 + 工作类目分布/成员事项分布
 * + 成员入口（栏线行式，整行可点击下钻）。零卡片零投影，hairline 分区。
 */
import { useEffect } from "react"
import { CatDot } from "@/components/CatChip"
import { StatusBadge } from "@/components/StatusBadge"
import { Skeleton } from "@/components/ui/skeleton"
import { useBoard } from "@/store"
import { firstLine } from "@/lib/format"
import { cn } from "@/lib/utils"

/* 区块小标题 */
function SectionHead({ zh, note }: { zh: string; note?: string }) {
  return (
    <div className="flex items-baseline gap-2 pb-3">
      <span className="text-[12px] font-semibold tracking-[0.14em] text-zinc-500">{zh}</span>
      {note && <span className="text-xs text-zinc-400">{note}</span>}
    </div>
  )
}

const DOT: Record<string, string> = {
  已完成: "#15803D",
  进行中: "#A1A1AA",
  停滞: "#B45309",
}

export function DashboardPage() {
  const { board, boardError, weekId, setRoute, me } = useBoard()

  useEffect(() => {
    if (board) document.title = `小组看板 · ${board.week.label} 周`
  }, [board])

  if (boardError && !board) {
    return <div className="py-20 text-center text-sm text-zinc-400">{boardError}</div>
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
        "flex w-full flex-wrap items-center gap-x-3 gap-y-1 py-3 text-left",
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
      <span className="ml-auto text-[12.5px] text-zinc-400">查看周报 →</span>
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
      <div
        key={m.id}
        role="button"
        tabIndex={0}
        onClick={() => goMember(m.id)}
        onKeyDown={(e) => e.key === "Enter" && goMember(m.id)}
        className={cn(
          "flex cursor-pointer items-center gap-3 border-t border-dashed border-border py-2.5",
          i === board.members.length - 1 && "border-b"
        )}
      >
        <span className={cn("w-[120px] flex-none text-[13px]", !total && "text-zinc-400")}>
          {m.name}
        </span>
        {total ? (
          <span className="flex h-[5px] flex-1 overflow-hidden rounded-sm bg-zinc-200">
            <i style={{ width: pct(c("已完成")), background: "#15803D" }} />
            <i style={{ width: pct(c("进行中")), background: "#D4D4D8" }} />
            <i style={{ width: pct(c("停滞")), background: "#B45309" }} />
          </span>
        ) : (
          <span className="text-[12px] text-zinc-400">未填写</span>
        )}
        <span
          className={cn(
            "num w-6 flex-none text-right text-[13px] font-semibold",
            !total && "text-zinc-400"
          )}
        >
          {total || "–"}
        </span>
      </div>
    )
  })

  /* 成员入口（栏线行式，整行可点击） */
  const bylines = board.members.map((m) => {
    const top = m.items.slice(0, 3)
    return (
      <div
        key={m.id}
        role="button"
        tabIndex={0}
        onClick={() => goMember(m.id)}
        onKeyDown={(e) => e.key === "Enter" && goMember(m.id)}
        className="group grid cursor-pointer items-baseline gap-x-7 gap-y-2 py-5 sm:grid-cols-[150px_1fr_auto]"
      >
        <div>
          <div className={cn("text-[16px] font-bold", !m.filled && "text-zinc-400")}>
            {m.name}
            {m.id === me?.id && (
              <span className="ml-1.5 rounded-full bg-zinc-100 px-1.5 py-px align-middle text-[10px] font-medium text-zinc-500">
                我
              </span>
            )}
          </div>
          <div className="mt-1 text-[11.5px] text-zinc-400">
            {m.filled ? `本周 ${m.items.length} 项` : "本周未填写"}
          </div>
        </div>
        {m.filled ? (
          <div className="min-w-0">
            {m.summary && (
              <div className="line-clamp-2 text-[13px] leading-[1.75] whitespace-pre-line text-zinc-500">
                {m.summary}
              </div>
            )}
            <div className="mt-2 flex flex-col gap-1.5">
              {top.map((it) => (
                <div key={it.id} className="flex min-w-0 items-center gap-2 text-[13px]">
                  <span
                    className="size-1.5 flex-none rounded-full"
                    style={{ background: DOT[it.status] ?? DOT["进行中"] }}
                  />
                  <span className="truncate">{firstLine(it.title)}</span>
                </div>
              ))}
              {m.items.length > 3 && (
                <div className="text-[12px] text-zinc-400">… 共 {m.items.length} 项</div>
              )}
            </div>
          </div>
        ) : (
          <div className="text-[13px] text-zinc-400">
            {m.id === me?.id
              ? "本周还没有汇报事项，去填写你的周报 →"
              : "本周尚无汇报事项"}
            {m.summary && (
              <div className="mt-0.5 text-xs text-zinc-400">
                已写总述，但有效事项为 0，不计入已填写
              </div>
            )}
          </div>
        )}
        <div className="text-[12.5px] text-zinc-500 group-hover:text-primary-deep">
          {m.filled ? "查看周报 →" : "查看 →"}
        </div>
      </div>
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
            {stats.totalMembers} 人已填写
          </div>
        </div>
      </div>

      {/* 页头 */}
      <div className="no-print flex flex-wrap items-end justify-between gap-3 pb-5">
        <div>
          <h1 className="text-xl font-bold">小组工作看板</h1>
          <div className="mt-1 text-[13px] text-zinc-500">
            仅统计本周已保存的有效事项 · 点击成员行查看个人周报
          </div>
        </div>
        {notFilled > 0 && (
          <span className="num rounded-full bg-status-stop-soft px-2.5 py-1 text-[13px] font-medium text-status-stop">
            {stats.filledMembers} / {stats.totalMembers} 人已填写
          </span>
        )}
      </div>

      {/* 数字行 */}
      <section className="no-print grid grid-cols-2 border-y border-border sm:grid-cols-5">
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
            "py-6 text-center sm:border-l sm:border-border sm:py-7",
            notFilled > 0 && "bg-status-stop-soft"
          )}
        >
          <div className="num text-[38px] leading-none font-bold sm:text-[44px]">
            {stats.filledMembers}
            <small className="text-[20px] font-normal text-zinc-400">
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
            人已填写
          </div>
        </div>
      </section>

      {/* 本周需关注 */}
      <section className="no-print">
        <div className="pt-6">
          <SectionHead zh="本周需关注" note="停滞或有卡点的事项" />
        </div>
        {attentionRows.length ? (
          <div className="pb-2">{attentionRows}</div>
        ) : (
          <div className="py-5 text-center text-[13px] text-zinc-400">
            本周没有停滞或有卡点的事项
          </div>
        )}
      </section>

      {/* 工作类目分布 / 成员事项分布 */}
      <section className="no-print grid gap-x-12 border-t border-border sm:grid-cols-2">
        <div>
          <h3 className="pt-5 pb-3 text-[12px] font-semibold tracking-[0.14em] text-zinc-500">
            工作类目分布
          </h3>
          {stats.byCategory.length ? (
            catRows
          ) : (
            <div className="border-t border-dashed border-border py-5 text-center text-[13px] text-zinc-400">
              本周暂无事项
            </div>
          )}
        </div>
        <div>
          <h3 className="pt-5 pb-3 text-[12px] font-semibold tracking-[0.14em] text-zinc-500">
            成员事项分布
            <span className="ml-2 text-xs font-normal tracking-normal text-zinc-400">
              条数不代表投入时长
            </span>
          </h3>
          {memberRows}
        </div>
      </section>

      {/* 成员入口 */}
      <section className="no-print">
        <div className="pt-6">
          <SectionHead zh="成员入口" />
        </div>
        <div className="divide-y divide-border border-b border-border">{bylines}</div>
      </section>

      <div className="no-print mt-8 text-center text-xs text-zinc-400">
        每周一（北京时间）自动创建空白新周 · 事项保存后全组可见
      </div>
    </div>
  )
}

function BoardSkeleton() {
  return (
    <div>
      <div className="pt-6 pb-5">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="mt-2 h-4 w-72" />
      </div>
      <div className="grid grid-cols-2 gap-4 border-y border-border py-8 sm:grid-cols-5">
        {Array.from({ length: 5 }).map((_, i) => (
          <Skeleton key={i} className="mx-auto h-10 w-14" />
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
        {Array.from({ length: 4 }).map((_, i) => (
          <Skeleton key={i} className="h-14 w-full" />
        ))}
      </div>
    </div>
  )
}
