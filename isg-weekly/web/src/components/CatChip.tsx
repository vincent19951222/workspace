import { cn } from "@/lib/utils"

/* 类目 chip：低饱和淡底 + 同色相深字（方案 §2.1 / §6.3） */
export function CatChip({ name, color, className }: { name: string; color: string; className?: string }) {
  return (
    <span
      title={name}
      className={cn(
        "inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap",
        className
      )}
      style={{
        backgroundColor: `color-mix(in srgb, ${color} 11%, white)`,
        color: `color-mix(in srgb, ${color} 75%, var(--foreground))`,
      }}
    >
      {name}
    </span>
  )
}

/* 类目 8px 小色点（分布条用，色相只出现在点上） */
export function CatDot({ color, className }: { color: string; className?: string }) {
  return (
    <span
      className={cn("inline-block size-2 shrink-0 rounded-full", className)}
      style={{ backgroundColor: color }}
    />
  )
}
