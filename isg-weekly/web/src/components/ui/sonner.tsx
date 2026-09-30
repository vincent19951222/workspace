import { Toaster as SonnerToaster, toast } from "sonner"

function Toaster() {
  return (
    <SonnerToaster
      position="top-center"
      richColors={false}
      toastOptions={{
        style: {
          background: "#18181b",
          color: "#fff",
          border: "none",
          borderRadius: "8px",
          fontSize: "13px",
        },
      }}
    />
  )
}

export { Toaster, toast }
