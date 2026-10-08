import { createContext, useContext, useEffect, useRef, useState, useCallback, type ReactNode } from "react"
import { AlertDialog, AlertDialogContent, AlertDialogHeader, AlertDialogTitle, AlertDialogDescription, AlertDialogFooter } from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"

interface Draft {
  dirty: boolean
  busy: boolean
  save: () => Promise<boolean>
  discard: () => void
}
interface Guard {
  register: (key: string, draft: React.MutableRefObject<Draft>) => () => void
  requestLeave: (key?: string) => Promise<boolean>
}
const Context = createContext<Guard | null>(null)

export function UnsavedProvider({ children }: { children: ReactNode }) {
  const drafts = useRef(new Map<string, React.MutableRefObject<Draft>>())
  const pending = useRef<((result: boolean) => void) | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const register = useCallback((key: string, draft: React.MutableRefObject<Draft>) => {
    drafts.current.set(key, draft)
    return () => { drafts.current.delete(key) }
  }, [])
  const finish = (result: boolean) => {
    const resolve = pending.current
    pending.current = null
    setSelected(null)
    setSaving(false)
    resolve?.(result)
  }
  const requestLeave = useCallback(async (key?: string): Promise<boolean> => {
    if (pending.current) return false
    const entries = [...drafts.current.entries()].filter(([k]) => !key || k === key).reverse()
    if (entries.some(([, ref]) => ref.current.busy)) return false
    for (const [name, ref] of entries) {
      if (!ref.current.dirty) continue
      const result = await new Promise<boolean>((resolve) => {
        pending.current = resolve
        setSelected(name)
      })
      if (!result) return false
    }
    return true
  }, [])
  useEffect(() => {
    const leave = (e: BeforeUnloadEvent) => {
      if ([...drafts.current.values()].some((ref) => ref.current.dirty || ref.current.busy)) {
        e.preventDefault()
        e.returnValue = ""
      }
    }
    window.addEventListener("beforeunload", leave)
    return () => window.removeEventListener("beforeunload", leave)
  }, [])
  return <Context.Provider value={{ register, requestLeave }}>
    {children}
    <AlertDialog open={selected !== null}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>还有未保存的修改</AlertDialogTitle>
          <AlertDialogDescription>保存后继续，或放弃这次修改。也可以留下继续编辑。</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <Button variant="outline" disabled={saving} onClick={() => finish(false)}>继续编辑</Button>
          <Button variant="outline" disabled={saving} onClick={() => {
            if (selected) drafts.current.get(selected)?.current.discard()
            finish(true)
          }}>放弃修改</Button>
          <Button disabled={saving} onClick={async () => {
            if (!selected) return
            setSaving(true)
            try {
              if (await drafts.current.get(selected)?.current.save()) finish(true)
              else finish(false)
            } finally { setSaving(false) }
          }}>{saving ? "保存中…" : "保存并返回"}</Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </Context.Provider>
}

export function useUnsaved() {
  const context = useContext(Context)
  if (!context) throw new Error("缺少 UnsavedProvider")
  return context
}

export function useDraft(key: string, draft: Draft) {
  const { register } = useUnsaved()
  const ref = useRef(draft)
  ref.current = draft
  useEffect(() => register(key, ref), [key, register])
}
