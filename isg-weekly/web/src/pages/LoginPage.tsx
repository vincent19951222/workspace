/*
 * 登录页：简洁商务登录卡（方案 §11），行为与一期一致
 */
import { useEffect, useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { useBoard } from "@/store"

export function LoginPage() {
  const { login } = useBoard()
  const [name, setName] = useState("")
  const [password, setPassword] = useState("")
  const [err, setErr] = useState("")
  const [busy, setBusy] = useState(false)
  const nameRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    document.title = "登录 · 信息系统组周报看板"
    nameRef.current?.focus()
  }, [])

  const doLogin = async () => {
    if (busy) return
    if (!name.trim() || !password) {
      setErr("请输入姓名和密码")
      return
    }
    setBusy(true)
    setErr("")
    try {
      await login(name.trim(), password)
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-dvh items-center justify-center bg-background px-4 py-6">
      <div className="w-full max-w-[360px] rounded-xl border border-border bg-card px-8 py-9">
        <div className="flex flex-col items-center text-center">
          <div className="flex size-10 items-center justify-center rounded-lg bg-primary text-lg font-bold text-white">
            周
          </div>
          <h1 className="mt-4 text-lg font-bold">信息系统组 · 周报看板</h1>
          <div className="mt-1 text-[13px] text-zinc-500">请登录后继续</div>
        </div>
        {err && (
          <div className="mt-5 rounded-md bg-status-stop-soft px-3 py-2 text-center text-[13px] text-status-stop">
            {err}
          </div>
        )}
        <form
          onSubmit={(e) => {
            e.preventDefault()
            void doLogin()
          }}
          className="mt-6 grid gap-3.5"
        >
          <div>
            <label htmlFor="login-name" className="mb-1 block text-[13px] font-medium">姓名</label>
            <Input
              id="login-name"
              ref={nameRef}
              value={name}
              onChange={(e) => setName(e.target.value)}
              autoComplete="username"
              placeholder="输入你的姓名"
            />
          </div>
          <div>
            <label htmlFor="login-password" className="mb-1 block text-[13px] font-medium">密码</label>
            <Input
              id="login-password"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              placeholder="输入密码"
            />
          </div>
          <Button type="submit" className="mt-1 w-full" disabled={busy}>
            登 录
          </Button>
        </form>
        <div className="mt-6 text-center text-xs text-zinc-500">
          内部工具 · 平等互信 · 首次登录请修改初始密码
        </div>
      </div>
    </div>
  )
}
