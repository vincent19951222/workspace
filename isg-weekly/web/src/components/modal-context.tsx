/* 业务弹窗的开关状态：集中在 App 层渲染，页面通过 hook 打开 */
import {
  createContext,
  useCallback,
  useContext,
  useState,
  type ReactNode,
} from "react"
import type { Item } from "@/types"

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
  openItem: (item?: Item | null) => void
  closeItem: () => void
}

const Ctx = createContext<Modals | null>(null)

export function ModalProvider({ children }: { children: ReactNode }) {
  const [passwordOpen, setPasswordOpen] = useState(false)
  const [catsOpen, setCatsOpen] = useState(false)
  const [membersOpen, setMembersOpen] = useState(false)
  const [itemTarget, setItemTarget] = useState<Item | null | undefined>(undefined)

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
    openItem: useCallback((item?: Item | null) => setItemTarget(item ?? null), []),
    closeItem: useCallback(() => setItemTarget(undefined), []),
  }

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useModals(): Modals {
  const v = useContext(Ctx)
  if (!v) throw new Error("useModals 必须在 ModalProvider 内使用")
  return v
}
