import { useEffect, useRef, useState } from "react"
import { Check, X } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { api } from "@/lib/api"
import type { Board } from "@/types"
import { cn } from "@/lib/utils"

type ExportStatus = {
  stage: "read" | "fonts" | "generate" | "download" | "done" | "error"
  completed: number
  weekLabel: string
  fonts?: { completed: number; total: number }
  error?: string
}
const steps = ["读取数据", "嵌入字体", "生成文件", "发起下载"]

export function ExportMenu({ weekId, weekLabel }: { weekId: number | null; weekLabel: string }) {
  const [exporting, setExporting] = useState(false)
  const [status, setStatus] = useState<ExportStatus | null>(null)
  const busy = useRef(false)
  const attempt = useRef(0)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const exportReport = async () => {
    if (weekId === null || busy.current) return
    const selectedWeek = weekId
    const exportAttempt = ++attempt.current
    busy.current = true
    setExporting(true)
    setStatus({ stage: "read", completed: 0, weekLabel })
    try {
      const [board, exporter] = await Promise.all([
        api<Board>(`/api/weeks/${selectedWeek}/board`),
        import("@/lib/exportHtml"),
      ])
      if (board.week.id !== selectedWeek) throw new Error("导出周次不一致，请重试")
      if (!mounted.current) return
      const html = await exporter.buildReportHtml(board, new Date().toISOString(), progress => {
        if (!mounted.current || !busy.current || attempt.current !== exportAttempt) return
        if (progress.stage === "fonts") setStatus({ stage: "fonts", completed: 1, weekLabel: board.week.label, fonts: progress })
        else setStatus({ stage: "generate", completed: 2, weekLabel: board.week.label })
      })
      if (!mounted.current) return
      setStatus({ stage: "download", completed: 3, weekLabel: board.week.label })
      const url = URL.createObjectURL(new Blob([html], { type: "text/html;charset=utf-8" }))
      const link = document.createElement("a")
      link.href = url
      link.download = `信息系统组周报-${board.week.label.replace(/[\\/:*?"<>|]/g, "-")}.html`
      document.body.appendChild(link)
      try { link.click() } finally {
        link.remove()
        // 给浏览器时间接管下载，随后释放文件 URL。
        window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      }
      setStatus({ stage: "done", completed: 4, weekLabel: board.week.label })
    } catch (error) {
      if (mounted.current) setStatus(previous => ({
        stage: "error", completed: previous?.completed ?? 0, weekLabel: previous?.weekLabel ?? weekLabel,
        error: `导出失败：${error instanceof Error ? error.message : String(error)}`,
      }))
    } finally {
      busy.current = false
      if (mounted.current) setExporting(false)
    }
  }

  const message = status?.stage === "read" ? "正在读取全员最新已保存数据…"
    : status?.stage === "fonts" ? `正在嵌入字体（${status.fonts?.completed ?? 0} / ${status.fonts?.total ?? 4}）…`
    : status?.stage === "generate" ? "正在生成完整 HTML 汇报…"
    : status?.stage === "download" ? "正在发起浏览器下载…"
    : status?.stage === "done" ? "已发起下载，请在浏览器下载列表中查看 HTML 文件。"
    : status?.error

  return <><DropdownMenu>
    <DropdownMenuTrigger asChild>
      <Button variant="outline" size="sm" disabled={exporting || weekId === null} aria-busy={exporting}>
        {exporting ? "导出中…" : "导出"}
      </Button>
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem onSelect={() => { void exportReport() }}>当前周完整汇报 HTML</DropdownMenuItem>
      <p className="px-2 py-1.5 text-xs text-zinc-500">当前所选周 · 全员周报 · 仅包含已保存内容</p>
    </DropdownMenuContent>
  </DropdownMenu>
    {status && <section aria-label="HTML 导出进度" className="fixed inset-x-4 bottom-4 z-40 rounded-lg border border-border bg-background p-4 shadow-lg sm:left-auto sm:right-6 sm:w-96">
      <div className="flex items-start justify-between gap-3">
        <div><h2 className="text-sm font-semibold">{status.stage === "done" ? "HTML 已生成" : status.stage === "error" ? "导出未完成" : "正在导出周报"}</h2><p className="mt-1 text-xs text-zinc-500">{status.weekLabel} 周 · 全员完整周报</p></div>
        {!exporting && <Button variant="ghost" size="icon" className="size-7 shrink-0" aria-label="关闭导出进度" onClick={() => setStatus(null)}><X size={16} aria-hidden="true" /></Button>}
      </div>
      <div className="mt-4 flex items-center justify-between gap-2 text-xs text-zinc-500"><span>步骤进度</span><span>{status.completed} / 4 步骤完成</span></div>
      <progress aria-label="HTML 导出步骤进度" max={4} value={status.completed} className="mt-2 block h-1.5 w-full overflow-hidden rounded-full appearance-none [&::-webkit-progress-bar]:bg-zinc-100 [&::-webkit-progress-value]:bg-primary [&::-moz-progress-bar]:bg-primary" />
      <ol className="mt-3 grid grid-cols-4 gap-2">
        {steps.map((step, index) => <li key={step} aria-current={exporting && index === status.completed ? "step" : undefined} className={cn("text-[11px] text-zinc-500", exporting && index === status.completed && "font-semibold text-primary-deep")}><span className="mb-1 flex h-4 items-center">{index < status.completed ? <Check size={14} className="text-status-done" aria-hidden="true" /> : index + 1}</span>{step}</li>)}
      </ol>
      <p role={status.stage === "error" ? "alert" : "status"} aria-live={status.stage === "error" ? "assertive" : "polite"} className={cn("mt-4 text-xs leading-5", status.stage === "error" ? "text-destructive" : "text-zinc-600")}>{message}</p>
      {status.stage === "error" && <Button variant="outline" size="sm" className="mt-3" onClick={() => { void exportReport() }}>重试</Button>}
    </section>}
  </>
}
