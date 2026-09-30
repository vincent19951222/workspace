/*
 * 修改密码（含首次登录强制改密）：与一期 openPasswordModal 行为一致
 * 强制态不可关闭（无 X、点遮罩/Esc 不生效），提供「退出登录」
 */
import { useState } from "react"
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
import { useBoard } from "@/store"

export function PasswordModal({ forced = false }: { forced?: boolean }) {
  const { logout, markPasswordChanged } = useBoard()
  const [open, setOpen] = useState(true)
  const [oldPassword, setOldPassword] = useState("")
  const [newPassword, setNewPassword] = useState("")
  const [confirm2, setConfirm2] = useState("")
  const [err, setErr] = useState("")

  const submit = async () => {
    setErr("")
    if (newPassword.length < 4) {
      setErr("新密码至少 4 位")
      return
    }
    if (newPassword !== confirm2) {
      setErr("两次输入的新密码不一致")
      return
    }
    try {
      await api("/api/me/password", {
        method: "POST",
        body: { oldPassword, newPassword },
      })
      markPasswordChanged()
      setOpen(false)
      toast("密码已修改")
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!forced) setOpen(o)
      }}
    >
      <DialogContent
        className={`sm:max-w-sm ${forced ? "[&_[data-slot=dialog-close]]:hidden" : ""}`}
        onInteractOutside={(e) => {
          if (forced) e.preventDefault()
        }}
        onEscapeKeyDown={(e) => {
          if (forced) e.preventDefault()
        }}
      >
        <DialogHeader>
          <DialogTitle>
            {forced ? "首次登录 · 请修改初始密码" : "修改密码"}
          </DialogTitle>
          {forced && (
            <DialogDescription>
              检测到你还在使用初始密码，修改后才能录入周报。
            </DialogDescription>
          )}
        </DialogHeader>
        <div className="grid gap-3">
          <div>
            <label className="mb-1 block text-[13px] font-medium">当前密码</label>
            <Input
              type="password"
              value={oldPassword}
              onChange={(e) => setOldPassword(e.target.value)}
              autoComplete="current-password"
            />
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-[13px] font-medium">
                新密码（至少 4 位）
              </label>
              <Input
                type="password"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                autoComplete="new-password"
              />
            </div>
            <div>
              <label className="mb-1 block text-[13px] font-medium">确认新密码</label>
              <Input
                type="password"
                value={confirm2}
                onChange={(e) => setConfirm2(e.target.value)}
                autoComplete="new-password"
                onKeyDown={(e) => {
                  if (e.key === "Enter") void submit()
                }}
              />
            </div>
          </div>
          {err && (
            <div className="rounded-md bg-status-stop-soft px-3 py-2 text-[13px] text-status-stop">
              {err}
            </div>
          )}
        </div>
        <DialogFooter className={forced ? "sm:justify-between" : ""}>
          {forced && (
            <Button
              variant="outline"
              onClick={() => {
                void logout()
              }}
            >
              退出登录
            </Button>
          )}
          <Button onClick={() => void submit()}>确认修改</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
