/*
 * 新增 / 编辑事项（明确保存，无自动保存）：与一期 openItemModal 行为一致
 * 前端即时校验与 API 同口径；类目 Select 内含新增类目入口
 */
import { useEffect, useMemo, useRef, useState } from "react"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { toast } from "@/components/ui/sonner"
import { api, ApiError } from "@/lib/api"
import { firstLine } from "@/lib/format"
import { STATUS_OPTS, type Item, type ContinuationDraft, type Board } from "@/types"
import { useBoard } from "@/store"
import { useConfirm } from "@/components/ConfirmDialog"
import { useDraft, useUnsaved } from "@/components/UnsavedChanges"
import { useModals } from "@/components/modal-context"

const MISSING = "__missing"

export function ItemModal({
  target,
  continuation,
  suspended,
  onClose,
}: {
  /* undefined = 关闭；null = 新增；Item = 编辑（含历史草稿完善） */
  target: Item | null | undefined
  continuation: ContinuationDraft | null
  suspended: boolean
  onClose: () => void
}) {
  const { weekId, board, refreshBoard, refreshBootstrap } = useBoard()
  const confirm = useConfirm()
  const { requestLeave } = useUnsaved()
  const modals = useModals()
  const open = target !== undefined

  const isNew = target === null
  const item = target ?? null

  const cats = useMemo(() => board?.cats ?? [], [board?.cats])
  const catMissing = !isNew && !!item && !cats.some((c) => c.id === item.cat_id)

  const [catId, setCatId] = useState<string>(MISSING)
  const [status, setStatus] = useState<string>("进行中")
  const [title, setTitle] = useState("")
  const [done, setDone] = useState("")
  const [block, setBlock] = useState("")
  const [next, setNext] = useState("")
  const [progress, setProgress] = useState("")
  const [err, setErr] = useState("")
  const [saving, setSaving] = useState(false)
  const [newCat, setNewCat] = useState("")
  const [addingCat, setAddingCat] = useState(false)
  const initialized = useRef(false)
  const targetWeek = useRef<number | null>(null)
  const [targetLabel, setTargetLabel] = useState("")
  const [baseline, setBaseline] = useState("")
  const busy = useRef(false)
  const [existingId, setExistingId] = useState<number | null>(null)
  const [showNewCat, setShowNewCat] = useState(false)
  const [showRisk, setShowRisk] = useState(false)
  const [showMore, setShowMore] = useState(false)
  const values = JSON.stringify([catId, status, title, done, block, next, progress, newCat])

  /* 每次打开时按目标事项重置表单 */
  useEffect(() => {
    if (target === undefined) {
      initialized.current = false
      return
    }
    if (initialized.current) return
    initialized.current = true
    targetWeek.current = continuation?.week.id ?? weekId
    setTargetLabel(continuation?.week.label ?? board?.week.label ?? "")
    setExistingId(null)
    setErr("")
    setSaving(false)
    setNewCat("")
    setShowNewCat(false)
    setShowRisk(!!target?.block || (target ?? continuation?.source)?.status === "停滞")
    setShowMore((target ?? continuation?.source)?.progress != null)
    if (target === null) {
      const source = continuation?.source
      const cat = source ? String(source.cat_id) : cats.length ? String(cats[0].id) : MISSING
      const st = source?.status ?? "进行中"
      const heading = source?.title ?? ""
      const percent = source?.progress == null ? "" : String(source.progress)
      setCatId(cat)
      setStatus(st)
      setTitle(heading)
      setDone("")
      setBlock("")
      setNext("")
      setProgress(percent)
      setBaseline(JSON.stringify([cat, st, heading, "", "", "", percent, ""]))
    } else {
      setCatId(catMissing ? MISSING : String(target.cat_id))
      setStatus(STATUS_OPTS.includes(target.status as (typeof STATUS_OPTS)[number]) ? target.status : "进行中")
      setTitle(target.title ?? "")
      setDone(target.done ?? "")
      setBlock(target.block ?? "")
      setNext(target.next ?? "")
      setProgress(target.progress !== null && target.progress !== undefined ? String(target.progress) : "")
      setBaseline(JSON.stringify([catMissing ? MISSING : String(target.cat_id), STATUS_OPTS.includes(target.status as (typeof STATUS_OPTS)[number]) ? target.status : "进行中", target.title ?? "", target.done ?? "", target.block ?? "", target.next ?? "", target.progress == null ? "" : String(target.progress), ""]))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target, continuation])

  const [progressHint, setProgressHint] = useState("")
  useEffect(() => {
    if (!initialized.current) return
    setProgressHint(
      progress.trim() !== "" ? "有明确量化口径时填写" : ""
    )
  }, [progress])

  const statusHint = !initialized.current
    ? ""
    : status === "停滞"
      ? "整体因卡点无法推进时选「停滞」，需说明原因"
      : status === "已完成"
        ? "整件事项结束才选「已完成」；已填百分比将自动记为 100%"
        : "默认状态；本周有阶段成果但整体仍在推进时也选「进行中」"

  const onStatusChange = (v: string) => {
    setStatus(v)
    if (v === "停滞") setShowRisk(true)
    /* 已填写百分比的事项改为「已完成」时，前端即时归一为 100% */
    if (v === "已完成" && progress.trim() !== "") {
      setProgress("100")
      setProgressHint("已完成，进度已自动记为 100%")
    }
  }

  const doAddCat = async () => {
    if (addingCat || saving) return
    const name = newCat.trim()
    if (!name) {
      toast("请输入类目名称")
      return
    }
    setAddingCat(true)
    try {
      const r = await api<{ id: number }>("/api/cats", { method: "POST", body: { name } })
      await refreshBootstrap()
      setCatId(String(r.id))
      toast(`已添加类目「${name}」`)
      setNewCat("")
      setShowNewCat(false)
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e))
    } finally {
      setAddingCat(false)
    }
  }

  /* 收集 + 前端校验（与 API 同口径） */
  const collect = (): Record<string, unknown> => {
    if (catId === MISSING) throw new Error("请选择工作类目")
    const body: Record<string, unknown> = {
      cat_id: +catId,
      title,
      done,
      status,
      block,
      next,
      progress: progress.trim() === "" ? null : +progress,
    }
    if (String(title).trim() === "") throw new Error("请填写标题")
    if (String(done).trim() === "") throw new Error("请填写本周工作内容和进展")
    if (status === "停滞" && String(block).trim() === "")
      throw new Error("状态为「停滞」时必须填写卡点和风险")
    const p = body.progress
    if (p !== null && (!Number.isInteger(p) || (p as number) < 0 || (p as number) > 100))
      throw new Error("进度百分比须为 0–100 的整数，留空表示不使用")
    return body
  }

  const doSave = async (): Promise<boolean> => {
    if (busy.current) return false
    setErr("")
    let body: Record<string, unknown>
    try {
      body = collect()
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
      return false
    }
    setSaving(true)
    busy.current = true
    try {
      if (isNew) {
        await api("/api/items", { method: "POST", body: { weekId: targetWeek.current, ...body, ...(continuation ? { task_id: continuation.source.task_id } : {}) } })
      } else {
        await api(`/api/items/${item!.id}`, { method: "PUT", body })
      }
      onClose()
      setBaseline(values)
      const refreshed = await refreshBoard(true)
      toast(refreshed ? (isNew ? "事项已保存" : "修改已保存") : "已保存，页面刷新失败，请点击刷新重试")
      return true
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
      if (e instanceof ApiError && e.existingItemId) setExistingId(e.existingItemId)
      return false
    } finally {
      setSaving(false)
      busy.current = false
    }
  }

  useDraft("item", { dirty: open && initialized.current && values !== baseline, busy: open && (saving || addingCat), save: doSave,
    discard: () => { setBaseline(values); onClose() } })
  const close = async () => { if (await requestLeave("item")) onClose() }
  const openExisting = async () => {
    if (!existingId || !await requestLeave("item")) return
    try {
      const latest = await api<Board>(`/api/weeks/${targetWeek.current}/board`)
      const member = latest.members.find(m => m.items.some(it => it.id === existingId) || m.drafts?.some(it => it.id === existingId))
      const found = [...member?.items ?? [], ...member?.drafts ?? []].find(it => it.id === existingId)
      if (!found) throw new Error("已有记录已删除，请刷新后重试")
      initialized.current = false
      modals.openItem(found)
    } catch (e) { toast(e instanceof Error ? e.message : String(e)) }
  }

  const doDelete = async () => {
    if (busy.current) return
    if (
      !(await confirm(
        "删除事项",
        `确认删除「${firstLine(item!.title) || "无标题"}」？\n删除后不可恢复。`
      ))
    )
      return
    busy.current = true
    setSaving(true)
    try {
      await api(`/api/items/${item!.id}`, { method: "DELETE" })
      onClose()
      toast(await refreshBoard(true) ? "已删除事项" : "已删除，页面刷新失败，请重试刷新")
    } catch (e) {
      toast("删除失败：" + (e instanceof Error ? e.message : String(e)))
    } finally { busy.current = false; setSaving(false) }
  }

  return (
    <Dialog open={open && !suspended} onOpenChange={(o) => { if (!o) void close() }}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>{continuation ? "继续已有事项" : isNew ? "新增事项" : "编辑事项"} · {targetLabel} 周</DialogTitle>
          <DialogDescription>明确保存后全组可见；本周内容和历史周各自保留。</DialogDescription>
        </DialogHeader>
        {continuation && <details className="rounded-md border p-3 text-sm">
          <summary className="cursor-pointer">上次记录 · {continuation.sourceLabel} 周（只读参考）</summary>
          <div className="mt-2 whitespace-pre-line">{continuation.source.done}</div>
          {continuation.source.block && <p className="mt-2 whitespace-pre-line">卡点：{continuation.source.block}</p>}
          {continuation.source.next && <p className="mt-2 whitespace-pre-line">计划：{continuation.source.next}</p>}
        </details>}
        <fieldset disabled={saving || addingCat} className="grid min-w-0 gap-3">
          <div>
            <label htmlFor="item-title" className="mb-1 block text-[13px] font-medium">
              标题 <span className="text-primary">*</span>
            </label>
            <Textarea
              id="item-title"
              rows={2}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="说明本周汇报的事项"
            />
          </div>
          <div className="report-block">
            <label htmlFor="item-done" className="report-block-title">
              本周工作内容和进展 <span className="text-primary">*</span>
            </label>
            <Textarea
              id="item-done"
              rows={6}
              value={done}
              onChange={(e) => setDone(e.target.value)}
              placeholder="只有标题而没有本周内容的事项不会进入周报"
            />
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor="item-category" className="mb-1 block text-[13px] font-medium">
                工作类目 <span className="text-primary">*</span>
              </label>
              <Select value={catId} onValueChange={setCatId}>
                <SelectTrigger id="item-category" disabled={saving || addingCat}>
                  <SelectValue placeholder="选择工作类目" />
                </SelectTrigger>
                <SelectContent>
                  {catMissing && (
                    <SelectItem value={MISSING}>（原类目已删除，请重选）</SelectItem>
                  )}
                  {cats.map((c) => (
                    <SelectItem key={c.id} value={String(c.id)}>
                      {c.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Button type="button" variant="ghost" size="sm" className="mt-1" aria-expanded={showNewCat} aria-controls="new-category-fields" onClick={() => setShowNewCat(v => !v)}>新增类目</Button>
              {showNewCat && <div id="new-category-fields" className="mt-2 flex gap-1.5">
                <Input
                  aria-label="新增类目名称"
                  value={newCat}
                  onChange={(e) => setNewCat(e.target.value)}
                  placeholder="新增类目（全组共享）"
                  maxLength={30}
                  className="h-8 text-xs"
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault()
                      void doAddCat()
                    }
                  }}
                />
                <Button size="sm" variant="outline" onClick={() => void doAddCat()} disabled={addingCat}>
                  添加
                </Button>
              </div>}
            </div>
            <div>
              <label htmlFor="item-status" className="mb-1 block text-[13px] font-medium">
                状态 <span className="text-primary">*</span>
              </label>
              <Select value={status} onValueChange={onStatusChange}>
                <SelectTrigger id="item-status" disabled={saving || addingCat}>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {STATUS_OPTS.map((s) => (
                    <SelectItem key={s} value={s}>
                      {s}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <div className="mt-2 min-h-8 text-xs leading-relaxed text-zinc-500">
                {statusHint}
              </div>
            </div>
          </div>

          {!showRisk && <Button type="button" variant="ghost" size="sm" className="justify-self-start" aria-expanded={false} aria-controls="item-risk-fields" onClick={() => setShowRisk(true)}>添加卡点和风险</Button>}
          {showRisk && <div id="item-risk-fields" className="report-block report-block--risk">
            <label htmlFor="item-block" className="report-block-title">
              卡点和风险
              {status === "停滞" && (
                <span className="text-primary"> *</span>
              )}
            </label>
            <Textarea
              id="item-block"
              rows={3}
              value={block}
              onChange={(e) => setBlock(e.target.value)}
              placeholder="选填；状态为「停滞」时必填"
            />
          </div>}
          <div className="report-block">
            <label htmlFor="item-next" className="report-block-title">下周工作计划</label>
            <Textarea
              id="item-next"
              rows={3}
              value={next}
              onChange={(e) => setNext(e.target.value)}
              placeholder="选填；已完成的事项无需硬填"
            />
          </div>
          <Button type="button" variant="ghost" size="sm" className="justify-self-start" aria-expanded={showMore} aria-controls="item-more-fields" onClick={() => setShowMore(v => !v)}>{showMore ? "收起更多选项" : "更多选项（进度百分比）"}</Button>
          {showMore && <div id="item-more-fields">
            <label htmlFor="item-progress" className="mb-1 block text-[13px] font-medium">进度百分比</label>
            <Input
              id="item-progress"
              type="number"
              min={0}
              max={100}
              step={1}
              value={progress}
              onChange={(e) => setProgress(e.target.value)}
              placeholder="留空 = 不使用百分比"
              className="num"
            />
            <div className="mt-1 text-xs text-zinc-500">{progressHint}</div>
          </div>}
          {err && (
            <div role="alert" className="rounded-md bg-status-stop-soft px-3 py-2 text-[13px] text-status-stop">
              {err}
              {existingId && <Button variant="outline" size="sm" onClick={() => void openExisting()}>打开已有记录</Button>}
            </div>
          )}
        </fieldset>
        <DialogFooter className="sm:justify-between">
          {!isNew && (
            <Button disabled={saving} variant="ghost" className="text-primary-deep hover:text-primary-deep" onClick={() => void doDelete()}>
              删除事项
            </Button>
          )}
          <div className="flex gap-2">
            <Button variant="outline" disabled={saving || addingCat} onClick={() => void close()}>
              取消
            </Button>
            <Button onClick={() => void doSave()} disabled={saving || addingCat}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
