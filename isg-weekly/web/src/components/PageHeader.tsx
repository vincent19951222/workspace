import type { ReactNode } from "react"
import { Skeleton } from "@/components/ui/skeleton"

/* 看板、个人页与加载态共用标题基线和底部留白。 */
export function PageHeader({
  title,
  description,
  actions,
}: {
  title: ReactNode
  description?: ReactNode
  actions?: ReactNode
}) {
  return (
    <header className="page-header no-print flex flex-wrap items-start justify-between gap-x-6 gap-y-4 border-b border-border pb-6">
      <div className="min-w-0 flex-1 basis-64">
        <h1 className="flex flex-wrap items-center gap-2 text-2xl leading-8 font-semibold tracking-tight">{title}</h1>
        {description && <div className="num mt-2 flex min-h-5 flex-wrap items-center gap-x-3 gap-y-1 text-[13px] leading-5 text-zinc-500">
          {description}
        </div>}
      </div>
      {actions && <div className="flex min-h-9 flex-wrap items-center gap-2">{actions}</div>}
    </header>
  )
}

export function PageHeaderSkeleton() {
  return (
    <PageHeader
      title={<Skeleton className="h-8 w-40" />}
      description={<Skeleton className="h-5 w-full max-w-72" />}
    />
  )
}
