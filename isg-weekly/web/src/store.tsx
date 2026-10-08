import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react"
import { api, ApiError } from "@/lib/api"
import { toast } from "@/components/ui/sonner"
import { useUnsaved } from "@/components/UnsavedChanges"
import { currentMonday } from "@/lib/format"
import type { Board, Category, Me, User, View, Week } from "@/types"

interface Bootstrap { me: Me; users: User[]; cats: Category[]; weeks: Week[] }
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
  refreshing: boolean
  editMode: boolean
  boot: () => Promise<void>
  login: (name: string, password: string) => Promise<void>
  logout: () => Promise<void>
  setRoute: (weekId: number, view: View, editing?: boolean) => Promise<boolean>
  writeMyReport: () => Promise<void>
  toggleEdit: () => Promise<void>
  markPasswordChanged: () => void
  refreshBoard: (keepEdit?: boolean) => Promise<boolean>
  refreshCurrent: () => Promise<void>
  refreshBootstrap: () => Promise<void>
  reorderLocal: (memberId: number, ids: number[]) => void
}
const Ctx = createContext<BoardStore | null>(null)
const message = (e: unknown) => e instanceof Error ? e.message : String(e)

export function BoardProvider({ children }: { children: ReactNode }) {
  const { requestLeave } = useUnsaved()
  const [phase, setPhase] = useState<BoardStore["phase"]>("loading")
  const [me, setMe] = useState<Me | null>(null)
  const [users, setUsers] = useState<User[]>([])
  const [cats, setCats] = useState<Category[]>([])
  const [weeks, setWeeks] = useState<Week[]>([])
  const [weekId, setWeekId] = useState<number | null>(null)
  const [view, setView] = useState<View>("all")
  const [board, setBoard] = useState<Board | null>(null)
  const [boardError, setBoardError] = useState<string | null>(null)
  const [editMode, setEditMode] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const route = useRef<{ weekId: number | null; view: View }>({ weekId: null, view: "all" })
  const weeksRef = useRef(weeks)
  const meRef = useRef(me)
  weeksRef.current = weeks
  meRef.current = me
  const generation = useRef(0)
  const metadataGeneration = useRef(0)
  const acceptedHash = useRef(location.hash)
  const mounted = useRef(true)

  const applyBootstrap = (b: Bootstrap) => {
    setMe(b.me); setUsers(b.users); setCats(b.cats); setWeeks(b.weeks)
    meRef.current = b.me
    weeksRef.current = b.weeks
  }
  const loadBoard = useCallback(async (wid: number, clear = false): Promise<boolean> => {
    const token = ++generation.current
    if (clear) setBoard(null)
    setBoardError(null)
    setRefreshing(true)
    try {
      const b = await api<Board>(`/api/weeks/${wid}/board`)
      if (!mounted.current || token !== generation.current) return false
      setBoard(b); setCats(b.cats)
      return true
    } catch (e) {
      if (mounted.current && token === generation.current) setBoardError(message(e))
      return false
    } finally {
      if (mounted.current && token === generation.current) setRefreshing(false)
    }
  }, [])

  const applyHash = useCallback(async (wks: Week[], editing = false) => {
    const match = /^#\/w\/(\d+)\/(\d+|all)$/.exec(location.hash)
    const wid = wks.find(w => w.id === Number(match?.[1]))?.id ?? wks.find(w => w.date_anchor === currentMonday())?.id ?? wks[0]?.id ?? null
    const vw: View = match ? (match[2] !== "all" ? Number(match[2]) : "all") : meRef.current?.id ?? "all"
    const changedWeek = route.current.weekId !== wid
    route.current = { weekId: wid, view: vw }
    setWeekId(wid); setView(vw); setEditMode(editing || (!match && vw === meRef.current?.id))
    acceptedHash.current = wid === null ? "" : `#/w/${wid}/${vw}`
    history.replaceState(null, "", acceptedHash.current || location.pathname)
    if (wid !== null) await loadBoard(wid, changedWeek)
  }, [loadBoard])

  const boot = useCallback(async () => {
    const token = ++generation.current
    const metadataToken = ++metadataGeneration.current
    try {
      const b = await api<Bootstrap>("/api/bootstrap")
      if (!mounted.current || token !== generation.current || metadataToken !== metadataGeneration.current) return
      const sameUser = meRef.current?.id === b.me.id
      if (meRef.current && !sameUser) setBoard(null)
      applyBootstrap(b); setPhase("ready")
      if (sameUser && route.current.weekId !== null) await loadBoard(route.current.weekId)
      else await applyHash(b.weeks)
    } catch (e) {
      if (!mounted.current || token !== generation.current) return
      if (e instanceof ApiError && e.status === 401) setPhase("guest")
      else setBoardError(message(e))
    }
  }, [applyHash, loadBoard])

  useEffect(() => {
    mounted.current = true
    void boot()
    const expired = () => { ++generation.current; setRefreshing(false); setPhase("guest") }
    const onHash = async () => {
      const destination = location.hash
      if (destination === acceptedHash.current) return
      history.replaceState(null, "", acceptedHash.current || location.pathname)
      if (!await requestLeave()) return
      history.replaceState(null, "", destination || location.pathname)
      await applyHash(weeksRef.current)
    }
    window.addEventListener("session-expired", expired)
    window.addEventListener("hashchange", onHash)
    return () => {
      mounted.current = false; ++generation.current
      window.removeEventListener("session-expired", expired)
      window.removeEventListener("hashchange", onHash)
    }
  }, [boot, applyHash, requestLeave])

  const setRoute = async (wid: number, vw: View, editing = false) => {
    if (!await requestLeave()) return false
    const hash = `#/w/${wid}/${vw}`
    if (location.hash !== hash) history.pushState(null, "", hash)
    await applyHash(weeksRef.current, editing)
    return true
  }
  const refreshBoard = async (keepEdit = true) => {
    const wid = route.current.weekId
    if (wid === null) return false
    const ok = await loadBoard(wid)
    if (ok && !keepEdit) setEditMode(false)
    return ok
  }
  const refreshBootstrap = async () => {
    const token = ++metadataGeneration.current
    const b = await api<Bootstrap>("/api/bootstrap")
    if (token !== metadataGeneration.current) return
    applyBootstrap(b)
    setBoard(prev => prev ? { ...prev, cats: b.cats } : prev)
  }
  const refreshCurrent = async () => {
    if (refreshing || !await requestLeave()) return
    const wid = route.current.weekId
    if (wid === null) { await boot(); return }
    const token = ++generation.current
    const metadataToken = ++metadataGeneration.current
    setRefreshing(true)
    try {
      const [meta, latest] = await Promise.all([api<Bootstrap>("/api/bootstrap"), api<Board>(`/api/weeks/${wid}/board`)])
      if (token !== generation.current) return
      if (metadataToken === metadataGeneration.current) applyBootstrap(meta)
      setCats(latest.cats); setBoard(latest); setBoardError(null)
      toast("已刷新，显示最新内容")
    } catch (e) {
      if (token === generation.current) { setBoardError(message(e)); toast("刷新失败：" + message(e)) }
    } finally { if (token === generation.current) setRefreshing(false) }
  }
  const value: BoardStore = {
    phase, me, users, cats, weeks, weekId, view, board, boardError, refreshing, editMode, boot,
    login: async (name, password) => { await api("/api/login", { method: "POST", body: { name, password } }); await boot() },
    logout: async () => {
      if (!await requestLeave()) return
      try {
        await api("/api/logout", { method: "POST" })
        ++generation.current; setRefreshing(false); setBoard(null); setMe(null); setPhase("guest")
      } catch (e) { toast("退出失败：" + message(e)) }
    },
    setRoute,
    writeMyReport: async () => {
      const current = weeksRef.current.find(w => w.date_anchor === currentMonday())
      if (current && me) await setRoute(current.id, me.id, true)
      else toast("请先刷新，获取本周周报")
    },
    toggleEdit: async () => { if (!editMode || await requestLeave()) setEditMode(!editMode) },
    markPasswordChanged: () => setMe(prev => prev ? { ...prev, mustChange: false } : prev),
    refreshBoard, refreshCurrent, refreshBootstrap,
    reorderLocal: (memberId, ids) => setBoard(prev => prev ? { ...prev, members: prev.members.map(m => {
      if (m.id !== memberId) return m
      const byId = new Map(m.items.map(i => [i.id, i]))
      return { ...m, items: ids.map(id => byId.get(id)).filter((i): i is NonNullable<typeof i> => !!i) }
    }) } : prev),
  }
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}
export function useBoard(): BoardStore {
  const value = useContext(Ctx)
  if (!value) throw new Error("useBoard 必须在 BoardProvider 内使用")
  return value
}
