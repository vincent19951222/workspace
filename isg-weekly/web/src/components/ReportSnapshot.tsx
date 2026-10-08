import { CaretDown, ChartBar } from "@phosphor-icons/react"
import { CatChip, CatDot } from "@/components/CatChip"
import { StatusBadge } from "@/components/StatusBadge"
import { Card, CardContent, CardHeader } from "@/components/ui/card"
import { fmtBeijing } from "@/lib/format"
import { orderMembers } from "@/lib/memberOrder"
import { cn } from "@/lib/utils"
import type { Board, Category, Item, Member } from "@/types"

const container = "mx-auto max-w-[1400px] px-4 md:px-6 lg:px-10"
const linkClass = "rounded-md px-3 py-2 text-sm whitespace-nowrap outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
const statusColors: Record<string, string> = { 已完成: "#15803D", 进行中: "#D4D4D8", 停滞: "#B45309" }

/** 只读快照：没有 store、请求或编辑行为，所有文本由 React 转义。 */
export function ReportSnapshot({ board, exportedAt }: { board: Board; exportedAt: string }) {
  const members = orderMembers(board.members)
  return <div className="min-h-dvh bg-background [overflow-wrap:anywhere]">
    <header className="snapshot-header sticky top-0 z-30 border-b border-border bg-background">
      <div className={cn(container, "flex flex-wrap items-center justify-between gap-3 py-3")}>
        <div className="flex items-center gap-2.5">
          <div className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-primary text-[15px] font-bold text-white">周</div>
          <div><div className="text-[13px] font-bold">信息系统组</div><div className="text-[11px] text-zinc-500">周报汇报</div></div>
        </div>
        <div className="text-sm font-semibold">{board.week.label} 周</div>
      </div>
      <nav aria-label="汇报目录" className={cn(container, "flex items-center gap-1 overflow-x-auto py-1")}>
        <a className={linkClass} href="#statistics">小组统计</a>
        {members.map(m => <a key={m.id} className={linkClass} href={`#member-${m.id}`}>{m.name}</a>)}
      </nav>
    </header>
    <main className={cn(container, "py-6 sm:py-8")}>
      <section id="group-report" data-group="true" className="snapshot-part" aria-label="小组统计">
      <header className="border-b border-border pb-6">
        <h1 className="text-2xl leading-8 font-semibold tracking-tight">小组工作汇报</h1>
        <p className="mt-2 text-[13px] text-zinc-500">{board.week.label} 周 · {board.stats.itemCount} 项事项 · {board.stats.filledMembers} / {board.stats.totalMembers} 人有事项</p>
        <p className="mt-2 text-xs text-zinc-500">已保存数据快照 · 导出于 {fmtBeijing(exportedAt)}（北京时间）· 后续修改不会自动同步</p>
      </header>
      <Statistics board={board} members={members} />
      <section id="attention" aria-labelledby="attention-title" className="snapshot-section mt-8">
        <h2 id="attention-title" className="text-base font-semibold">本周需关注</h2>
        <p className="mt-1 text-xs text-zinc-500">所选周停滞或有卡点的事项 · 点击定位到具体事项</p>
        {board.stats.attention.length ? <div className="mt-4 divide-y divide-border rounded-lg border border-border">
          {board.stats.attention.map(a => <a key={a.id} href={`#item-${a.id}`} className="flex flex-wrap items-start gap-2.5 px-4 py-4 outline-none hover:bg-zinc-50 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring sm:px-6">
            <StatusBadge status={a.status} />
            <span className="min-w-0 flex-1 basis-48"><span className="block text-sm font-semibold whitespace-pre-wrap">{a.title}</span><span className="mt-1 block text-xs text-zinc-500">{a.user_name} · {a.cat_name}</span>
              {a.block.trim() && <span className="mt-2 block text-sm whitespace-pre-wrap text-status-stop">卡点：{a.block}</span>}
            </span>
            <span className="text-xs text-zinc-500">查看事项 →</span>
          </a>)}
        </div> : <p className="mt-4 rounded-lg border border-border px-4 py-6 text-center text-sm text-zinc-500">本周没有停滞或有卡点的事项</p>}
      </section>
      </section>
      {members.map(m => <MemberReport key={m.id} member={m} cats={board.cats} weekLabel={board.week.label} />)}
      <footer className="mt-10 border-t border-border pt-4 text-xs text-zinc-500">信息系统组 · {board.week.label} 周 · 完整周报快照</footer>
    </main>
  </div>
}

function Statistics({ board, members }: { board: Board; members: Member[] }) {
  const { stats } = board
  const figures = [
    { n: stats.itemCount, label: "本周事项", color: "" },
    { n: stats.statusCounts["已完成"] ?? 0, label: "已完成", color: "text-status-done" },
    { n: stats.statusCounts["进行中"] ?? 0, label: "进行中", color: "" },
    { n: stats.statusCounts["停滞"] ?? 0, label: "停滞", color: "text-status-stop" },
  ]
  const maxCategory = Math.max(1, ...stats.byCategory.map(c => c.count))
  return <details id="statistics" open className="snapshot-section group mt-6 rounded-lg border border-zinc-300 bg-card">
    <summary className="flex cursor-pointer list-none items-center gap-2.5 rounded-lg bg-zinc-50 px-4 py-4 text-sm font-semibold outline-none hover:bg-zinc-100 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring group-open:rounded-b-none group-open:border-b group-open:border-border sm:px-6 [&::-webkit-details-marker]:hidden">
      <ChartBar size={18} weight="bold" className="shrink-0 text-primary" aria-hidden="true" />
      <span>查看事项统计与分布</span>
      <span className="ml-auto flex shrink-0 items-center gap-1.5 text-xs font-normal text-zinc-500"><span className="hidden group-open:inline">收起</span><span className="group-open:hidden">展开</span><CaretDown size={14} className="group-open:rotate-180" aria-hidden="true" /></span>
    </summary>
    <div className="grid grid-cols-2 border-b border-border sm:grid-cols-5">
      {figures.map((f, i) => <div key={f.label} className={cn("py-6 text-center sm:py-7", i > 0 && "sm:border-l sm:border-border")}>
        <div className={cn("num text-[38px] leading-none font-bold sm:text-[44px]", f.color)}>{f.n}</div><div className="mt-2.5 text-[11px] text-zinc-500">{f.label}</div>
      </div>)}
      <div className={cn("col-span-2 border-t border-border py-6 text-center sm:col-span-1 sm:border-t-0 sm:border-l sm:py-7", stats.filledMembers < stats.totalMembers && "bg-status-stop-soft")}>
        <div className="num text-[38px] leading-none font-bold sm:text-[44px]">{stats.filledMembers}<small className="text-[20px] font-normal text-zinc-500"> / {stats.totalMembers}</small></div><div className="mt-2.5 text-[11px] text-zinc-500">人有事项</div>
      </div>
    </div>
    <div className="grid gap-x-8 gap-y-2 px-4 pb-5 sm:grid-cols-2 sm:px-6 sm:pb-6 lg:gap-x-12">
      <div>
        <h3 className="pt-5 pb-3 text-[12px] font-semibold text-zinc-500">工作类目分布</h3>
        {stats.byCategory.length ? stats.byCategory.map(c => <div key={c.id} className="flex items-center gap-3 border-t border-dashed border-border py-2.5 last:border-b">
          <span className="flex w-[120px] shrink-0 items-start gap-2 text-[13px]"><CatDot color={c.color} className="mt-2 shrink-0" />{c.name}</span>
          <span className="h-[3px] min-w-0 flex-1 rounded-sm bg-zinc-200"><span className="block h-full rounded-sm bg-zinc-900" style={{ width: `${c.count / maxCategory * 100}%` }} /></span>
          <span className="num w-6 shrink-0 text-right text-[13px] font-semibold">{c.count}</span>
        </div>) : <p className="border-t border-dashed border-border py-5 text-center text-sm text-zinc-500">本周暂无事项</p>}
      </div>
      <div>
        <h3 className="pt-5 pb-3 text-[12px] font-semibold text-zinc-500">成员事项分布 <span className="ml-2 text-xs font-normal">条数不代表投入时长</span></h3>
        {members.map(m => <a key={m.id} href={`#member-${m.id}`} className="flex items-center gap-3 rounded-md border-t border-dashed border-border py-2.5 outline-none last:border-b hover:bg-zinc-50 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring">
          <span className="w-[120px] shrink-0 text-[13px]">{m.name}</span>
          {m.items.length ? <span className="flex h-[5px] min-w-0 flex-1 overflow-hidden rounded-sm bg-zinc-200">{Object.entries(statusColors).map(([status, color]) => <span key={status} style={{ width: `${m.items.filter(it => it.status === status).length / m.items.length * 100}%`, backgroundColor: color }} />)}</span> : <span className="min-w-0 flex-1 text-xs text-zinc-500">{m.summary.trim() ? "仅总述" : "未填写"}</span>}
          <span className="num w-6 shrink-0 text-right text-[13px] font-semibold">{m.items.length || "-"}</span>
        </a>)}
      </div>
    </div>
  </details>
}

function MemberReport({ member: m, cats, weekLabel }: { member: Member; cats: Category[]; weekLabel: string }) {
  const updated = [m.summary_updated_at, ...m.items.map(it => it.updated_at)].filter((s): s is string => !!s).sort().pop()
  const count = (status: string) => m.items.filter(it => it.status === status).length
  return <article id={`member-${m.id}`} aria-labelledby={`member-title-${m.id}`} className="snapshot-part snapshot-section">
    <header>
      <h1 id={`member-title-${m.id}`} className="text-2xl font-semibold">{m.name}</h1>
      <div className="num mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[13px] text-zinc-500"><span>{weekLabel} 周</span><span>{m.items.length} 项</span><span>{count("进行中")} 进行中</span><span>{count("已完成")} 已完成</span><span className={count("停滞") ? "text-status-stop" : ""}>{count("停滞")} 停滞</span></div>
      {updated && <p className="mt-2 text-xs text-zinc-500">最后更新：{fmtBeijing(updated)}（北京时间）</p>}
    </header>
    <div className="mt-5 grid gap-5">
      {m.summary.trim() && <Card className="gap-0 rounded-lg py-0 shadow-none"><CardHeader className="grid-rows-1 border-b border-border px-5 py-4 sm:px-6"><h4 className="text-[13px] font-semibold">本周总述</h4></CardHeader><CardContent className="px-5 py-5 sm:px-6"><p className="text-[14px] leading-[1.85] whitespace-pre-wrap">{m.summary}</p></CardContent></Card>}
      <Card className="gap-0 rounded-lg py-0 shadow-none">
        <CardHeader className="grid-rows-1 border-b border-border px-5 py-4 sm:px-6"><h4 className="text-[13px] font-semibold">本周工作事项 <span className="ml-2 text-xs font-normal text-zinc-500">按汇报顺序</span></h4></CardHeader>
        <CardContent className="p-0">{m.items.length ? m.items.map((it, i) => <ReportItem key={it.id} item={it} index={i} cat={cats.find(c => c.id === it.cat_id)} />) : <p className="px-5 py-10 text-center text-sm text-zinc-500">本周尚无汇报事项</p>}</CardContent>
      </Card>
    </div>
  </article>
}

function ReportItem({ item: it, index, cat }: { item: Item; index: number; cat?: Category }) {
  return <article id={`item-${it.id}`} tabIndex={-1} className="snapshot-section border-b border-border px-5 py-5 outline-none last:border-b-0 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring sm:px-6">
    <div className="grid grid-cols-[24px_minmax(0,1fr)] items-start gap-3">
      <span className="num flex size-6 items-center justify-center rounded-md bg-zinc-100 text-xs text-zinc-500">{index + 1}</span>
      <div className="min-w-0">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <h5 className="min-w-0 flex-1 basis-52 text-[15px] leading-6 font-semibold whitespace-pre-wrap"><CatChip name={cat?.name ?? "未分类"} color={cat?.color ?? "#52525B"} className="mr-2 max-w-full align-top whitespace-normal" />{it.title}</h5>
          <div className="flex items-center gap-2"><StatusBadge status={it.status} />{it.progress !== null && <span className="num rounded-full bg-zinc-100 px-2 py-0.5 text-xs text-zinc-600">{it.progress}%</span>}</div>
        </div>
        <div className="mt-3"><h6 className="text-[11px] font-semibold text-zinc-500">本周工作内容和进展</h6><p className="mt-1.5 text-[14px] leading-[1.8] whitespace-pre-wrap">{it.done}</p></div>
        {it.block.trim() && <div className="mt-3 rounded-md border border-[#EBD9B4] bg-status-stop-soft px-4 py-3"><h6 className="text-[11px] font-semibold text-status-stop">卡点和风险</h6><p className="mt-1 text-[14px] leading-[1.8] whitespace-pre-wrap">{it.block}</p></div>}
        {it.next.trim() && <div className="mt-3"><h6 className="text-[11px] font-semibold text-zinc-500">下周工作计划</h6><p className="mt-1.5 text-[14px] leading-[1.8] whitespace-pre-wrap">{it.next}</p></div>}
        {it.updated_at && <p className="mt-3 text-xs text-zinc-500">最近更新：{fmtBeijing(it.updated_at)}（北京时间）</p>}
      </div>
    </div>
  </article>
}
