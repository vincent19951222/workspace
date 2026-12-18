/**
 * 将剪贴板中的富文本 HTML（微信公众号、飞书、Notion、Word、网页）
 * 转换为干净的 Markdown，保留标题、表格、代码块与段落边界。
 */

export interface HtmlPasteStats {
  headings: number;
  tables: number;
  codeBlocks: number;
  lists: number;
  quotes: number;
}

export interface HtmlPasteResult {
  markdown: string;
  stats: HtmlPasteStats;
}

const BLOCK_TAGS = new Set([
  "ADDRESS",
  "ARTICLE",
  "ASIDE",
  "BLOCKQUOTE",
  "DD",
  "DETAILS",
  "DIV",
  "DL",
  "DT",
  "FIELDSET",
  "FIGCAPTION",
  "FIGURE",
  "FOOTER",
  "FORM",
  "H1",
  "H2",
  "H3",
  "H4",
  "H5",
  "H6",
  "HEADER",
  "HR",
  "LI",
  "MAIN",
  "NAV",
  "OL",
  "P",
  "PRE",
  "SECTION",
  "TABLE",
  "UL",
]);

const SKIP_TAGS = new Set([
  "BUTTON",
  "IFRAME",
  "INPUT",
  "LINK",
  "META",
  "NOSCRIPT",
  "SCRIPT",
  "SELECT",
  "STYLE",
  "SVG",
  "TEXTAREA",
  "TITLE",
]);

function cleanRawText(text: string): string {
  return text
    .replace(/[\u200b\u200c\u200d\ufeff]/g, "")
    .replace(/\u00a0/g, " ");
}

function looksLikeExistingMarkdown(plain: string): boolean {
  const s = plain.replace(/\r\n/g, "\n").trim();
  if (!s) return false;
  if (/^#{1,6}\s+\S/m.test(s)) return true;
  if (/^```/m.test(s)) return true;
  if (/^\|.+\|\s*\n\|[\s:-]+\|/m.test(s)) return true;
  if (/^>\s+\S/m.test(s)) return true;
  return false;
}

function looksLikeIdePlainCodeHtml(html: string): boolean {
  // VS Code 等代码编辑器复制纯文本时常在外层包一层带 Consolas/Menlo 等宽字体的 <div>，但无标题/表格/段落标签
  const hasRichStructure = /<(h[1-6]|table|blockquote|ul|ol|p|section|article|strong|b|hr)\b/i.test(html);
  if (hasRichStructure) return false;
  return /font-family\s*:\s*[^;]*(Consolas|Menlo|Monaco|JetBrains|Courier|monospace)/i.test(html);
}

export function shouldConvertHtmlPaste(html: string, plain: string): boolean {
  if (!html || !html.trim()) return false;
  if (looksLikeExistingMarkdown(plain)) return false;
  if (looksLikeIdePlainCodeHtml(html)) return false;
  return /<(h[1-6]|table|pre|blockquote|ul|ol|p|section|div|strong|b|hr)\b/i.test(html);
}

function isWechatCodeSnippet(el: Element): boolean {
  const cls = (el.getAttribute("class") || "").toLowerCase();
  return cls.includes("code-snippet") && !cls.includes("line-index");
}

function isLineNumberGutter(el: Element): boolean {
  const cls = (el.getAttribute("class") || "").toLowerCase();
  return (
    cls.includes("line-index") ||
    cls.includes("line-number") ||
    cls.includes("lineno") ||
    cls.includes("gutter")
  );
}

function inferCodeLanguage(el: Element, code: string): string {
  const cls = `${el.getAttribute("class") || ""} ${el.querySelector("code")?.getAttribute("class") || ""}`;
  const m = cls.match(/(?:language-|lang-|code-snippet__)([a-z0-9_+-]+)/i);
  if (m) {
    const lang = m[1].toLowerCase();
    if (!["fix", "wrap", "box", "js-code", "plain"].includes(lang)) {
      return lang;
    }
  }
  const trimmed = code.trim();
  if (/^(?:SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|WITH)\b/i.test(trimmed)) return "sql";
  if (/^MSH\|/.test(trimmed)) return "hl7";
  return "";
}

function extractCodeText(root: Element): string {
  const clone = root.cloneNode(true) as Element;
  clone.querySelectorAll("style, script, .code-snippet__line-index, [class*='line-number'], [class*='lineno']").forEach((n) => n.remove());

  const parts: string[] = [];
  const walk = (node: Node) => {
    if (node.nodeType === Node.TEXT_NODE) {
      parts.push(cleanRawText(node.textContent || ""));
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    const el = node as Element;
    if (SKIP_TAGS.has(el.tagName) || isLineNumberGutter(el)) return;
    if (el.tagName === "BR") {
      parts.push("\n");
      return;
    }
    const isLineBlock = el.tagName === "DIV" || el.tagName === "P" || el.tagName === "LI";
    if (isLineBlock && parts.length > 0 && !parts[parts.length - 1].endsWith("\n")) {
      parts.push("\n");
    }
    for (const child of Array.from(el.childNodes)) {
      walk(child);
    }
    if (isLineBlock && parts.length > 0 && !parts[parts.length - 1].endsWith("\n")) {
      parts.push("\n");
    }
  };
  walk(clone);

  return parts
    .join("")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .replace(/^\n+|\n+$/g, "");
}

function hasBlockChild(el: Element): boolean {
  for (const child of Array.from(el.children)) {
    if (BLOCK_TAGS.has(child.tagName)) return true;
  }
  return false;
}

function isBoldStyle(el: Element): boolean {
  const style = (el.getAttribute("style") || "").toLowerCase();
  if (!style.includes("font-weight")) return false;
  return /font-weight\s*:\s*(bold|bolder|[6-9]00)\b/.test(style);
}

function renderInline(node: Node, insideHeading = false): string {
  if (node.nodeType === Node.TEXT_NODE) {
    return cleanRawText(node.textContent || "").replace(/\s+/g, " ");
  }
  if (node.nodeType !== Node.ELEMENT_NODE) return "";
  const el = node as Element;
  const tag = el.tagName;
  if (SKIP_TAGS.has(tag) || tag === "IMG" || isLineNumberGutter(el)) return "";
  if (tag === "BR") return "\n";

  const inner = Array.from(el.childNodes)
    .map((c) => renderInline(c, insideHeading))
    .join("");

  if (tag === "CODE") {
    const cleaned = inner.trim().replace(/`/g, "\\`");
    return cleaned ? `\`${cleaned}\`` : "";
  }
  if ((tag === "STRONG" || tag === "B" || (tag === "SPAN" && isBoldStyle(el))) && !insideHeading) {
    const trimmed = inner.trim();
    if (!trimmed) return "";
    // 保留外围空格，避免把前后英文词粘一起
    const lead = /^\s/.test(inner) ? " " : "";
    const trail = /\s$/.test(inner) ? " " : "";
    return `${lead}**${trimmed}**${trail}`;
  }
  if (tag === "A") {
    const href = (el.getAttribute("href") || "").trim();
    const label = inner.trim();
    if (label && /^https?:\/\//i.test(href) && label !== href) {
      return `[${label}](${href})`;
    }
    return label;
  }
  return inner;
}

function normalizeInlineBlock(raw: string): string {
  return raw
    .split("\n")
    .map((line) => line.replace(/[ \t]+/g, " ").trim())
    .filter((line, idx, arr) => line !== "" || (idx > 0 && idx < arr.length - 1 && arr[idx - 1] !== ""))
    .join("\n")
    .trim();
}

function renderTable(tableEl: Element): string | null {
  const rowEls = Array.from(tableEl.querySelectorAll("tr")).filter((tr) => tr.closest("table") === tableEl);
  const matrix: string[][] = [];

  for (const tr of rowEls) {
    const cellEls = Array.from(tr.children).filter((c) => c.tagName === "TH" || c.tagName === "TD");
    if (!cellEls.length) continue;
    const cells = cellEls.map((cell) => {
      const txt = cleanRawText(cell.textContent || "")
        .replace(/\s+/g, " ")
        .trim()
        .replace(/\|/g, "\\|");
      return txt;
    });
    if (cells.some((c) => c.length > 0)) {
      matrix.push(cells);
    }
  }

  if (matrix.length < 2) return null;
  const maxCols = Math.max(...matrix.map((r) => r.length));
  // 微信排版常拿 1 列表格当装饰边框，仅对 >= 2 列真实数据表转 Markdown 表格
  if (maxCols < 2) return null;

  const padRow = (row: string[]) => {
    const out = row.slice(0, maxCols);
    while (out.length < maxCols) out.push("");
    return `| ${out.join(" | ")} |`;
  };

  const lines = [
    padRow(matrix[0]),
    `| ${Array.from({ length: maxCols }, () => "---").join(" | ")} |`,
    ...matrix.slice(1).map(padRow),
  ];
  return lines.join("\n");
}

export function htmlToCleanMarkdown(html: string): HtmlPasteResult {
  const parser = new DOMParser();
  const doc = parser.parseFromString(html, "text/html");
  doc.querySelectorAll("style, script, meta, link, noscript, iframe, svg").forEach((n) => n.remove());

  const stats: HtmlPasteStats = {
    headings: 0,
    tables: 0,
    codeBlocks: 0,
    lists: 0,
    quotes: 0,
  };
  let seenH1 = false;

  const blocks: string[] = [];

  const pushBlock = (text: string) => {
    const cleaned = text.trim();
    if (cleaned) blocks.push(cleaned);
  };

  const renderElementBlocks = (el: Element): void => {
    const tag = el.tagName;
    if (SKIP_TAGS.has(tag) || isLineNumberGutter(el)) return;

    // 1. Code block (<pre> or WeChat code-snippet container)
    if (tag === "PRE" || isWechatCodeSnippet(el)) {
      const code = extractCodeText(el);
      if (code) {
        const lang = inferCodeLanguage(el, code);
        pushBlock(`\`\`\`${lang}\n${code}\n\`\`\``);
        stats.codeBlocks += 1;
      }
      return;
    }

    // 2. Table
    if (tag === "TABLE") {
      const mdTable = renderTable(el);
      if (mdTable) {
        pushBlock(mdTable);
        stats.tables += 1;
        return;
      }
      // 1 列装饰表格降级按普通子块遍历
      for (const child of Array.from(el.children)) {
        renderElementBlocks(child);
      }
      return;
    }

    // 3. Headings
    if (/^H[1-6]$/.test(tag)) {
      const rawLevel = Number(tag.slice(1));
      const text = normalizeInlineBlock(renderInline(el, true)).replace(/\n+/g, " ").trim();
      if (text) {
        let level = rawLevel;
        if (rawLevel === 1) {
          level = seenH1 ? 2 : 1;
          seenH1 = true;
        } else if (rawLevel > 4) {
          level = 4;
        }
        pushBlock(`${"#".repeat(level)} ${text}`);
        stats.headings += 1;
      }
      return;
    }

    // 4. Horizontal rule
    if (tag === "HR") {
      pushBlock("---");
      return;
    }

    // 5. Blockquote
    if (tag === "BLOCKQUOTE") {
      const subBlocks = collectChildBlocks(el);
      if (subBlocks.length) {
        const quoted = subBlocks
          .join("\n\n")
          .split("\n")
          .map((l) => (l.trim() ? `> ${l}` : ">"))
          .join("\n");
        pushBlock(quoted);
        stats.quotes += 1;
      }
      return;
    }

    // 6. Lists
    if (tag === "UL" || tag === "OL") {
      const ordered = tag === "OL";
      const items: string[] = [];
      let num = 1;
      for (const li of Array.from(el.children)) {
        if (li.tagName !== "LI") continue;
        const text = normalizeInlineBlock(renderInline(li, false)).replace(/\n+/g, " ").trim();
        if (text) {
          items.push(ordered ? `${num}. ${text}` : `- ${text}`);
          num += 1;
        }
      }
      if (items.length) {
        pushBlock(items.join("\n"));
        stats.lists += 1;
      }
      return;
    }

    // 7. Generic containers with nested block children
    if (hasBlockChild(el)) {
      let inlineBuf = "";
      const flushInline = () => {
        const cleaned = normalizeInlineBlock(inlineBuf);
        if (cleaned) pushBlock(cleaned);
        inlineBuf = "";
      };

      for (const child of Array.from(el.childNodes)) {
        if (child.nodeType === Node.ELEMENT_NODE && BLOCK_TAGS.has((child as Element).tagName)) {
          flushInline();
          renderElementBlocks(child as Element);
        } else {
          inlineBuf += renderInline(child, false);
        }
      }
      flushInline();
      return;
    }

    // 8. Leaf block (p / section / div / figcaption)
    const text = normalizeInlineBlock(renderInline(el, false));
    if (text) {
      pushBlock(text);
    }
  };

  const collectChildBlocks = (container: Element): string[] => {
    const startLen = blocks.length;
    for (const child of Array.from(container.childNodes)) {
      if (child.nodeType === Node.ELEMENT_NODE) {
        renderElementBlocks(child as Element);
      } else if (child.nodeType === Node.TEXT_NODE) {
        const cleaned = normalizeInlineBlock(cleanRawText(child.textContent || ""));
        if (cleaned) pushBlock(cleaned);
      }
    }
    return blocks.splice(startLen);
  };

  renderElementBlocks(doc.body);

  const markdown = blocks
    .join("\n\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();

  return { markdown, stats };
}

export function formatHtmlPasteSummary(stats: HtmlPasteStats): string {
  const parts: string[] = [];
  if (stats.headings > 0) parts.push(`${stats.headings} 个标题`);
  if (stats.tables > 0) parts.push(`${stats.tables} 张表格`);
  if (stats.codeBlocks > 0) parts.push(`${stats.codeBlocks} 段代码`);
  if (stats.lists > 0) parts.push(`${stats.lists} 组列表`);
  if (stats.quotes > 0) parts.push(`${stats.quotes} 段引用`);
  if (parts.length > 0) {
    return `已保留富文本格式（识别 ${parts.join("、")}）`;
  }
  return "已整理富文本段落边界";
}
