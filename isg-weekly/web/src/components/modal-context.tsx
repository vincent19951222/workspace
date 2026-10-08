/* 业务弹窗的开关状态：集中在 App 层渲染，页面通过 hook 打开 */
import {
  createContext,
  useCallback,
  useContext,
  useState,
  useEffect, useRef,
  type ReactNode,
} from "react"
import type { Item, ContinuationDraft } from "@/types"
import { useBoard } from "@/store"

interface Modals {
  passwordOpen: boolean
  openPassword: () => void
  closePassword: () => void
  catsOpen: boolean
  openCats: () => void
  closeCats: () => void
  membersOpen: boolean
  openMembers: () => void
  closeMembers: () => void
  /* item === null 表示新增；否则编辑（含历史草稿完善） */
  itemTarget: Item | null | undefined
  continuation: ContinuationDraft | null
  openContinuation: (draft: ContinuationDraft) => void
  openItem: (item?: Item | null) => void
  closeItem: () => void
}

const Ctx = createContext<Modals | null>(null)

export function ModalProvider({ children }: { children: ReactNode }) {
  const [passwordOpen, setPasswordOpen] = useState(false)
  const [catsOpen, setCatsOpen] = useState(false)
  const [membersOpen, setMembersOpen] = useState(false)
  const [itemTarget, setItemTarget] = useState<Item | null | undefined>(undefined)
  const [continuation, setContinuation] = useState<ContinuationDraft | null>(null)
  const { me } = useBoard()
  const previousUser = useRef<number | null>(null)
  useEffect(() => {
    if (previousUser.current && previousUser.current !== me?.id) { setItemTarget(undefined); setContinuation(null) }
    previousUser.current = me?.id ?? null
  }, [me?.id])

  const value: Modals = {
    passwordOpen,
    openPassword: useCallback(() => setPasswordOpen(true), []),
    closePassword: useCallback(() => setPasswordOpen(false), []),
    catsOpen,
    openCats: useCallback(() => setCatsOpen(true), []),
    closeCats: useCallback(() => setCatsOpen(false), []),
    membersOpen,
    openMembers: useCallback(() => setMembersOpen(true), []),
    closeMembers: useCallback(() => setMembersOpen(false), []),
    itemTarget,
    continuation,
    openContinuation: useCallback((draft: ContinuationDraft) => { setContinuation(draft); setItemTarget(null) }, []),
    openItem: useCallback((item?: Item | null) => { setContinuation(null); setItemTarget(item ?? null) }, []),
    closeItem: useCallback(() => { setItemTarget(undefined); setContinuation(null) }, []),
  }

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useModals(): Modals {
  const v = useContext(Ctx)
  if (!v) throw new Error("useModals 必须在 ModalProvider 内使用")
  return v
}
