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

function Root() {
  const { phase, boardError, me } = useBoard()
  const modals = useModals()

  if (phase === "loading") {
    return (
      <div className="flex min-h-screen items-center justify-center text-sm text-zinc-400">
        {boardError ? `服务异常：${boardError}` : "加载中"}
      </div>
    )
  }
  if (phase === "guest") return <LoginPage />

  return (
    <>
      <Shell />
      {me?.mustChange && <PasswordModal forced />}
      {modals.passwordOpen && <PasswordModal />}
      {modals.catsOpen && (
        <CatsModal open onOpenChange={(o) => { if (!o) modals.closeCats() }} />
      )}
      {modals.membersOpen && (
        <MembersModal open onOpenChange={(o) => { if (!o) modals.closeMembers() }} />
      )}
      <ItemModal target={modals.itemTarget} onClose={modals.closeItem} />
      <Toaster />
    </>
  )
}

export default function App() {
  return (
    <BoardProvider>
      <ConfirmProvider>
        <ModalProvider>
          <Root />
        </ModalProvider>
      </ConfirmProvider>
    </BoardProvider>
  )
}
