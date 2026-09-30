/*
 * 页面骨架（Linear 式通铺工作台）：
 * 纯白应用画布；顶栏与 tabs 行 100% 宽、sticky、底部 hairline；
 * 顶栏内部与主内容共用 max-w-[1400px] 容器对齐（gutter 16/24/40）。
 */
import { useEffect } from "react"
import { CaretLeft, CaretRight } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Avatar, AvatarFallback } from "@/components/ui/avatar"
import { toast } from "@/components/ui/sonner"
import { DashboardPage } from "@/pages/DashboardPage"
import { MemberPage } from "@/pages/MemberPage"
import { useBoard } from "@/store"
import { useModals } from "@/components/modal-context"
import { cn } from "@/lib/utils"

/* 全站统一内容容器：左右 gutter <768px 16px，md 24px，lg 40px */
export const CONTAINER = "mx-auto max-w-[1400px] px-4 md:px-6 lg:px-10"

export function Shell() {
  const { weeks, weekId, view, setRoute, me, users } = useBoard()

  const week = weeks.find((w) => w.id === weekId)
  const idx = weeks.findIndex((w) => w.id === weekId)

  useEffect(() => {
    document.title = `${week ? week.label + " 周" : "周报"} · 信息系统组周报看板`
  }, [week])

  return (
    <div className="min-h-screen bg-background">
      {/* 顶栏：通栏 sticky，底部 hairline */}
      <header className="no-print sticky top-0 z-30 border-b border-border bg-background">
        <div className={cn(CONTAINER, "flex h-16 items-center gap-3")}>
          {/* 品牌标识 */}
          <div className="flex items-center gap-2.5">
            <div className="flex size-9 flex-none items-center justify-center rounded-lg bg-primary text-[15px] font-bold text-white">
              周
            </div>
            <div className="leading-tight">
              <div className="text-[13px] font-bold">信息系统组</div>
              <div className="text-[11px] text-zinc-500">周报看板</div>
            </div>
          </div>
          <div className="flex-1" />

          {/* 周步进器 */}
          {idx >= 0 && (
            <div className="flex items-center gap-1">
              <Button
                variant="ghost"
                size="icon"
                className="size-8"
                disabled={idx >= weeks.length - 1}
                title="上一周"
                onClick={() => setRoute(weeks[idx + 1].id, view)}
              >
                <CaretLeft size={15} weight="bold" />
              </Button>
              <DropdownMenu>
                <DropdownMenuTrigger className="outline-none focus-visible:ring-[3px] focus-visible:ring-ring/30">
                  <span className="flex min-w-[96px] items-center justify-center gap-1.5 rounded-md px-2 py-1.5 text-sm font-semibold transition-colors hover:bg-zinc-100">
                    {week?.label}
                    <span className="text-xs font-normal text-zinc-400">周</span>
                    {idx === 0 && (
                      <span className="rounded-full bg-primary px-1.5 py-px text-[10px] font-semibold text-white">
                        最新
                      </span>
                    )}
                  </span>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="center" className="max-h-72 w-36 overflow-y-auto">
                  {weeks.map((w) => (
                    <DropdownMenuItem
                      key={w.id}
                      onSelect={() => setRoute(w.id, view)}
                      className={cn(w.id === weekId && "font-semibold text-primary")}
                    >
                      <span className="num">{w.label}</span> 周
                      {weeks.findIndex((x) => x.id === w.id) === 0 && (
                        <span className="ml-auto rounded-full bg-primary px-1.5 py-px text-[10px] font-semibold text-white">
                          最新
                        </span>
                      )}
                    </DropdownMenuItem>
                  ))}
                </DropdownMenuContent>
              </DropdownMenu>
              <Button
                variant="ghost"
                size="icon"
                className="size-8"
                disabled={idx <= 0}
                title="下一周"
                onClick={() => setRoute(weeks[idx - 1].id, view)}
              >
                <CaretRight size={15} weight="bold" />
              </Button>
            </div>
          )}

          {/* 用户区 */}
          <UserArea />
        </div>

        {/* 成员 tabs */}
        <nav className={cn(CONTAINER, "flex flex-wrap items-center gap-x-1")}>
          <Tab active={view === "all"} onClick={() => weekId != null && setRoute(weekId, "all")}>
            小组看板
          </Tab>
          {users.map((u) => (
            <Tab
              key={u.id}
              active={view === u.id}
              onClick={() => weekId != null && setRoute(weekId, u.id)}
            >
              {u.name}
              {u.id === me?.id && (
                <span className="ml-1 rounded-full bg-zinc-100 px-1.5 py-px text-[10px] font-medium text-zinc-500">
                  我
                </span>
              )}
            </Tab>
          ))}
        </nav>
      </header>

      {/* 主内容：同一容器 */}
      <main className={cn("main-wrap", CONTAINER, "pt-7 pb-16")}>
        {view === "all" ? <DashboardPage /> : <MemberPage />}
      </main>
    </div>
  )
}

function Tab({
  children,
  active,
  onClick,
}: {
  children: React.ReactNode
  active: boolean
  onClick: () => void
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        "border-b-2 border-transparent px-3 py-2.5 text-sm transition-colors hover:text-foreground",
        active ? "border-primary font-semibold text-foreground" : "text-zinc-500"
      )}
    >
      {children}
    </button>
  )
}

/* 用户区：头像下拉菜单，行为与一期一致 */
function UserArea() {
  const { me, logout } = useBoard()
  const modals = useModals()
  return (
    <DropdownMenu>
      <DropdownMenuTrigger className="ml-1 rounded-full align-middle outline-none focus-visible:ring-[3px] focus-visible:ring-ring/30">
        <Avatar className="size-8">
          <AvatarFallback className="text-[12px]">{me?.name.slice(0, 1)}</AvatarFallback>
        </Avatar>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-44">
        <DropdownMenuItem onSelect={() => modals.openPassword()}>修改密码</DropdownMenuItem>
        <DropdownMenuItem onSelect={() => modals.openMembers()}>
          成员管理
          <span className="ml-auto text-xs text-zinc-400">互信</span>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => modals.openCats()}>工作类目</DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          onSelect={() => {
            location.href = "/api/export"
            toast("已开始下载全量数据")
          }}
        >
          导出全部数据
          <span className="ml-auto text-xs text-zinc-400">JSON</span>
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem className="text-zinc-600" onSelect={() => void logout()}>
          退出登录
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
