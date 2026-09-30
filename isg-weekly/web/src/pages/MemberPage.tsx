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
} from "@dnd-kit/core"
import {
  SortableContext,
  arrayMove,
  useSortable,
  verticalListSortingStrategy,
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
import { CatChip } from "@/components/CatChip"
import { StatusBadge } from "@/components/StatusBadge"
import { Skeleton } from "@/components/ui/skeleton"
import { toast } from "@/components/ui/sonner"
import { api } from "@/lib/api"
import { exportWord } from "@/lib/exportDoc"
import { firstLine, fmtBeijing } from "@/lib/format"
import type { Item, Member } from "@/types"
import { useBoard } from "@/store"
import { useModals } from "@/components/modal-context"
import { useConfirm } from "@/components/ConfirmDialog"
import { cn } from "@/lib/utils"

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
    return <div className="py-20 text-center text-sm text-zinc-400">{boardError}</div>
  }
  if (!board || !m) return <MemberSkeleton />

  return (
    <MemberView
      key={`${board.week.id}:${m.id}`}
      m={m}
      weekLabel={board.week.label}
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
  isMe: boolean
  editing: boolean
  cats: { id: number; name: string; color: string }[]
  onToggleEdit: () => void
  onRefresh: () => Promise<void>
  onOpenItem: (it?: Item | null) => void
  confirm: (title: string, text: string) => Promise<boolean>
  reorderLocal: (ids: number[]) => void
}) {
  const { weekId } = useBoard()
  const [summary, setSummary] = useState(m.summary)
  const [savingSummary, setSavingSummary] = useState(false)
  /* 250ms 内的重复点击只算一次，避免误触双击导致编辑态开了又关 */
  const lastToggle = useRef(0)

  useEffect(() => {
    setSummary(m.summary)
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
    reorderLocal(newIds)
    try {
      await api(`/api/weeks/${weekId}/items/order`, { method: "PUT", body: { ids: newIds } })
    } catch (e) {
      toast("排序保存失败：" + (e instanceof Error ? e.message : String(e)))
      await onRefresh()
    }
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

  const saveSummary = async () => {
    setSavingSummary(true)
    try {
      await api(`/api/weeks/${weekId}/entry`, { method: "PUT", body: { summary } })
      toast("总述已保存")
      await onRefresh()
    } catch (e) {
      toast("保存失败：" + (e instanceof Error ? e.message : String(e)))
    } finally {
      setSavingSummary(false)
    }
  }

  const delItem = async (it: Item) => {
    if (!(await confirm("删除事项", `确认删除「${firstLine(it.title) || "无标题"}」？\n删除后不可恢复。`))) return
    try {
      await api(`/api/items/${it.id}`, { method: "DELETE" })
      toast("已删除")
      await onRefresh()
    } catch (e) {
      toast("删除失败：" + (e instanceof Error ? e.message : String(e)))
    }
  }

  const delDraft = async (d: Item) => {
    if (
      !(await confirm(
        "删除历史草稿",
        `确认删除「${firstLine(d.title) || "无标题"}」？\n该记录不计入统计，删除后不可恢复。`
      ))
    )
      return
    try {
      await api(`/api/items/${d.id}`, { method: "DELETE" })
      toast("已删除")
      await onRefresh()
    } catch (e) {
      toast("删除失败：" + (e instanceof Error ? e.message : String(e)))
    }
  }

  const handleToggleEdit = () => {
    const now = Date.now()
    if (now - lastToggle.current < 250) return
    lastToggle.current = now
    onToggleEdit()
  }

  const itemsHtml = m.items.length ? (
    <DndContext collisionDetection={closestCenter} onDragEnd={onDragEnd}>
      <SortableContext items={ids} strategy={verticalListSortingStrategy}>
        <div>
          {m.items.map((it, i) => (
            <ArticleEntry
              key={it.id}
              it={it}
              index={i}
              total={m.items.length}
              editing={editing}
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
    <div className="border border-dashed border-border px-4 py-12 text-center text-[13px] text-zinc-400">
      {isMe
        ? editing
          ? "本周还没有事项，点上方「＋ 新增事项」开始"
          : "本周还没有汇报事项。点右上「编辑周报」开始填写"
        : `${m.name} 本周尚无汇报事项`}
    </div>
  )

  const drafts = m.drafts ?? []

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
        <header className="no-print border-b border-border pb-5">
          <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
            <div>
              <div className="num text-[12px] tracking-[0.14em] text-zinc-400">
                {weekLabel} 周 · {isMe ? "MY WEEKLY" : "MEMBER WEEKLY"}
              </div>
              <h1 className="mt-1 text-[28px] leading-tight font-bold sm:text-[32px]">
                {m.name}
                {isMe && (
                  <span className="ml-2 align-middle text-[11px] font-medium text-primary">
                    （我）
                  </span>
                )}
              </h1>
            </div>
            <div className="flex shrink-0 gap-2">
              {isMe && (
                <Button variant={editing ? "default" : "outline"} onClick={handleToggleEdit}>
                  {editing ? "完成编辑" : "编辑周报"}
                </Button>
              )}
              {!editing && (
                <>
                  <Button
                    variant="outline"
                    onClick={() => {
                      exportWord(m, { id: 0, label: weekLabel, date_anchor: "" }, cats)
                      toast("WORD 已导出")
                    }}
                  >
                    WORD
                  </Button>
                  <Button variant="outline" onClick={() => window.print()}>
                    PDF
                  </Button>
                </>
              )}
            </div>
          </div>
          <div className="num mt-3 flex flex-wrap items-center gap-x-2 text-[13px] text-zinc-500">
            <span>
              <b className="font-bold text-foreground">{m.items.length}</b> 项
            </span>
            <span className="text-zinc-300">·</span>
            <span>{cnt("进行中")} 进行中</span>
            <span className="text-zinc-300">·</span>
            <span>{cnt("已完成")} 已完成</span>
            {cnt("停滞") > 0 && (
              <>
                <span className="text-zinc-300">·</span>
                <span className="text-status-stop">{cnt("停滞")} 停滞</span>
              </>
            )}
            {blockedN > 0 && (
              <>
                <span className="text-zinc-300">·</span>
                <b className="font-bold text-status-stop">{blockedN}</b>
                <span> 有卡点</span>
              </>
            )}
            {updated && (
              <span className="ml-1 rounded-full bg-zinc-100 px-2 py-0.5 text-xs text-zinc-500">
                最后更新 {fmtBeijing(updated)}
              </span>
            )}
          </div>
        </header>

        {/* 正文栏：阅读宽度左对齐 */}
        <div className="max-w-[760px]">
        {/* 总述 */}
        <section className="mt-6">
          <div className="pb-2 text-[11px] font-semibold tracking-[0.14em] text-zinc-400 uppercase">
            {editing ? "本周总述（选填）" : "本周总述"}
          </div>
          {editing ? (
            <div>
              <Textarea
                rows={4}
                value={summary}
                onChange={(e) => setSummary(e.target.value)}
                placeholder="这周主要推进什么（选填，不替代事项中的具体进展）"
              />
              <div className="mt-2 flex items-center gap-3">
                <Button size="sm" onClick={() => void saveSummary()} disabled={savingSummary}>
                  保存总述
                </Button>
                <span className="num text-xs text-zinc-400">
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
                <span className="text-zinc-400">
                  {isMe ? "（本周未写总述）" : "（未写总述）"}
                </span>
              )}
            </p>
          )}
        </section>

        {/* 事项列表（1/2/3 编号） */}
        <section className="mt-7">
          <div className="no-print mb-1 flex flex-wrap items-center gap-3">
            <span className="text-[11px] font-semibold tracking-[0.14em] text-zinc-400 uppercase">
              本周工作事项 · 按汇报顺序
            </span>
            {editing && (
              <span className="text-xs text-zinc-400">
                拖住 ⋮⋮ 或用 ↑↓ 调整顺序，调整后自动保存
              </span>
            )}
            {editing && (
              <Button size="sm" variant="outline" className="ml-auto" onClick={() => onOpenItem(null)}>
                <Plus size={14} weight="bold" />
                新增事项
              </Button>
            )}
          </div>
          {itemsHtml}
        </section>

        {/* 历史草稿（仅编辑模式，维持 shadcn 形态） */}
        {editing && drafts.length > 0 && (
          <section className="no-print mt-8">
            <div className="mb-1 flex flex-wrap items-baseline gap-2">
              <span className="text-[11px] font-semibold tracking-[0.14em] text-zinc-400 uppercase">
                历史草稿 · {drafts.length} 条
              </span>
              <span className="text-xs text-zinc-400">
                未通过保存校验的旧记录，不计入本周统计；可完善后纳入，或删除
              </span>
            </div>
            <div className="divide-y divide-border rounded-lg border border-border">
              {drafts.map((d) => (
                <div key={d.id} className="flex items-center gap-2.5 px-3 py-2.5">
                  <CatChip name={catById(d.cat_id).name} color={catById(d.cat_id).color} />
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px]">{firstLine(d.title) || "（无标题）"}</div>
                    <div className="truncate text-xs text-zinc-400">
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
        </div>

        <div className="no-print mt-10 text-center text-xs text-zinc-400">
          保存成功即对全组可见 · 历史周可由本人继续修改
        </div>
      </article>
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
}: {
  it: Item
  index: number
  total: number
  editing: boolean
  cat: { name: string; color: string }
  onMove: (id: number, delta: number) => void
  onEdit: () => void
  onDelete: () => void
}) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } =
    useSortable({ id: it.id, disabled: !editing })

  return (
    <article
      ref={setNodeRef}
      style={{ transform: CSS.Translate.toString(transform), transition }}
      className={cn(
        "entry border-b border-border py-6 last:border-b-0",
        isDragging && "relative z-10 bg-card opacity-90 shadow-md"
      )}
    >
      <div className="flex items-start gap-3">
        {editing && (
          <div className="no-print mt-0.5 flex items-center" role="group" aria-label="调整顺序">
            <button
              type="button"
              title="拖动排序"
              className="cursor-grab touch-none rounded-md p-1 text-zinc-400 transition-colors hover:bg-zinc-100 hover:text-zinc-600 active:cursor-grabbing"
              {...attributes}
              {...listeners}
            >
              <DotsSixVertical size={16} />
            </button>
            <button
              type="button"
              title="上移"
              disabled={index === 0}
              className="rounded-md p-1 text-zinc-400 transition-colors hover:bg-zinc-100 hover:text-zinc-600 disabled:opacity-30"
              onClick={() => onMove(it.id, -1)}
            >
              <ArrowUp size={14} />
            </button>
            <button
              type="button"
              title="下移"
              disabled={index === total - 1}
              className="rounded-md p-1 text-zinc-400 transition-colors hover:bg-zinc-100 hover:text-zinc-600 disabled:opacity-30"
              onClick={() => onMove(it.id, 1)}
            >
              <ArrowDown size={14} />
            </button>
          </div>
        )}
        {/* 简洁数字徽章 */}
        <span className="num mt-1 flex size-5 flex-none items-center justify-center rounded bg-zinc-100 text-[11px] font-bold text-zinc-500">
          {index + 1}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-2">
            <h3 className="flex min-w-0 flex-wrap items-center gap-2 text-[15px] leading-snug font-semibold whitespace-pre-line">
              <CatChip name={cat.name} color={cat.color} />
              {it.title}
            </h3>
            <div className="flex shrink-0 items-center gap-2">
              <StatusBadge status={it.status} />
              {it.progress !== null && (
                <span className="num rounded-full bg-zinc-100 px-2 py-0.5 text-xs font-medium text-zinc-600">
                  {it.progress}%
                </span>
              )}
            </div>
          </div>

          <div className="mt-3">
            <div className="text-[11px] font-semibold tracking-[0.12em] text-zinc-400 uppercase">
              本周工作内容和进展
            </div>
            <div className="mt-1.5 text-[14px] leading-[1.8] whitespace-pre-line">{it.done}</div>
          </div>
          {it.block && (
            <div className="mt-3 border border-[#EBD9B4] bg-status-stop-soft px-4 py-3">
              <div className="text-[11px] font-semibold tracking-[0.12em] text-status-stop uppercase">
                卡点和风险
              </div>
              <div className="mt-1 text-[14px] leading-[1.8] whitespace-pre-line">{it.block}</div>
            </div>
          )}
          {it.next && (
            <div className="mt-3">
              <div className="text-[11px] font-semibold tracking-[0.12em] text-zinc-400 uppercase">
                下周工作计划
              </div>
              <div className="mt-1.5 text-[14px] leading-[1.8] whitespace-pre-line">{it.next}</div>
            </div>
          )}
          <div className="num mt-3 text-xs text-zinc-400">
            最近更新 {it.updated_at ? fmtBeijing(it.updated_at) : "—"}
          </div>
        </div>
        {editing && (
          <div className="no-print flex shrink-0 gap-0.5">
            <button
              type="button"
              className="rounded-md px-2.5 py-1 text-xs text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-foreground"
              onClick={onEdit}
            >
              编辑
            </button>
            <button
              type="button"
              className="rounded-md px-2.5 py-1 text-xs text-primary-deep transition-colors hover:bg-zinc-100"
              onClick={onDelete}
            >
              删除
            </button>
          </div>
        )}
      </div>
    </article>
  )
}

function MemberSkeleton() {
  return (
    <div>
      <div className="flex items-start justify-between border-b border-border pt-6 pb-5">
        <div>
          <Skeleton className="h-3 w-40" />
          <Skeleton className="mt-3 h-8 w-32" />
          <Skeleton className="mt-2 h-4 w-72" />
        </div>
        <Skeleton className="h-9 w-28" />
      </div>
      <Skeleton className="mt-6 h-14 w-full" />
      <Skeleton className="mt-8 h-36 w-full" />
      <Skeleton className="mt-0 h-36 w-full" />
    </div>
  )
}
