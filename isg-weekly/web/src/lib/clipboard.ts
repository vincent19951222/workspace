/* 内网 HTTP 下 Clipboard API 不可用时，兼容浏览器的复制命令。 */
export async function copyText(text: string): Promise<void> {
  if (navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(text); return } catch { /* 尝试兼容方式 */ }
  }
  const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
  const input = document.createElement("textarea")
  input.value = text
  input.readOnly = true
  input.style.position = "fixed"
  input.style.opacity = "0"
  document.body.appendChild(input)
  try {
    input.select()
    if (!document.execCommand("copy")) throw new Error("浏览器不允许复制")
  } finally { input.remove(); previous?.focus() }
}
