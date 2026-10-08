/*
 * 成员管理：仅维护者可加人 / 重置密码
 */
import { useEffect, useState } from "react"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { toast } from "@/components/ui/sonner"
import { api } from "@/lib/api"
import type { User } from "@/types"
import { useBoard } from "@/store"

export function MembersModal({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const { me, users, refreshBootstrap, refreshBoard } = useBoard()
  const [name, setName] = useState("")
  const [password, setPassword] = useState("")
  const [busy, setBusy] = useState(false)
  const [resetTarget, setResetTarget] = useState<User | null>(null)

  const doAdd = async () => {
    if (!name.trim() || password.length < 4) {
      toast("姓名必填，初始密码至少 4 位")
      return
    }
    setBusy(true)
    try {
      await api("/api/users", { method: "POST", body: { name: name.trim(), password } })
      toast(`已添加成员「${name.trim()}」`)
      onOpenChange(false)
      setName("")
      setPassword("")
      await refreshBootstrap()
      await refreshBoard()
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <Dialog open={open && !!me?.canManageMembers} onOpenChange={onOpenChange}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>成员管理</DialogTitle>
            <DialogDescription>由维护者新增成员或协助重置密码。</DialogDescription>
          </DialogHeader>
          <div className="max-h-64 overflow-y-auto">
            {users.map((u) => (
              <div key={u.id} className="flex items-center gap-2 rounded-md px-1 py-2 text-sm">
                <span className="font-medium">
                  {u.name}
                  {u.id === me?.id && (
                    <span className="ml-1 text-[11px] font-semibold text-primary">我</span>
                  )}
                </span>
                <button
                  type="button"
                  className="ml-auto rounded-md px-2.5 py-1 text-xs text-zinc-500 transition-colors hover:bg-zinc-100 hover:text-foreground"
                  onClick={() => setResetTarget(u)}
                >
                  重置密码
                </button>
              </div>
            ))}
          </div>
          <div className="flex flex-wrap gap-2">
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="新成员姓名"
              className="min-w-[130px] flex-1"
            />
            <Input
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="初始密码（≥4 位）"
              className="min-w-[130px] flex-1"
            />
            <Button size="sm" onClick={() => void doAdd()} disabled={busy}>
              添加成员
            </Button>
          </div>
          <p className="text-xs leading-relaxed text-zinc-500">
            重置后对方需重新登录并修改初始密码。请把新密码通过可靠渠道告知对方。
          </p>
        </DialogContent>
      </Dialog>

      <ResetPasswordDialog user={me?.canManageMembers ? resetTarget : null} onClose={() => setResetTarget(null)} />
    </>
  )
}

function ResetPasswordDialog({ user, onClose }: { user: User | null; onClose: () => void }) {
  const [pwd, setPwd] = useState("")
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    setPwd("")
  }, [user])

  const doReset = async () => {
    if (pwd.length < 4) {
      toast("密码至少 4 位")
      return
    }
    setBusy(true)
    try {
      await api(`/api/users/${user!.id}/reset-password`, {
        method: "POST",
        body: { password: pwd },
      })
      toast(`已重置「${user!.name}」的密码`)
      setPwd("")
      onClose()
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={!!user} onOpenChange={(o) => { if (!o) onClose() }}>
      <DialogContent className="sm:max-w-sm">
        <DialogHeader>
          <DialogTitle>重置「{user?.name}」的密码</DialogTitle>
          <DialogDescription>
            设置新密码（至少 4 位），重置后对方首次登录需重新设置密码。请线下告知对方。
          </DialogDescription>
        </DialogHeader>
        <Input
          type="password"
          value={pwd}
          onChange={(e) => setPwd(e.target.value)}
          placeholder="新密码（至少 4 位）"
          onKeyDown={(e) => {
            if (e.key === "Enter") void doReset()
          }}
        />
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            取消
          </Button>
          <Button onClick={() => void doReset()} disabled={busy}>
            确认重置
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
