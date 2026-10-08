import logo from "@/mindray-logo.png?inline"
import { cn } from "@/lib/utils"

/** 官网品牌图标；内嵌图片使导出的周报也可离线显示。 */
export function MindrayLogo({ className }: { className?: string }) {
  return <img src={logo} alt="Mindray 迈瑞" width={36} height={36} className={cn("size-9 shrink-0", className)} />
}
