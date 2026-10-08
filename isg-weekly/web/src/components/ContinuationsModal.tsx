import { useEffect, useState } from "react"
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { api } from "@/lib/api"
import { useModals } from "@/components/modal-context"
import type { Board, Continuation, Week } from "@/types"

export function ContinuationsModal({ week, onClose }: { week: Week; onClose: () => void }) {
  const [tasks, setTasks] = useState<Continuation[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [attempt, setAttempt] = useState(0)
  const [opening, setOpening] = useState(false)
  const modals = useModals()
  useEffect(() => {
    let active = true
    setLoading(true); setError("")
    api<{ tasks: Continuation[] }>(`/api/weeks/${week.id}/continuations`)
      .then(r => { if (active) setTasks(r.tasks) })
      .catch(e => { if (active) setError(e.message) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [week.id, attempt])
  const choose = async (task: Continuation) => {
    if (opening) return
    setOpening(true)
    try {
      if (task.current_item_id) {
        const latest = await api<Board>(`/api/weeks/${week.id}/board`)
        const item = latest.members.flatMap(m => [...m.items, ...m.drafts ?? []]).find(i => i.id === task.current_item_id)
        if (!item) throw new Error("记录已变化，请重新加载列表")
        modals.openItem(item)
      } else modals.openContinuation({ source: task.source_item, sourceLabel: task.source_week.label, week })
      onClose()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setOpening(false) }
  }
  return <Dialog open onOpenChange={open => { if (!open && !opening) onClose() }}>
    <DialogContent className="max-h-[85dvh] overflow-y-auto sm:max-w-xl">
      <DialogHeader>
        <DialogTitle>继续已有事项 · {week.label} 周</DialogTitle>
        <DialogDescription>选择尚未完成的事项，填写这周的新进展。保存前不会加入本周周报。</DialogDescription>
      </DialogHeader>
      {loading ? <p role="status">加载中…</p> : error ? <div role="alert">{error}<Button variant="outline" onClick={() => setAttempt(n => n + 1)}>重试</Button></div>
        : tasks.length === 0 ? <p className="text-sm text-zinc-500">暂无可继续的事项。已完成的事项可从本人历史周报“继续到本周”。</p>
        : <div className="grid gap-2">{tasks.map(task => <Button key={task.task_id} disabled={opening} variant="outline" className="h-auto justify-between py-3 text-left whitespace-normal" onClick={() => void choose(task)}>
          <span className="min-w-0"><span className="block">{task.source_item.title}</span><span className="text-xs text-zinc-500">上次记录 {task.source_week.label} · {task.source_item.status}</span></span>
          <span className="ml-3 shrink-0 text-xs">{task.current_item_id ? "打开本周记录" : "续写"}</span>
        </Button>)}</div>}
    </DialogContent>
  </Dialog>
}
