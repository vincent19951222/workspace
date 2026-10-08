import { BoardProvider, useBoard } from "@/store"
import { ConfirmProvider } from "@/components/ConfirmDialog"
import { ModalProvider, useModals } from "@/components/modal-context"
import { PasswordModal } from "@/components/PasswordModal"
import { CatsModal } from "@/components/CatsModal"
import { MembersModal } from "@/components/MembersModal"
import { ItemModal } from "@/components/ItemModal"
import { Toaster } from "@/components/ui/sonner"
import { LoginPage } from "@/pages/LoginPage"
import { Shell } from "@/pages/Shell"
import { UnsavedProvider } from "@/components/UnsavedChanges"
import { Button } from "@/components/ui/button"

function Root() {
  const { phase, boardError, me, boot } = useBoard()
  const modals = useModals()

  if (phase === "loading") {
    return (
      <div className="flex min-h-dvh items-center justify-center text-sm text-zinc-400">
        {boardError ? <div>服务异常：{boardError}<Button variant="outline" onClick={() => void boot()}>重试</Button></div> : "加载中"}
      </div>
    )
  }
  if (phase === "guest" && !me) return <LoginPage />

  return (
    <>
      {phase === "guest" && <div className="fixed inset-0 z-[100] overflow-auto bg-background"><LoginPage /></div>}
      <div inert={phase === "guest"}><Shell /></div>
      {me?.mustChange && <PasswordModal forced />}
      {modals.passwordOpen && <PasswordModal />}
      {modals.catsOpen && (
        <CatsModal open onOpenChange={(o) => { if (!o) modals.closeCats() }} />
      )}
      {modals.membersOpen && (
        <MembersModal open onOpenChange={(o) => { if (!o) modals.closeMembers() }} />
      )}
      <ItemModal target={modals.itemTarget} continuation={modals.continuation} suspended={phase === "guest"} onClose={modals.closeItem} />
      <Toaster />
    </>
  )
}

export default function App() {
  return (
    <UnsavedProvider>
    <BoardProvider>
      <ConfirmProvider>
        <ModalProvider>
          <Root />
        </ModalProvider>
      </ConfirmProvider>
    </BoardProvider>
    </UnsavedProvider>
  )
}
