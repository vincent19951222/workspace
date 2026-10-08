/*
 * 个人周报页（方案 §11 商务工作台）：阅读态为商务文档式
 * 姓名大标题 + 周与 KPI 行 + 操作按钮 + 总述 + 事项（1/2/3 数字徽章编号、
 * 类目 chip、状态徽章、琥珀卡点块、栏线分隔）。
 * 编辑模式维持 shadcn 形态：总述 textarea + 明确保存、dnd-kit 拖拽 + 上移/下移、
 * 逐条编辑/删除（AlertDialog）、＋新增事项、历史草稿区。
 */
import { useEffect, useRef, useState } from "react"
import {
  DndContext,
  closestCenter,
  type DragEndEvent,
  KeyboardSensor, PointerSensor, useSensor, useSensors,
} from "@dnd-kit/core"
import {
  SortableContext,
  arrayMove,
  useSortable,
  verticalListSortingStrategy,
  sortableKeyboardCoordinates,
} from "@dnd-kit/sortable"
import { CSS } from "@dnd-kit/utilities"
import {
  ArrowDown,
  ArrowUp,
  DotsSixVertical,
  Plus,
} from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { MemberSidebar } from "@/components/MemberSidebar"
import { CatChip } from "@/components/CatChip"
import { StatusBadge } from "@/components/StatusBadge"
import { Skeleton } from "@/components/ui/skeleton"
import { PageHeader, PageHeaderSkeleton } from "@/components/PageHeader"
import { toast } from "@/components/ui/sonner"
import { api } from "@/lib/api"
import { firstLine, fmtBeijing, currentMonday } from "@/lib/format"
import type { Item, Member, Board } from "@/types"
import { useBoard } from "@/store"
import { useModals } from "@/components/modal-context"
import { useConfirm } from "@/components/ConfirmDialog"
import { cn } from "@/lib/utils"
import { useDraft } from "@/components/UnsavedChanges"
import { ContinuationsModal } from "@/components/ContinuationsModal"

export function MemberPage() {
  const { board, boardError, view, me, editMode, toggleEdit, weekId, setRoute, refreshBoard, reorderLocal } =
    useBoard()
  const modals = useModals()
  const confirm = useConfirm()

  const m = board?.members.find((mm) => mm.id === +view)

  useEffect(() => {
    if (board && m) document.title = `${m.name} · ${board.week.label} 周`
  }, [board, m])

  /* 成员不存在（如被移除）时回退到小组看板，与一期一致 */
  useEffect(() => {
    if (board && !m && weekId != null) setRoute(weekId, "all")
  }, [board, m, weekId, setRoute])

  if (boardError && !board) {
    return <div className="py-20 text-center text-sm text-zinc-500">{boardError}</div>
  }
  if (!board || !m) return <MemberSkeleton />

  return (
    <MemberView
      key={`${board.week.id}:${m.id}`}
      m={m}
      weekLabel={board.week.label}
      targetWeekId={board.week.id}
      isMe={m.id === me?.id}
      editing={m.id === me?.id && editMode}
      cats={board.cats}
      onToggleEdit={toggleEdit}
      onRefresh={() => refreshBoard(true)}
      onOpenItem={(it) => modals.openItem(it)}
      confirm={confirm}
      reorderLocal={(ids) => reorderLocal(m.id, ids)}
    />
  )
}

function MemberView({
  m,
  weekLabel,
  targetWeekId,
  isMe,
  editing,
  cats,
  onToggleEdit,
  onRefresh,
  onOpenItem,
  confirm,
  reorderLocal,
}: {
  m: Member
  weekLabel: string
  targetWeekId: number
  isMe: boolean
  editing: boolean
  cats: { id: number; name: string; color: string }[]
  onToggleEdit: () => Promise<void>
  onRefresh: () => Promise<boolean>
  onOpenItem: (it?: Item | null) => void
  confirm: (title: string, text: string) => Promise<boolean>
  reorderLocal: (ids: number[]) => void
}) {
  const weekId = targetWeekId
  const { board, weeks, setRoute } = useBoard()
  const modals = useModals()
  const historical = board?.week.date_anchor !== currentMonday()
  const current = weeks.find(w => w.date_anchor === currentMonday())
  const [continuationsOpen, setContinuationsOpen] = useState(false)
  const [summary, setSummary] = useState(m.summary)
  const [savedSummary, setSavedSummary] = useState(m.summary)
  const [summaryExpanded, setSummaryExpanded] = useState(false)
  const dirtySummary = summary !== savedSummary
  const [savingSummary, setSavingSummary] = useState(false)
  const summaryBusy = useRef(false)
  const [ordering, setOrdering] = useState(false)
  const orderBusy = useRef(false)
  const [deleting, setDeleting] = useState(false)
  const deleteBusy = useRef(false)
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 8 } }), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }))
  const toggleBusy = useRef(false)

  useEffect(() => {
    if (!dirtySummary) { setSummary(m.summary); setSavedSummary(m.summary) }
  }, [m.summary])

  const catById = (id: number) =>
    cats.find((c) => c.id === id) || { id: 0, name: "未分类", color: "#52525B" }

  const cnt = (st: string) => m.items.filter((i) => i.status === st).length
  const blockedN = m.items.filter((i) => String(i.block || "").trim() !== "").length
  const stamps = [...m.items.map((i) => i.updated_at).filter(Boolean)]
  if (m.summary_updated_at) stamps.push(m.summary_updated_at)
  const updated = stamps.length ? stamps.sort().pop()! : ""

  /* ---------- 排序：本地即时重排 + 自动保存 ---------- */
  const ids = m.items.map((i) => i.id)
  const commitOrder = async (newIds: number[]) => {
    if (orderBusy.current) return
    orderBusy.current = true
    setOrdering(true)
    reorderLocal(newIds)
    try {
      await api(`/api/weeks/${weekId}/items/order`, { method: "PUT", body: { ids: newIds } })
      if (!await onRefresh()) toast("排序已保存，页面刷新失败，请重试刷新")
    } catch (e) {
      toast("排序保存失败：" + (e instanceof Error ? e.message : String(e)))
      await onRefresh()
    } finally { orderBusy.current = false; setOrdering(false) }
  }
  const onDragEnd = (e: DragEndEvent) => {
    const { active, over } = e
    if (!over || active.id === over.id) return
    const from = ids.indexOf(+active.id)
    const to = ids.indexOf(+over.id)
    if (from < 0 || to < 0) return
    commitOrder(arrayMove(ids, from, to))
  }
  const moveItem = (id: number, delta: number) => {
    const from = ids.indexOf(id)
    const to = from + delta
    if (from < 0 || to < 0 || to >= ids.length) return
    commitOrder(arrayMove(ids, from, to))
  }

  const saveSummary = async (): Promise<boolean> => {
    if (summaryBusy.current) return false
    summaryBusy.current = true
    setSavingSummary(true)
    try {
      await api(`/api/weeks/${weekId}/entry`, { method: "PUT", body: { summary } })
      setSavedSummary(summary)
      toast(await onRefresh() ? "总述已保存" : "已保存，页面刷新失败，请点击刷新重试")
      return true
    } catch (e) {
      toast("保存失败：" + (e instanceof Error ? e.message : String(e)))
      return false
    } finally {
      setSavingSummary(false)
      summaryBusy.current = false
    }
  }
  useDraft("summary", { dirty: editing && dirtySummary, busy: savingSummary, save: saveSummary, discard: () => setSummary(savedSummary) })
  useDraft("automatic-save", { dirty: false, busy: ordering || deleting, save: async () => false, discard: () => {} })

  const continueToCurrent = async (source: Item) => {
    if (!current || !source.task_id || !await setRoute(current.id, m.id, true)) return
    try {
      const latest = await api<Board>(`/api/weeks/${current.id}/board`)
      const member = latest.members.find(member => member.id === m.id)
      const existing = [...member?.items ?? [], ...member?.drafts ?? []].find(item => item.task_id === source.task_id)
      if (existing) modals.openItem(existing)
      else modals.openContinuation({ source, week: current, sourceLabel: weekLabel })
    } catch (e) { toast("打开续写失败：" + (e instanceof Error ? e.message : String(e))) }
  }

  const delItem = async (it: Item) => {
    if (deleteBusy.current) return
    if (!(await confirm("删除事项", `确认删除「${firstLine(it.title) || "无标题"}」？\n删除后不可恢复。`))) return
    deleteBusy.current = true; setDeleting(true)
    try {
      await api(`/api/items/${it.id}`, { method: "DELETE" })
      toast(await onRefresh() ? "已删除" : "已删除，页面刷新失败，请重试刷新")
    } catch (e) {
      toast("删除失败：" + (e instanceof Error ? e.message : String(e)))
    } finally { deleteBusy.current = false; setDeleting(false) }
  }

  const delDraft = async (d: Item) => {
    if (deleteBusy.current) return
    if (
      !(await confirm(
        "删除历史草稿",
        `确认删除「${firstLine(d.title) || "无标题"}」？\n该记录不计入统计，删除后不可恢复。`
      ))
    )
      return
    deleteBusy.current = true; setDeleting(true)
    try {
      await api(`/api/items/${d.id}`, { method: "DELETE" })
      toast(await onRefresh() ? "已删除" : "已删除，页面刷新失败，请重试刷新")
    } catch (e) {
      toast("删除失败：" + (e instanceof Error ? e.message : String(e)))
    } finally { deleteBusy.current = false; setDeleting(false) }
  }

  const handleToggleEdit = async () => {
    if (toggleBusy.current) return
    toggleBusy.current = true
    try { await onToggleEdit() }
    finally { toggleBusy.current = false }
  }

  const itemsHtml = m.items.length ? (
    <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd}>
      <SortableContext items={ids} strategy={verticalListSortingStrategy}>
        <div>
          {m.items.map((it, i) => (
            <ArticleEntry
              key={it.id}
              it={it}
              index={i}
              total={m.items.length}
              editing={editing}
              disabled={ordering || deleting}
              onContinue={isMe && historical && current && it.task_id ? () => void continueToCurrent(it) : undefined}
              cat={catById(it.cat_id)}
              onMove={moveItem}
              onEdit={() => onOpenItem(it)}
              onDelete={() => void delItem(it)}
            />
          ))}
        </div>
      </SortableContext>
    </DndContext>
  ) : (
    <div className="px-5 py-12 text-center text-[13px] text-zinc-500">
      {isMe
        ? editing
          ? "本周还没有事项，点上方「＋ 新增事项」开始"
          : "本周还没有汇报事项。点右上「编辑周报」开始填写"
        : `${m.name} 本周尚无汇报事项`}
    </div>
  )

  const drafts = m.drafts ?? []

  const selectItem = (id: number) => {
    const entry = document.getElementById(`weekly-item-${id}`)
    entry?.scrollIntoView({ block: "start", behavior: "instant" })
    entry?.focus({ preventScroll: true })
  }

  return (
    <div>
      {/* 打印题头（导出 PDF 用） */}
      <div className="print-only hidden">
        <div className="print-title">
          <div className="t">信息系统组工作小结 · {m.name}</div>
          <div className="s num">
            {weekLabel} 周{updated ? ` · 最后更新 ${fmtBeijing(updated)}` : ""}
          </div>
        </div>
      </div>

      <article className="doc">
        {/* 页头：姓名 + 周与 KPI 行 + 操作（占满容器宽） */}
        <PageHeader
          title={
            <>
              {m.name}
              {isMe && <span className="text-[11px] leading-5 font-medium text-primary">（我）</span>}
            </>
          }
          description={
            <>
              <span>{weekLabel} 周 · {historical ? "历史周报" : "本周"}</span>
              <span><b className="font-semibold text-foreground">{m.items.length}</b> 项</span>
              <span>{cnt("进行中")} 进行中</span>
              <span>{cnt("已完成")} 已完成</span>
              {cnt("停滞") > 0 && <span className="text-status-stop">{cnt("停滞")} 停滞</span>}
              {blockedN > 0 && <span className="text-status-stop">{blockedN} 项有卡点</span>}
            </>
          }
          actions={
            <>
              {isMe && (
                <Button variant="outline" onClick={handleToggleEdit}>
                  {editing ? "返回阅读" : historical ? "补录／修改" : "编辑周报"}
                </Button>
              )}
            </>
          }
        />

        {/* 内容面板 + 概览侧栏，共用工作台宽度。 */}
        <div className="report-layout mt-6 grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_300px]">
          <div className="report-column grid min-w-0 gap-5">
            {/* 总述 */}
            {editing && !summary.trim() && !savedSummary.trim() && !summaryExpanded && <Button variant="ghost" className="no-print justify-self-start" onClick={() => setSummaryExpanded(true)}>添加本周概述（选填）</Button>}
            {(summary.trim() || savedSummary.trim() || (editing && summaryExpanded)) && <Card className="report-panel gap-0 rounded-lg py-0 shadow-none">
              <CardHeader className="grid-rows-1 border-b border-border px-5 py-4 sm:px-6">
                <CardTitle className="text-[13px] leading-5"><h2>{editing ? "本周总述（选填）" : "本周总述"}</h2></CardTitle>
              </CardHeader>
              <CardContent className="px-5 py-5 sm:px-6">
                {editing ? (
                  <div>
                    <Textarea
                      aria-label="本周总述"
                      rows={4}
                      value={summary}
                      disabled={savingSummary}
                      onChange={(e) => setSummary(e.target.value)}
                      placeholder="这周主要推进什么（选填，不替代事项中的具体进展）"
                    />
                    <div className="mt-2 flex flex-wrap items-center gap-3">
                      <Button size="sm" onClick={() => void saveSummary()} disabled={savingSummary}>
                        {savingSummary ? "保存中…" : "保存总述"}
                      </Button>
                      <span className="num text-xs text-zinc-500">
                        {m.summary_updated_at
                          ? "上次保存 " + fmtBeijing(m.summary_updated_at)
                          : "尚未保存过"}
                      </span>
                    </div>
                  </div>
                ) : (
                  <p className="text-[14px] leading-[1.85] whitespace-pre-line">
                    {m.summary ? (
                      m.summary
                    ) : (
                      <span className="text-zinc-500">
                        {isMe ? "（本周未写总述）" : "（未写总述）"}
                      </span>
                    )}
                  </p>
                )}
              </CardContent>
            </Card>}

            {/* 事项列表（1/2/3 编号） */}
            <Card className="report-panel gap-0 rounded-lg py-0 shadow-none">
              <CardHeader className="no-print flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-border px-5 py-4 sm:px-6">
                <CardTitle className="text-[13px] leading-5"><h2>本周工作事项</h2></CardTitle>
                <span className="text-xs text-zinc-500">按汇报顺序</span>
                {editing && (
                  <Button size="sm" variant="outline" onClick={() => setContinuationsOpen(true)}>继续已有事项</Button>
                )}
                {editing && (
                  <span className="text-xs text-zinc-500">
                    拖住 ⋮⋮ 或用 ↑↓ 调整顺序，调整后自动保存
                  </span>
                )}
                {editing && (
                  <Button size="sm" className="ml-auto" onClick={() => onOpenItem(null)}>
                    <Plus size={14} weight="bold" />
                    新增事项
                  </Button>
                )}
              </CardHeader>
              <CardContent className="p-0">{itemsHtml}</CardContent>
            </Card>

            {/* 历史草稿（仅编辑模式，维持 shadcn 形态） */}
            {editing && drafts.length > 0 && (
              <section className="no-print mt-8">
                <div className="mb-1 flex flex-wrap items-baseline gap-2">
                  <span className="text-[12px] font-semibold tracking-[0.08em] text-zinc-500">
                    历史草稿 · {drafts.length} 条
                  </span>
                  <span className="text-xs text-zinc-500">
                    未通过保存校验的旧记录，不计入本周统计；可完善后纳入，或删除
                  </span>
                </div>
                <div className="divide-y divide-border rounded-lg border border-border">
                  {drafts.map((d) => (
                    <div key={d.id} className="flex items-center gap-2.5 px-3 py-2.5">
                      <CatChip name={catById(d.cat_id).name} color={catById(d.cat_id).color} />
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-[13px]">{firstLine(d.title) || "（无标题）"}</div>
                        <div className="truncate text-xs text-zinc-500">
                          {d.done ? firstLine(d.done) : "缺本周内容"}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="rounded-md px-2 py-1 text-xs text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-foreground"
                        onClick={() => onOpenItem(d)}
                      >
                        完善
                      </button>
                      <button
                        type="button"
                        className="rounded-md px-2 py-1 text-xs text-primary-deep transition-colors hover:bg-zinc-100"
                        onClick={() => void delDraft(d)}
                      >
                        删除
                      </button>
                    </div>
                  ))}
                </div>
              </section>
            )}
            <div className="no-print px-1 text-xs text-zinc-500">
              保存成功即对全组可见 · 历史周可由本人继续修改
            </div>
          </div>
          <MemberSidebar items={m.items} updated={updated} onSelectItem={selectItem} />
        </div>
      </article>
      {continuationsOpen && board && <ContinuationsModal week={board.week} onClose={() => setContinuationsOpen(false)} />}
    </div>
  )
}

/* ---------- 事项条目（可排序） ---------- */
function ArticleEntry({
  it,
  index,
  total,
  editing,
  cat,
  onMove,
  onEdit,
  onDelete,
  onContinue,
  disabled,
}: {
  it: Item
  index: number
  total: number
  editing: boolean
  cat: { name: string; color: string }
  onMove: (id: number, delta: number) => void
  onEdit: () => void
  onDelete: () => void
  onContinue?: () => void
  disabled: boolean
}) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } =
    useSortable({ id: it.id, disabled: !editing || disabled })

  return (
    <article
      ref={setNodeRef}
      id={`weekly-item-${it.id}`}
      tabIndex={-1}
      style={{ transform: CSS.Translate.toString(transform), transition }}
      className={cn(
        "entry scroll-mt-[144px] border-b border-border px-5 py-5 outline-none last:border-b-0 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring/50 sm:px-6",
        isDragging && "relative z-10 bg-card opacity-90 shadow-md"
      )}
    >
      <div className="grid grid-cols-[24px_minmax(0,1fr)] items-start gap-3">
        {/* 编号与类目、标题首行共用 24px 高度。 */}
        <span className="entry-number num flex size-6 items-center justify-center rounded-md bg-zinc-100 text-xs leading-6 font-medium text-zinc-500">
          {index + 1}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-2">
            <h3 className="flex min-w-0 flex-1 basis-52 items-start gap-2 text-[15px] leading-6 font-semibold whitespace-pre-line">
              <CatChip name={cat.name} color={cat.color} className="h-6 max-w-[120px] shrink-0 overflow-hidden" />
              <span className="min-w-0 flex-1">{it.title}</span>
            </h3>
            <div className="flex shrink-0 items-center gap-2">
              <StatusBadge status={it.status} className="h-6" />
              {it.progress !== null && (
                <span className="num inline-flex h-6 items-center rounded-full bg-zinc-100 px-2 text-xs font-medium text-zinc-600">
                  {it.progress}%
                </span>
              )}
            </div>
          </div>

          <div className="mt-3">
            <div className="text-[11px] font-semibold tracking-[0.12em] text-zinc-500 uppercase">
              本周工作内容和进展
            </div>
            <div className="mt-1.5 text-[14px] leading-[1.8] whitespace-pre-line">{it.done}</div>
          </div>
          {it.block && (
            <div className="mt-3 rounded-md border border-[#EBD9B4] bg-status-stop-soft px-4 py-3">
              <div className="text-[11px] font-semibold tracking-[0.12em] text-status-stop uppercase">
                卡点和风险
              </div>
              <div className="mt-1 text-[14px] leading-[1.8] whitespace-pre-line">{it.block}</div>
            </div>
          )}
          {it.next && (
            <div className="mt-3">
              <div className="text-[11px] font-semibold tracking-[0.12em] text-zinc-500 uppercase">
                下周工作计划
              </div>
              <div className="mt-1.5 text-[14px] leading-[1.8] whitespace-pre-line">{it.next}</div>
            </div>
          )}
          {editing && (
            <div className="no-print mt-3 flex flex-wrap items-center gap-2 border-t border-dashed border-border pt-3">
              <div className="no-print flex items-center" role="group" aria-label="调整顺序">
                <button
                  type="button"
                  title="拖动排序"
                  className="cursor-grab touch-none rounded-md p-1 text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-zinc-600 active:cursor-grabbing"
                  {...attributes}
                  {...listeners}
                >
                  <DotsSixVertical size={16} />
                </button>
                <button
                  type="button"
                  title="上移"
                  disabled={disabled || index === 0}
                  className="rounded-md p-1 text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-zinc-600 disabled:opacity-30"
                  onClick={() => onMove(it.id, -1)}
                >
                  <ArrowUp size={14} />
                </button>
                <button
                  type="button"
                  title="下移"
                  disabled={disabled || index === total - 1}
                  className="rounded-md p-1 text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-zinc-600 disabled:opacity-30"
                  onClick={() => onMove(it.id, 1)}
                >
                  <ArrowDown size={14} />
                </button>
              </div>

              <div className="no-print ml-auto flex shrink-0 gap-0.5">
                <button
                  type="button"
                  className="rounded-md px-2.5 py-1 text-xs text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-foreground"
                  onClick={onEdit}
                  disabled={disabled}
                >
                  编辑
                </button>
                <button
                  type="button"
                  className="rounded-md px-2.5 py-1 text-xs text-primary-deep transition-colors hover:bg-zinc-100"
                  onClick={onDelete}
                  disabled={disabled}
                >
                  删除
                </button>
              </div>
            </div>
          )}
          <div className="num mt-3 text-xs text-zinc-500">
            最近更新 {it.updated_at ? fmtBeijing(it.updated_at) : "-"}
          </div>
          {onContinue && <Button className="no-print mt-2" variant="outline" size="sm" onClick={onContinue}>继续到本周</Button>}
        </div>
      </div>
    </article>
  )
}

function MemberSkeleton() {
  return (
    <div>
      <PageHeaderSkeleton />
      <div className="report-layout mt-6 grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_300px]">
        <div className="grid min-w-0 gap-5">
          <Card className="gap-0 rounded-lg py-0 shadow-none">
            <CardHeader className="grid-rows-1 border-b border-border px-5 py-4 sm:px-6"><Skeleton className="h-5 w-24" /></CardHeader>
            <CardContent className="px-5 py-5 sm:px-6"><Skeleton className="h-6 w-full max-w-96" /></CardContent>
          </Card>
          <Card className="gap-0 rounded-lg py-0 shadow-none">
            <CardHeader className="grid-rows-1 border-b border-border px-5 py-4 sm:px-6"><Skeleton className="h-5 w-40" /></CardHeader>
            <CardContent className="px-5 py-5 sm:px-6"><Skeleton className="h-56 w-full" /></CardContent>
          </Card>
        </div>
        <div className="no-print space-y-4"><Skeleton className="h-72 w-full rounded-lg" /><Skeleton className="h-36 w-full rounded-lg" /></div>
      </div>
    </div>
  )
}
