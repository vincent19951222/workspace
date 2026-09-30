/*
 * Promise 化确认弹窗（AlertDialog），与一期 confirmModal 语义一致：
 * 取消 / 关闭 / Esc 均 resolve(false)，确认 resolve(true)
 */
import {
  createContext,
  useCallback,
  useContext,
  useState,
  type ReactNode,
} from "react"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"

type ConfirmFn = (title: string, text: string) => Promise<boolean>

const Ctx = createContext<ConfirmFn>(() => Promise.resolve(false))

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<{ title: string; text: string; resolve: (v: boolean) => void } | null>(null)

  const confirm = useCallback<ConfirmFn>(
    (title, text) =>
      new Promise<boolean>((resolve) => {
        setState({ title, text, resolve })
      }),
    []
  )

  const close = (v: boolean) => {
    state?.resolve(v)
    setState(null)
  }

  return (
    <Ctx.Provider value={confirm}>
      {children}
      <AlertDialog open={!!state} onOpenChange={(open) => { if (!open) close(false) }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{state?.title}</AlertDialogTitle>
            <AlertDialogDescription className="text-foreground/80 whitespace-pre-line">
              {state?.text}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel onClick={() => close(false)}>取消</AlertDialogCancel>
            <AlertDialogAction onClick={() => close(true)} autoFocus>
              确认
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Ctx.Provider>
  )
}

export function useConfirm(): ConfirmFn {
  return useContext(Ctx)
}
