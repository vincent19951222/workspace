/*
 * 工作类目管理（一期只增不删）：与一期 openCatsModal 行为一致
 */
import { useState } from "react"
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Separator } from "@/components/ui/separator"
import { toast } from "@/components/ui/sonner"
import { api } from "@/lib/api"
import { CatDot } from "@/components/CatChip"
import { useBoard } from "@/store"

export function CatsModal({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const { board, refreshBootstrap } = useBoard()
  const [name, setName] = useState("")
  const [busy, setBusy] = useState(false)

  const cats = board?.cats ?? []
  const counts: Record<number, number> = {}
  board?.members.forEach((mm) =>
    mm.items.forEach((i) => {
      counts[i.cat_id] = (counts[i.cat_id] || 0) + 1
    })
  )

  const doAdd = async () => {
    const n = name.trim()
    if (!n) {
      toast("请输入类目名称")
      return
    }
    setBusy(true)
    try {
      await api("/api/cats", { method: "POST", body: { name: n } })
      toast(`已添加类目「${n}」`)
      await refreshBootstrap()
      setName("")
      onOpenChange(false)
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-sm">
        <DialogHeader>
          <DialogTitle>工作类目</DialogTitle>
        </DialogHeader>
        <div className="max-h-64 overflow-y-auto">
          {cats.map((c) => (
            <div key={c.id} className="flex items-center gap-2.5 rounded-md px-1 py-2 text-sm">
              <CatDot color={c.color} />
              <span className="font-medium">{c.name}</span>
              <span className="ml-auto text-xs text-zinc-400 num">
                本周 {counts[c.id] || 0} 项
              </span>
            </div>
          ))}
        </div>
        <Separator />
        <div className="flex gap-2">
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="新类目名称，如「知识管理」"
            maxLength={30}
            onKeyDown={(e) => {
              if (e.key === "Enter") void doAdd()
            }}
          />
          <Button size="sm" onClick={() => void doAdd()} disabled={busy}>
            添加类目
          </Button>
        </div>
        <p className="text-xs leading-relaxed text-zinc-500">
          类目为全组共享，所有成员都可新增，新增后立即对全组可见。一期不提供改名和删除，以保护历史周报的分类。
        </p>
      </DialogContent>
    </Dialog>
  )
}
