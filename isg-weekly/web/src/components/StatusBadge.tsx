import { Badge } from "@/components/ui/badge"
import { cn } from "@/lib/utils"

/* 状态三色徽章（方案 §2.1）：进行中 墨色 / 已完成 绿 / 停滞 琥珀 */
export function StatusBadge({ status, className }: { status: string; className?: string }) {
  const st = status || "进行中"
  const variant = st === "已完成" ? "done" : st === "停滞" ? "stop" : "prog"
  return (
    <Badge variant={variant} className={cn("num", className)}>
      {st}
    </Badge>
  )
}
