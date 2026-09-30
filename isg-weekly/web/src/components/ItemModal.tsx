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
import { api } from "@/lib/api"
import { firstLine } from "@/lib/format"
import { STATUS_OPTS, type Item } from "@/types"
import { useBoard } from "@/store"
import { useConfirm } from "@/components/ConfirmDialog"

const MISSING = "__missing"

export function ItemModal({
  target,
  onClose,
}: {
  /* undefined = 关闭；null = 新增；Item = 编辑（含历史草稿完善） */
  target: Item | null | undefined
  onClose: () => void
}) {
  const { weekId, board, refreshBoard, refreshBootstrap } = useBoard()
  const confirm = useConfirm()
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

  /* 每次打开时按目标事项重置表单 */
  useEffect(() => {
    if (target === undefined) {
      initialized.current = false
      return
    }
    if (initialized.current) return
    initialized.current = true
    setErr("")
    setSaving(false)
    setNewCat("")
    if (target === null) {
      setCatId(cats.length ? String(cats[0].id) : MISSING)
      setStatus("进行中")
      setTitle("")
      setDone("")
      setBlock("")
      setNext("")
      setProgress("")
    } else {
      setCatId(catMissing ? MISSING : String(target.cat_id))
      setStatus(STATUS_OPTS.includes(target.status as (typeof STATUS_OPTS)[number]) ? target.status : "进行中")
      setTitle(target.title ?? "")
      setDone(target.done ?? "")
      setBlock(target.block ?? "")
      setNext(target.next ?? "")
      setProgress(target.progress !== null && target.progress !== undefined ? String(target.progress) : "")
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target])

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
    /* 已填写百分比的事项改为「已完成」时，前端即时归一为 100% */
    if (v === "已完成" && progress.trim() !== "") {
      setProgress("100")
      setProgressHint("已完成，进度已自动记为 100%")
    }
  }

  const doAddCat = async () => {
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

  const doSave = async () => {
    setErr("")
    let body: Record<string, unknown>
    try {
      body = collect()
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
      return
    }
    setSaving(true)
    try {
      if (isNew) {
        await api("/api/items", { method: "POST", body: { weekId, ...body } })
      } else {
        await api(`/api/items/${item!.id}`, { method: "PUT", body })
      }
      onClose()
      toast(isNew ? "事项已保存" : "修改已保存")
      await refreshBoard(true)
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  const doDelete = async () => {
    if (
      !(await confirm(
        "删除事项",
        `确认删除「${firstLine(item!.title) || "无标题"}」？\n删除后不可恢复。`
      ))
    )
      return
    try {
      await api(`/api/items/${item!.id}`, { method: "DELETE" })
      onClose()
      toast("已删除事项")
      await refreshBoard(true)
    } catch (e) {
      toast("删除失败：" + (e instanceof Error ? e.message : String(e)))
    }
  }

  return (
    <Dialog open={open} onOpenChange={(o) => { if (!o) onClose() }}>
      <DialogContent className="sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>{isNew ? "新增事项" : "编辑事项"}</DialogTitle>
        </DialogHeader>
        <div className="grid gap-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-[13px] font-medium">
                工作类目 <span className="text-primary">*</span>
              </label>
              <Select value={catId} onValueChange={setCatId}>
                <SelectTrigger>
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
              <div className="mt-2 flex gap-1.5">
                <Input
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
              </div>
            </div>
            <div>
              <label className="mb-1 block text-[13px] font-medium">
                状态 <span className="text-primary">*</span>
              </label>
              <Select value={status} onValueChange={onStatusChange}>
                <SelectTrigger>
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

          <div>
            <label className="mb-1 block text-[13px] font-medium">
              标题 <span className="text-primary">*</span>
            </label>
            <Textarea
              rows={2}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="说明本周汇报的事项"
            />
          </div>
          <div>
            <label className="mb-1 block text-[13px] font-medium">
              本周工作内容和进展 <span className="text-primary">*</span>
            </label>
            <Textarea
              rows={6}
              value={done}
              onChange={(e) => setDone(e.target.value)}
              placeholder="只有标题而没有本周内容的事项不会进入周报"
            />
          </div>
          <div>
            <label className="mb-1 block text-[13px] font-medium">
              卡点和风险
              {status === "停滞" && (
                <span className="text-primary"> *</span>
              )}
            </label>
            <Textarea
              rows={3}
              value={block}
              onChange={(e) => setBlock(e.target.value)}
              placeholder="选填；状态为「停滞」时必填"
            />
          </div>
          <div>
            <label className="mb-1 block text-[13px] font-medium">下周工作计划</label>
            <Textarea
              rows={3}
              value={next}
              onChange={(e) => setNext(e.target.value)}
              placeholder="选填；已完成的事项无需硬填"
            />
          </div>
          <div>
            <label className="mb-1 block text-[13px] font-medium">进度百分比</label>
            <Input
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
          </div>
          {err && (
            <div className="rounded-md bg-status-stop-soft px-3 py-2 text-[13px] text-status-stop">
              {err}
            </div>
          )}
        </div>
        <DialogFooter className="sm:justify-between">
          {!isNew && (
            <Button variant="ghost" className="text-primary-deep hover:text-primary-deep" onClick={() => void doDelete()}>
              删除事项
            </Button>
          )}
          <div className="flex gap-2">
            <Button variant="outline" onClick={onClose}>
              取消
            </Button>
            <Button onClick={() => void doSave()} disabled={saving}>
              保存
            </Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
