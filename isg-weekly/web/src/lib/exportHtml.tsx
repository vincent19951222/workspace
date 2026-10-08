import { renderToStaticMarkup } from "react-dom/server.browser"
import css from "@/index.css?inline"
import { ReportSnapshot } from "@/components/ReportSnapshot"
import type { Board } from "@/types"

const navigationScript = `(() => {
  const nav = document.querySelector('nav[aria-label="汇报目录"]');
  const update = () => {
    const target = location.hash && document.getElementById(location.hash.slice(1));
    const part = target && target.closest('.snapshot-part');
    const active = part && !part.hasAttribute('data-group') ? '#' + part.id : '#statistics';
    for (const link of nav.querySelectorAll('a')) {
      if (link.getAttribute('href') === active) link.setAttribute('aria-current', 'location');
      else link.removeAttribute('aria-current');
    }
    const selected = nav.querySelector('[aria-current="location"]');
    if (selected) {
      const bounds = nav.getBoundingClientRect();
      const tab = selected.getBoundingClientRect();
      const padding = parseFloat(getComputedStyle(nav).paddingLeft);
      if (tab.left < bounds.left + padding) nav.scrollLeft += tab.left - bounds.left - padding;
      else if (tab.right > bounds.right - padding) nav.scrollLeft += tab.right - bounds.right + padding;
    }
    if (target) { target.setAttribute('tabindex', '-1'); target.focus({ preventScroll: true }); }
  };
  nav.addEventListener('click', event => {
    const link = event.target.closest('a');
    if (link && link.hash === location.hash) update();
  });
  window.addEventListener('hashchange', update);
  update();
})();`

const snapshotCss = `
  .snapshot-section { scroll-margin-top: 160px; }
  @media screen {
    .snapshot-part:not([data-group]) { display: none; }
    main:has(.snapshot-part:target, .snapshot-part :target) .snapshot-part { display: none; }
    main:has(.snapshot-part:target, .snapshot-part :target) .snapshot-part:is(:target, :has(:target)) { display: block; }
  }
  nav a[aria-current="location"] { color: var(--primary-deep); background: var(--accent); font-weight: 600; }
  @media print {
    .snapshot-header { position: static; }
    .snapshot-header nav { display: none; }
    .snapshot-section { break-inside: auto; }
    h2, h3, h4, h5, h6 { break-after: avoid; }
  }
`

export type HtmlExportProgress = { stage: "fonts"; completed: number; total: number } | { stage: "generate" }

async function embedFonts(onProgress?: (progress: HtmlExportProgress) => void): Promise<string> {
  const urls = [...new Set([...css.matchAll(/url\(["']?([^\)"']+)["']?\)/g)].map(match => match[1]))]
  let completed = 0
  onProgress?.({ stage: "fonts", completed, total: urls.length })
  const replacements = await Promise.all(urls.map(async url => {
    const response = await fetch(url, { cache: "force-cache" })
    if (!response.ok) throw new Error(`字体读取失败（${response.status}），请重试`)
    const bytes = new Uint8Array(await response.arrayBuffer())
    if (String.fromCharCode(...bytes.subarray(0, 4)) !== "wOF2") throw new Error("字体文件无效，请重试")
    let binary = ""
    for (let offset = 0; offset < bytes.length; offset += 8192) binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192))
    onProgress?.({ stage: "fonts", completed: ++completed, total: urls.length })
    return [url, `data:font/woff2;base64,${btoa(binary)}`] as const
  }))
  const embedded = new Map(replacements)
  return css.replace(/url\(["']?([^\)"']+)["']?\)/g, (_, url: string) => `url("${embedded.get(url)}")`)
}

/** CSS 和字体生成失败时拒绝导出，避免下载不能独立显示的半成品。 */
export async function buildReportHtml(board: Board, exportedAt: string, onProgress?: (progress: HtmlExportProgress) => void): Promise<string> {
  const styles = await embedFonts(onProgress)
  onProgress?.({ stage: "generate" })
  // 先让进度反馈绘制，再同步生成完整文档。
  await new Promise<void>(resolve => window.setTimeout(resolve, 0))
  return "<!doctype html>\n" + renderToStaticMarkup(
    <html lang="zh-CN">
      <head>
        <meta charSet="utf-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <meta httpEquiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'" />
        <title>信息系统组周报 · {board.week.label} 周</title>
        <style dangerouslySetInnerHTML={{ __html: styles + snapshotCss }} />
      </head>
      <body>
        <ReportSnapshot board={board} exportedAt={exportedAt} />
        <script dangerouslySetInnerHTML={{ __html: navigationScript }} />
      </body>
    </html>,
  )
}
