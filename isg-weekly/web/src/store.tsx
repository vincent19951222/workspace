/*
 * 全局状态（方案 §5）：单一 BoardProvider
 * 持有当前周、视图、看板聚合数据、本人信息；
 * 动作走 API 后重新拉取看板聚合，与一期 refreshBoard 语义一致。
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react"
import { api, ApiError } from "@/lib/api"
import { toast } from "@/components/ui/sonner"
import type { Board, Category, Me, User, View, Week } from "@/types"

interface Bootstrap {
  me: Me
  users: User[]
  cats: Category[]
  weeks: Week[]
}

interface BoardStore {
  phase: "loading" | "guest" | "ready"
  me: Me | null
  users: User[]
  cats: Category[]
  weeks: Week[]
  weekId: number | null
  view: View
  board: Board | null
  boardError: string | null
  editMode: boolean
  boot: () => Promise<void>
  login: (name: string, password: string) => Promise<void>
  logout: () => Promise<void>
  setRoute: (weekId: number, view: View) => void
  toggleEdit: () => void
  markPasswordChanged: () => void
  refreshBoard: (keepEdit?: boolean) => Promise<void>
  refreshBootstrap: () => Promise<void>
  reorderLocal: (memberId: number, ids: number[]) => void
}

const Ctx = createContext<BoardStore | null>(null)

function parseHash(): { weekId: number; view: View } | null {
  const m = /^#\/w\/(\d+)\/(\d+|all)$/.exec(location.hash || "")
  if (!m) return null
  return { weekId: +m[1], view: m[2] === "all" ? "all" : +m[2] }
}

export function BoardProvider({ children }: { children: ReactNode }) {
  const [phase, setPhase] = useState<"loading" | "guest" | "ready">("loading")
  const [me, setMe] = useState<Me | null>(null)
  const [users, setUsers] = useState<User[]>([])
  const [cats, setCats] = useState<Category[]>([])
  const [weeks, setWeeks] = useState<Week[]>([])
  const [weekId, setWeekId] = useState<number | null>(null)
  const [view, setView] = useState<View>("all")
  const [board, setBoard] = useState<Board | null>(null)
  const [boardError, setBoardError] = useState<string | null>(null)
  const [editMode, setEditMode] = useState(false)

  const weeksRef = useRef<Week[]>([])
  weeksRef.current = weeks
  const weekIdRef = useRef<number | null>(null)
  weekIdRef.current = weekId
  const viewRef = useRef<View>("all")
  viewRef.current = view

  const loadBoard = useCallback(async (wid: number) => {
    try {
      const b = await api<Board>(`/api/weeks/${wid}/board`)
      setBoard(b)
      setBoardError(null)
    } catch (e) {
      setBoard(null)
      setBoardError(e instanceof Error ? e.message : String(e))
    }
  }, [])

  /* 与一期 applyHash 一致：解析 hash，缺省回最新周 / 小组看板，非法周回退 */
  const applyHash = useCallback(
    (wks: Week[]) => {
      const parsed = parseHash()
      let wid: number | null
      let vw: View
      if (parsed) {
        wid = parsed.weekId
        vw = parsed.view
      } else {
        wid = wks[0] ? wks[0].id : null
        vw = "all"
      }
      if (!wks.some((w) => w.id === wid) && wks.length) {
        wid = wks[0].id
      }
      setWeekId(wid)
      setView(vw)
      setEditMode(false)
      if (wid != null) loadBoard(wid)
    },
    [loadBoard]
  )

  const boot = useCallback(async () => {
    try {
      const b = await api<Bootstrap>("/api/bootstrap")
      setMe(b.me)
      setUsers(b.users)
      setCats(b.cats)
      setWeeks(b.weeks)
      setPhase("ready")
      applyHash(b.weeks)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        setMe(null)
        setPhase("guest")
        return
      }
      setBoard(null)
      setBoardError(e instanceof Error ? e.message : String(e))
    }
  }, [applyHash])

  useEffect(() => {
    void boot()
    const onHash = () => applyHash(weeksRef.current)
    window.addEventListener("hashchange", onHash)
    return () => window.removeEventListener("hashchange", onHash)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const login = useCallback(
    async (name: string, password: string) => {
      await api("/api/login", { method: "POST", body: { name, password } })
      location.hash = ""
      await boot()
    },
    [boot]
  )

  const logout = useCallback(async () => {
    try {
      await api("/api/logout", { method: "POST" })
    } catch {
      /* 忽略 */
    }
    location.hash = ""
    setMe(null)
    setPhase("guest")
  }, [])

  const setRoute = useCallback((wid: number, vw: View) => {
    location.hash = `#/w/${wid}/${vw === "all" ? "all" : vw}`
  }, [])

  const toggleEdit = useCallback(() => setEditMode((v) => !v), [])

  const markPasswordChanged = useCallback(() => {
    setMe((prev) => (prev ? { ...prev, mustChange: false } : prev))
  }, [])

  /* 与一期 refreshBoardKeepEdit 同语义：重新拉取看板聚合，默认停留在编辑态 */
  const refreshBoard = useCallback(
    async (keepEdit = true) => {
      const wid = weekIdRef.current
      if (wid == null) return
      try {
        const b = await api<Board>(`/api/weeks/${wid}/board`)
        setBoard(b)
        setBoardError(null)
        if (!keepEdit) setEditMode(false)
      } catch (e) {
        toast("刷新失败：" + (e instanceof Error ? e.message : String(e)))
      }
    },
    []
  )

  const refreshBootstrap = useCallback(async () => {
    try {
      const b = await api<Bootstrap>("/api/bootstrap")
      setMe(b.me)
      setUsers(b.users)
      setCats(b.cats)
      setWeeks(b.weeks)
      /* 类目变化同步进当前看板（一期把 board.cats 指向最新 bootstrap.cats） */
      setBoard((prev) => (prev ? { ...prev, cats: b.cats } : prev))
    } catch {
      /* 保持现状 */
    }
  }, [])

  /* 拖拽/上下移的本地即时重排；持久化由调用方负责 */
  const reorderLocal = useCallback((memberId: number, ids: number[]) => {
    setBoard((prev) => {
      if (!prev) return prev
      return {
        ...prev,
        members: prev.members.map((m) => {
          if (m.id !== memberId) return m
          const byId = new Map(m.items.map((i) => [i.id, i]))
          const items = ids
            .map((id) => byId.get(id))
            .filter((i): i is NonNullable<typeof i> => !!i)
          return { ...m, items }
        }),
      }
    })
  }, [])

  const value = useMemo<BoardStore>(
    () => ({
      phase,
      me,
      users,
      cats,
      weeks,
      weekId,
      view,
      board,
      boardError,
      editMode,
      boot,
      login,
      logout,
      setRoute,
      toggleEdit,
      markPasswordChanged,
      refreshBoard,
      refreshBootstrap,
      reorderLocal,
    }),
    [
      phase,
      me,
      users,
      cats,
      weeks,
      weekId,
      view,
      board,
      boardError,
      editMode,
      boot,
      login,
      logout,
      setRoute,
      toggleEdit,
      markPasswordChanged,
      refreshBoard,
      refreshBootstrap,
      reorderLocal,
    ]
  )

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useBoard(): BoardStore {
  const v = useContext(Ctx)
  if (!v) throw new Error("useBoard 必须在 BoardProvider 内使用")
  return v
}
