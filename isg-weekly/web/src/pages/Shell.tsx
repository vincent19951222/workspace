/*
 * 页面骨架（Linear 式通铺工作台）：
 * 纯白应用画布；顶栏与 tabs 行 100% 宽、sticky、底部 hairline；
 * 顶栏内部与主内容共用 max-w-[1400px] 容器对齐（gutter 16/24/40）。
 */
import { useEffect, useLayoutEffect, useRef } from "react"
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
import { currentMonday } from "@/lib/format"
import { copyText } from "@/lib/clipboard"
import { orderMembers } from "@/lib/memberOrder"
import { ExportMenu } from "@/components/ExportMenu"

/* 全站统一内容容器：左右 gutter <768px 16px，md 24px，lg 40px */
export const CONTAINER = "mx-auto max-w-[1400px] px-4 md:px-6 lg:px-10"

export function Shell() {
  const { weeks, weekId, view, setRoute, me, users, refreshing, refreshCurrent, boardError } = useBoard()
  const navRef = useRef<HTMLElement>(null)
  const navUsers = orderMembers(users)

  const week = weeks.find((w) => w.id === weekId)
  const idx = weeks.findIndex((w) => w.id === weekId)

  useLayoutEffect(() => {
    window.scrollTo({ top: 0, behavior: "instant" })
    const nav = navRef.current
    const active = nav?.querySelector('[aria-current="page"]')
    if (!nav || !active) return
    const bounds = nav.getBoundingClientRect()
    const tab = active.getBoundingClientRect()
    const padding = parseFloat(getComputedStyle(nav).paddingLeft)
    if (tab.left < bounds.left + padding) {
      nav.scrollLeft += tab.left - bounds.left - padding
    } else if (tab.right > bounds.right - padding) {
      nav.scrollLeft += tab.right - bounds.right + padding
    }
  }, [weekId, view])

  useEffect(() => {
    document.title = `${week ? week.label + " 周" : "周报"} · 信息系统组周报看板`
  }, [week])

  return (
    <div className="min-h-dvh bg-background">
      {/* 顶栏：通栏 sticky，底部 hairline */}
      <header className="no-print sticky top-0 z-30 border-b border-border bg-background">
        <div className={cn(CONTAINER, "flex flex-wrap items-center gap-x-3 gap-y-2 py-3 sm:min-h-16")}>
          {/* 品牌标识 */}
          <div className="flex shrink-0 items-center gap-2.5">
            <div className="flex size-9 flex-none items-center justify-center rounded-lg bg-primary text-[15px] font-bold text-white">
              周
            </div>
            <div className="leading-tight">
              <div className="text-[13px] font-bold">信息系统组</div>
              <div className="text-[11px] text-zinc-500">周报看板</div>
            </div>
          </div>
          <div className="hidden sm:block sm:flex-1" />

          {/* 周步进器 */}
          {idx >= 0 && (
            <div className="order-last col-span-2 flex items-center justify-center gap-1 sm:order-none">
              <Button
                variant="ghost"
                size="icon"
                className="size-8"
                disabled={idx >= weeks.length - 1}
                title="上一周"
                aria-label="上一周"
                onClick={() => setRoute(weeks[idx + 1].id, view)}
              >
                <CaretLeft size={15} weight="bold" />
              </Button>
              <DropdownMenu>
                <DropdownMenuTrigger aria-label={`${week?.label ?? ""}周，选择周报周次`} className="rounded-md outline-none focus-visible:ring-[3px] focus-visible:ring-ring/30">
                  <span className="num flex min-w-[170px] items-center justify-center gap-1.5 rounded-md px-2 py-1.5 text-sm font-semibold transition-colors hover:bg-zinc-100">
                    {week?.label}
                    <span className="text-xs font-normal text-zinc-500">周</span>
                    {week?.date_anchor === currentMonday() && (
                      <span className="rounded-full bg-primary px-1.5 py-px text-[10px] font-semibold text-white">
                        本周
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
                      {w.date_anchor === currentMonday() && (
                        <span className="ml-auto rounded-full bg-primary px-1.5 py-px text-[10px] font-semibold text-white">
                          本周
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
                aria-label="下一周"
                onClick={() => setRoute(weeks[idx - 1].id, view)}
              >
                <CaretRight size={15} weight="bold" />
              </Button>
            </div>
          )}

          {/* 用户区 */}
          <Button variant="outline" size="sm" disabled={refreshing} onClick={() => void refreshCurrent()}>{refreshing ? "刷新中…" : "刷新"}</Button>
          <ExportMenu weekId={weekId} weekLabel={week?.label ?? ""} />
          <Button variant="ghost" size="sm" onClick={async () => {
            try { await copyText(location.href); toast("当前页面链接已复制，组员登录后可查看") }
            catch { toast("复制失败，请复制浏览器地址栏中的链接") }
          }}>复制链接</Button>
          <UserArea />
        </div>

        {/* 成员 tabs */}
        <nav ref={navRef} aria-label="周报视图" className={cn(CONTAINER, "flex items-center gap-x-1 overflow-x-auto overscroll-x-contain")}>
          <Tab active={view === "all"} onClick={() => weekId != null && setRoute(weekId, "all")}>
            小组看板
          </Tab>
          {navUsers.map((u) => (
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
      <main className={cn("main-wrap", CONTAINER, "pt-6 pb-12 sm:pt-8 sm:pb-16")}>
        {week && <p className="no-print mb-3 text-xs text-zinc-500">{week.date_anchor === currentMonday() ? "本周" : "历史周报"} · 他人更新后点击刷新即可查看</p>}
        {boardError && <div role="alert" className="no-print mb-4 rounded-md border p-3 text-sm">页面刷新失败：{boardError}<Button variant="outline" size="sm" disabled={refreshing} onClick={() => void refreshCurrent()}>重试刷新</Button></div>}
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
      aria-current={active ? "page" : undefined}
      className={cn(
        "shrink-0 border-b-2 border-transparent px-3 py-2.5 text-sm whitespace-nowrap outline-none transition-colors hover:text-foreground focus-visible:bg-accent focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring/50",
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
      <DropdownMenuTrigger aria-label={`${me?.name ?? "用户"}的账户菜单`} className="ml-1 shrink-0 rounded-full align-middle outline-none focus-visible:ring-[3px] focus-visible:ring-ring/30">
        <Avatar className="size-8">
          <AvatarFallback className="text-[12px]">{me?.name.slice(0, 1)}</AvatarFallback>
        </Avatar>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-44">
        <DropdownMenuItem onSelect={() => modals.openPassword()}>修改密码</DropdownMenuItem>
        {me?.canManageMembers && <DropdownMenuItem onSelect={() => modals.openMembers()}>
          成员管理
        </DropdownMenuItem>}
        <DropdownMenuItem onSelect={() => modals.openCats()}>工作类目</DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          onSelect={() => {
            location.href = "/api/export"
            toast("已开始下载全量数据")
          }}
        >
          导出全部数据
          <span className="ml-auto text-xs text-zinc-500">JSON</span>
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem className="text-zinc-600" onSelect={() => void logout()}>
          退出登录
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
