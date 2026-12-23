import { Extension, Mark, Node, mergeAttributes, type Editor } from "@tiptap/core";
import { closeHistory } from "@tiptap/pm/history";
import { Plugin, PluginKey, TextSelection, type EditorState, type Transaction } from "@tiptap/pm/state";
import { Decoration, DecorationSet, type EditorView } from "@tiptap/pm/view";
import { Fragment, Slice, type Node as PMNode } from "@tiptap/pm/model";
import { ReplaceAroundStep, ReplaceStep } from "@tiptap/pm/transform";
import Document from "@tiptap/extension-document";
import Text from "@tiptap/extension-text";
import Bold from "@tiptap/extension-bold";
import Italic from "@tiptap/extension-italic";
import Code from "@tiptap/extension-code";
import Highlight from "@tiptap/extension-highlight";
import Underline from "@tiptap/extension-underline";
import BulletList from "@tiptap/extension-bullet-list";
import OrderedList from "@tiptap/extension-ordered-list";
import ListItem from "@tiptap/extension-list-item";
import Paragraph from "@tiptap/extension-paragraph";
import HardBreak from "@tiptap/extension-hard-break";
import HorizontalRule from "@tiptap/extension-horizontal-rule";
import History from "@tiptap/extension-history";
import { VueNodeViewRenderer } from "@tiptap/vue-3";

import FigureGroupNodeView from "@/components/FigureGroupNodeView.vue";
import OriginalImageNodeView from "@/components/OriginalImageNodeView.vue";
import ProtectedTableNodeView from "@/components/ProtectedTableNodeView.vue";

const BilingualBulletList = BulletList.extend({
  addAttributes() {
    return {
      ...this.parent?.(),
      id: { default: () => `list_${Math.random().toString(36).slice(2, 10)}` },
      enItems: { default: null },
      enSourceHash: { default: null },
      enNeedsReview: { default: false },
    };
  },
});

const BilingualOrderedList = OrderedList.extend({
  addAttributes() {
    return {
      ...this.parent?.(),
      id: { default: () => `list_${Math.random().toString(36).slice(2, 10)}` },
      enItems: { default: null },
      enSourceHash: { default: null },
      enNeedsReview: { default: false },
    };
  },
});

const CustomDocument = Document.extend({
  content:
    "(bilingualHeading | bilingualPair | protectedCodeBlock | bulletList | orderedList | protectedTable | originalImage | figureGroupSlot | horizontalRule)+",
});

export const ZhHeading = Node.create({
  name: "zhHeading",
  content: "inline*",
  defining: true,
  parseHTML: () => [{ tag: "div.tt-zh-heading" }],
  renderHTML: ({ HTMLAttributes }) => ["div", mergeAttributes(HTMLAttributes, { class: "tt-zh-heading" }), 0],
});

export const EnHeading = Node.create({
  name: "enHeading",
  content: "inline*",
  defining: true,
  parseHTML: () => [{ tag: "div.tt-en-heading" }],
  renderHTML: ({ HTMLAttributes }) => ["div", mergeAttributes(HTMLAttributes, { class: "tt-en-heading" }), 0],
});

export const BilingualHeading = Node.create({
  name: "bilingualHeading",
  group: "block",
  content: "zhHeading enHeading",
  defining: true,
  addAttributes() {
    return {
      id: { default: () => `h_${Math.random().toString(36).slice(2, 10)}` },
      level: { default: 2 },
      enReady: { default: false },
      userEdited: { default: false },
    };
  },
  parseHTML: () => [{ tag: "div.tt-bilingual-heading" }],
  renderHTML: ({ node, HTMLAttributes }) => [
    "div",
    mergeAttributes(HTMLAttributes, {
      class: "tt-bilingual-heading",
      "data-heading-id": node.attrs.id || "",
      "data-level": String(node.attrs.level || 2),
      "data-en-ready": node.attrs.enReady ? "true" : "false",
    }),
    0,
  ],
});

/** 仅允许 http/https 的安全超链接标记，避免导入 Markdown 链接被 Tiptap 丢弃。 */
export const SafeLink = Mark.create({
  name: "link",
  inclusive: false,
  addAttributes() {
    return {
      href: { default: null },
    };
  },
  parseHTML() {
    return [{ tag: "a[href]" }];
  },
  renderHTML({ HTMLAttributes }) {
    const href = String(HTMLAttributes.href || "");
    if (!/^https?:\/\//i.test(href)) {
      return ["span", {}, 0];
    }
    return [
      "a",
      mergeAttributes(HTMLAttributes, {
        href,
        target: "_blank",
        rel: "noopener noreferrer",
      }),
      0,
    ];
  },
});

function genId(prefix: string): string {
  return `${prefix}_${Math.random().toString(36).slice(2, 10)}`;
}

export interface SplitPairResult {
  ok: boolean;
  keptEnOnFirst?: boolean;
  firstPairId?: string;
  secondPairId?: string;
}

/** 在当前 bilingualPair 处按光标拆段，或在块末尾插入新的 bilingualPair 段落组。 */
export function splitOrInsertBilingualPair(editor: Editor, onSplitWithEn?: () => void): boolean {
  const { state, view } = editor;
  const { $from } = state.selection;
  const topIndex = $from.index(0);
  const topNode = state.doc.child(topIndex);
  const pairType = state.schema.nodes.bilingualPair;
  const zhType = state.schema.nodes.zhParagraph;
  const enType = state.schema.nodes.enParagraph;
  if (!pairType || !zhType || !enType) return false;

  const blockStart = $from.depth >= 1 ? $from.before(1) : 0;
  const blockEnd = blockStart + topNode.nodeSize;

  // 若光标位于 zhParagraph 内部，按光标切分中文内容并新建一段 bilingualPair（方便先拆段再细选转图）
  if (topNode.type.name === "bilingualPair" && $from.depth >= 2 && $from.node(2).type.name === "zhParagraph") {
    const zhNode = $from.node(2);
    const zhStart = $from.start(2);
    const zhOffset = $from.pos - zhStart;
    const beforeFrag = zhNode.content.cut(0, zhOffset);
    const afterFrag = zhNode.content.cut(zhOffset);
    const enNode = topNode.childCount > 1 ? topNode.child(1) : enType.create();
    const hadEn = enNode.textContent.trim().length > 0;

    const firstPair = pairType.create(
      { ...topNode.attrs, userEdited: true },
      [zhType.create(null, beforeFrag), enNode],
    );
    const secondPair = pairType.create(
      { pairId: genId("p"), tag: topNode.attrs.tag || "p", enReady: false, userEdited: true, proseNote: null },
      [zhType.create(null, afterFrag), enType.create()],
    );

    const tr = state.tr.replaceWith(blockStart, blockEnd, [firstPair, secondPair]);
    tr.setMeta("allowHiddenEnMutation", true);
    if (hadEn) tr.setMeta("splitWithEnNotice", true);
    // 光标落到新段的 zhParagraph 起点
    const newCursorPos = blockStart + firstPair.nodeSize + 2;
    const Resolved = state.selection.constructor as unknown as { near: (pos: unknown) => typeof state.selection };
    tr.setSelection(Resolved.near(tr.doc.resolve(Math.min(newCursorPos, tr.doc.content.size))));
    view.dispatch(tr.scrollIntoView());
    if (hadEn) onSplitWithEn?.();
    return true;
  }

  // 其他位置（如 enParagraph / 标题 / 卡片后）：在当前顶层块之后插入新的空白 bilingualPair
  const newPair = pairType.create(
    { pairId: genId("p"), tag: "p", enReady: false, userEdited: true, proseNote: null },
    [zhType.create(), enType.create()],
  );
  const tr = state.tr.insert(blockEnd, newPair);
  tr.setMeta("allowHiddenEnMutation", true);
  const newCursorPos = blockEnd + 2;
  const Resolved = state.selection.constructor as unknown as { near: (pos: unknown) => typeof state.selection };
  tr.setSelection(Resolved.near(tr.doc.resolve(Math.min(newCursorPos, tr.doc.content.size))));
  view.dispatch(tr.scrollIntoView());
  return true;
}

/** 明确整对删除当前聚焦的双语段落或章节标题（支持主 History 一键撤销，避免跨隐藏段误删）。 */
export function deleteCurrentBilingualBlock(editor: Editor): { deleted: boolean; hadEn: boolean; label: string } {
  const { state, view } = editor;
  if (state.doc.childCount <= 1) {
    return { deleted: false, hadEn: false, label: "" };
  }
  const { $from } = state.selection;
  if ($from.depth < 1) return { deleted: false, hadEn: false, label: "" };
  const topIndex = $from.index(0);
  const topNode = state.doc.child(topIndex);
  if (topNode.type.name !== "bilingualPair" && topNode.type.name !== "bilingualHeading") {
    return { deleted: false, hadEn: false, label: "" };
  }
  const hadEn = topNode.childCount >= 2 && topNode.child(1).textContent.trim().length > 0;
  const blockStart = $from.before(1);
  const blockEnd = blockStart + topNode.nodeSize;
  const tr = closeHistory(state.tr).delete(blockStart, blockEnd).setMeta("allowHiddenEnMutation", true);
  const targetPos = Math.min(Math.max(1, blockStart), tr.doc.content.size);
  const Resolved = state.selection.constructor as unknown as { near: (pos: unknown) => typeof state.selection };
  tr.setSelection(Resolved.near(tr.doc.resolve(targetPos)));
  view.dispatch(tr.scrollIntoView());
  return {
    deleted: true,
    hadEn,
    label: topNode.type.name === "bilingualHeading" ? "章节标题" : "双语段落",
  };
}

/** 关闭当前主编辑器撤销分组，使跨段或跨语言编辑在 Ctrl/Cmd+Z 时按独立分组回退。 */
export function closeMainHistoryGroup(editor: Editor | null | undefined): void {
  if (!editor || editor.isDestroyed) return;
  const tr = closeHistory(editor.state.tr).setMeta("addToHistory", false);
  editor.view.dispatch(tr);
}

/** 在当前块后插入一个新的双语章节小标题（H2）。 */
export function insertBilingualHeadingAfter(editor: Editor): boolean {
  const { state, view } = editor;
  const { $from } = state.selection;
  const topIndex = $from.index(0);
  const topNode = state.doc.child(topIndex);
  const headType = state.schema.nodes.bilingualHeading;
  const zhH = state.schema.nodes.zhHeading;
  const enH = state.schema.nodes.enHeading;
  if (!headType || !zhH || !enH) return false;

  const blockStart = $from.depth >= 1 ? $from.before(1) : 0;
  const blockEnd = blockStart + topNode.nodeSize;
  const newHeading = headType.create(
    { id: genId("h"), level: 2, enReady: false, userEdited: true },
    [zhH.create(null, state.schema.text("新章节标题")), enH.create()],
  );
  const tr = state.tr.insert(blockEnd, newHeading);
  tr.setMeta("allowHiddenEnMutation", true);
  const Resolved = state.selection.constructor as unknown as { near: (pos: unknown) => typeof state.selection };
  tr.setSelection(Resolved.near(tr.doc.resolve(Math.min(blockEnd + 2, tr.doc.content.size))));
  view.dispatch(tr.scrollIntoView());
  return true;
}

export const ZhParagraph = Node.create({
  name: "zhParagraph",
  content: "inline*",
  defining: true,
  parseHTML: () => [{ tag: "div.tt-zh-paragraph" }],
  renderHTML: ({ HTMLAttributes }) => ["div", mergeAttributes(HTMLAttributes, { class: "tt-zh-paragraph" }), 0],
  addKeyboardShortcuts() {
    return {
      Enter: () => splitOrInsertBilingualPair(this.editor),
    };
  },
});

export const EnParagraph = Node.create({
  name: "enParagraph",
  content: "inline*",
  defining: true,
  parseHTML: () => [{ tag: "div.tt-en-paragraph" }],
  renderHTML: ({ HTMLAttributes }) => ["div", mergeAttributes(HTMLAttributes, { class: "tt-en-paragraph" }), 0],
  addKeyboardShortcuts() {
    return {
      Enter: () => splitOrInsertBilingualPair(this.editor),
    };
  },
});

export const BilingualPair = Node.create({
  name: "bilingualPair",
  group: "block",
  content: "zhParagraph enParagraph",
  defining: true,
  addAttributes() {
    return {
      pairId: { default: () => `p_${Math.random().toString(36).slice(2, 10)}` },
      originPairId: { default: null },
      tag: { default: "p" },
      enReady: { default: false },
      userEdited: { default: false },
      proseNote: { default: null },
    };
  },
  parseHTML: () => [{ tag: "div.tt-bilingual-pair" }],
  renderHTML: ({ node, HTMLAttributes }) => [
    "div",
    mergeAttributes(HTMLAttributes, {
      class: "tt-bilingual-pair",
      "data-pair-id": node.attrs.pairId,
      "data-tag": node.attrs.tag || "p",
      "data-en-ready": node.attrs.enReady ? "true" : "false",
    }),
    0,
  ],
});

export const ProtectedCodeBlock = Node.create({
  name: "protectedCodeBlock",
  group: "block",
  content: "text*",
  marks: "",
  code: true,
  defining: true,
  addAttributes() {
    return {
      id: { default: () => `code_${Math.random().toString(36).slice(2, 10)}` },
      language: { default: "" },
    };
  },
  parseHTML: () => [{ tag: "pre.tt-code-block", preserveWhitespace: "full" }],
  renderHTML: ({ node, HTMLAttributes }) => [
    "pre",
    mergeAttributes(HTMLAttributes, {
      class: "tt-code-block",
      "data-lang": (node.attrs.language || "CODE").toUpperCase(),
    }),
    ["code", 0],
  ],
});

export const ProtectedTable = Node.create({
  name: "protectedTable",
  group: "block",
  atom: true,
  selectable: true,
  addAttributes() {
    return {
      id: { default: () => `tbl_${Math.random().toString(36).slice(2, 10)}` },
      headers: { default: [] },
      alignments: { default: [] },
      rows: { default: [] },
      headersEn: { default: null },
      rowsEn: { default: null },
      enSourceHash: { default: null },
      enNeedsReview: { default: false },
    };
  },
  parseHTML: () => [{ tag: "div[data-protected-table]" }],
  renderHTML: ({ HTMLAttributes }) => ["div", mergeAttributes(HTMLAttributes, { "data-protected-table": "1" })],
  addNodeView: () => VueNodeViewRenderer(ProtectedTableNodeView),
});

export const OriginalImage = Node.create({
  name: "originalImage",
  group: "block",
  atom: true,
  selectable: true,
  addAttributes() {
    return {
      id: { default: () => `img_${Math.random().toString(36).slice(2, 10)}` },
      src: { default: "" },
      alt: { default: "" },
      captionZh: { default: "" },
      captionEn: { default: "" },
      assetId: { default: null },
      missing: { default: true },
      enPolicy: { default: "pending" },
      enAssetId: { default: null },
      enSteps: { default: "" },
      sourceLanguage: { default: "unknown" },
      sourceAssetId: { default: null },
      sourceSha256: { default: "" },
    };
  },
  parseHTML: () => [{ tag: "div[data-original-image]" }],
  renderHTML: ({ HTMLAttributes }) => ["div", mergeAttributes(HTMLAttributes, { "data-original-image": "1" })],
  addNodeView: () => VueNodeViewRenderer(OriginalImageNodeView),
});

export const FigureGroupSlot = Node.create({
  name: "figureGroupSlot",
  group: "block",
  atom: true,
  selectable: true,
  addAttributes() {
    return {
      id: { default: "" },
      groupId: { default: "" },
    };
  },
  parseHTML: () => [{ tag: "div[data-figure-group-slot]" }],
  renderHTML: ({ HTMLAttributes }) => ["div", mergeAttributes(HTMLAttributes, { "data-figure-group-slot": "1" })],
  addNodeView: () => VueNodeViewRenderer(FigureGroupNodeView),
});

export type EditorViewMode = "zh" | "bilingual";

export interface BilingualViewPluginState {
  mode: EditorViewMode;
  splitForceHideEn: boolean;
  expandedPairIds: Set<string>;
  isTranslating: boolean;
}

export interface BilingualViewExtensionOptions {
  initialMode?: EditorViewMode;
  initialSplitForceHideEn?: boolean;
  isRemoteSync?: () => boolean;
  onTogglePairEn?: (pairId: string) => void;
  onJumpToEnBlock?: (blockId: string, blockType: "bilingualPair" | "bilingualHeading") => void;
  onGuardBlocked?: (message: string) => void;
  onSplitWithEn?: () => void;
}

export const bilingualViewPluginKey = new PluginKey<BilingualViewPluginState>("bilingualView");

function hasVisibleProseNoteAlert(attrs: Record<string, unknown>): boolean {
  const note = attrs.proseNote as Record<string, unknown> | null | undefined;
  if (!note || note.dismissed) return false;
  return note.level === "error" || Boolean(note.suggestedEn);
}

/** 判断某顶层双语块（bilingualPair / bilingualHeading）的英文子节点当前是否处于隐藏态。 */
export function isEnChildHidden(pluginState: BilingualViewPluginState, blockNode: PMNode): boolean {
  // 分区稿（zh_then_en）上半区强制隐藏段内英文，覆盖翻译中、展开与文风告警例外
  if (pluginState.splitForceHideEn) {
    return blockNode.type.name === "bilingualPair" || blockNode.type.name === "bilingualHeading";
  }
  if (pluginState.mode === "bilingual") return false;
  if (blockNode.type.name === "bilingualHeading") {
    if (pluginState.isTranslating && !blockNode.attrs.enReady) return false;
    return true;
  }
  if (blockNode.type.name === "bilingualPair") {
    const pairId = String(blockNode.attrs.pairId || "");
    if (pairId && pluginState.expandedPairIds.has(pairId)) return false;
    if (pluginState.isTranslating && !blockNode.attrs.enReady) return false;
    if (hasVisibleProseNoteAlert(blockNode.attrs as Record<string, unknown>)) return false;
    return true;
  }
  return false;
}

function isHiddenEnGuardActive(pluginState: BilingualViewPluginState | undefined): boolean {
  return Boolean(pluginState && (pluginState.splitForceHideEn || pluginState.mode === "zh"));
}

interface HiddenEnRange {
  blockIndex: number;
  blockStart: number;
  blockEnd: number;
  zhStart: number;
  zhEnd: number;
  enStart: number;
  enEnd: number;
  enTextLen: number;
  pairId: string;
}

function collectHiddenEnRanges(doc: PMNode, pluginState: BilingualViewPluginState): HiddenEnRange[] {
  const ranges: HiddenEnRange[] = [];
  if (!isHiddenEnGuardActive(pluginState)) return ranges;
  let offset = 0;
  for (let i = 0; i < doc.childCount; i++) {
    const node = doc.child(i);
    if (
      (node.type.name === "bilingualPair" || node.type.name === "bilingualHeading") &&
      node.childCount >= 2 &&
      isEnChildHidden(pluginState, node)
    ) {
      const zhNode = node.child(0);
      const enNode = node.child(1);
      const zhStart = offset + 1;
      const zhEnd = zhStart + zhNode.nodeSize;
      const enStart = zhEnd;
      const enEnd = enStart + enNode.nodeSize;
      ranges.push({
        blockIndex: i,
        blockStart: offset,
        blockEnd: offset + node.nodeSize,
        zhStart,
        zhEnd,
        enStart,
        enEnd,
        enTextLen: enNode.textContent.trim().length,
        pairId: String(node.attrs.pairId || node.attrs.id || ""),
      });
    }
    offset += node.nodeSize;
  }
  return ranges;
}

interface VisibleTextblock {
  pos: number;
  start: number;
  end: number;
  node: PMNode;
}

function collectVisibleTextblocks(doc: PMNode, pluginState: BilingualViewPluginState): VisibleTextblock[] {
  const blocks: VisibleTextblock[] = [];
  doc.descendants((node, pos, parent) => {
    if (
      (node.type.name === "enParagraph" || node.type.name === "enHeading") &&
      parent &&
      isEnChildHidden(pluginState, parent)
    ) {
      return false;
    }
    if (node.isTextblock) {
      blocks.push({
        pos,
        start: pos + 1,
        end: pos + node.nodeSize - 1,
        node,
      });
      return false;
    }
    return true;
  });
  return blocks;
}

function rangeTouchesHiddenEn(from: number, to: number, ranges: HiddenEnRange[]): boolean {
  for (const r of ranges) {
    if (from === to) {
      if (from >= r.enStart && from <= r.enEnd) return true;
    } else {
      if (from < r.enEnd && to > r.enStart) return true;
    }
  }
  return false;
}

function stripHiddenEnFromFragment(fragment: Fragment, pluginState: BilingualViewPluginState): Fragment {
  const nextChildren: PMNode[] = [];
  let changed = false;
  fragment.forEach((node) => {
    if (
      (node.type.name === "bilingualPair" || node.type.name === "bilingualHeading") &&
      isEnChildHidden(pluginState, node)
    ) {
      const pairChildren: PMNode[] = [];
      let pairChanged = false;
      node.forEach((child) => {
        if (child.type.name === "enParagraph" || child.type.name === "enHeading") {
          if (child.content.size > 0) {
            pairChildren.push(child.type.create(child.attrs));
            pairChanged = true;
          } else {
            pairChildren.push(child);
          }
        } else {
          pairChildren.push(child);
        }
      });
      if (pairChanged) {
        nextChildren.push(node.copy(Fragment.from(pairChildren)));
        changed = true;
      } else {
        nextChildren.push(node);
      }
      return;
    }
    if (node.content.size > 0) {
      const inner = stripHiddenEnFromFragment(node.content, pluginState);
      if (inner !== node.content) {
        nextChildren.push(node.copy(inner));
        changed = true;
        return;
      }
    }
    nextChildren.push(node);
  });
  return changed ? Fragment.from(nextChildren) : fragment;
}

function serializeVisibleSliceToText(slice: Slice, pluginState: BilingualViewPluginState): string {
  const parts: string[] = [];
  const walk = (frag: Fragment, parent: PMNode | null) => {
    frag.forEach((node) => {
      if (
        (node.type.name === "enParagraph" || node.type.name === "enHeading") &&
        ((parent && isEnChildHidden(pluginState, parent)) || node.textContent.length === 0)
      ) {
        return;
      }
      if (node.isTextblock) {
        parts.push(node.textContent);
        return;
      }
      if (node.isText) {
        parts.push(node.text || "");
        return;
      }
      if (node.content.size > 0) {
        walk(node.content, node);
      }
    });
  };
  walk(slice.content, null);
  return parts.join("\n\n");
}

function buildViewDecorations(
  state: EditorState,
  pluginState: BilingualViewPluginState,
  options: BilingualViewExtensionOptions,
): DecorationSet {
  const decos: Decoration[] = [];
  const { doc, selection } = state;
  const $from = selection.$from;
  const focusedBlockIndex = $from.depth >= 1 ? $from.index(0) : -1;
  const focusedChildName = $from.depth >= 2 ? $from.node(2).type.name : "";

  let offset = 0;
  for (let i = 0; i < doc.childCount; i++) {
    const node = doc.child(i);
    const nodeEnd = offset + node.nodeSize;
    const isFocusedBlock = i === focusedBlockIndex;

    if (node.type.name === "bilingualPair") {
      const pairId = String(node.attrs.pairId || "");
      const enHidden = isEnChildHidden(pluginState, node);
      const isExpandedInZh = pluginState.mode === "zh" && !enHidden;
      const isForcedStatus =
        pluginState.mode === "zh" &&
        !pluginState.expandedPairIds.has(pairId) &&
        ((pluginState.isTranslating && !node.attrs.enReady) ||
          hasVisibleProseNoteAlert(node.attrs as Record<string, unknown>));

      const classes: string[] = [];
      if (isFocusedBlock) classes.push("is-pair-focused");
      if (isFocusedBlock && focusedChildName === "zhParagraph") classes.push("is-zh-focused");
      if (pluginState.splitForceHideEn) {
        classes.push("is-en-collapsed");
      } else if (pluginState.mode === "zh") {
        classes.push(enHidden ? "is-en-collapsed" : "is-en-expanded");
        if (isForcedStatus) classes.push("is-en-forced");
      }
      if (classes.length) {
        decos.push(Decoration.node(offset, nodeEnd, { class: classes.join(" ") }));
      }

      if (enHidden && node.childCount >= 2) {
        const zhNode = node.child(0);
        const enNode = node.child(1);
        const enStart = offset + 1 + zhNode.nodeSize;
        decos.push(
          Decoration.node(enStart, enStart + enNode.nodeSize, {
            class: "is-hidden-en",
            contenteditable: "false",
            "aria-hidden": "true",
          }),
        );
      }

      if (pluginState.splitForceHideEn && pairId) {
        const hasEn = node.childCount >= 2 && node.child(1).textContent.trim().length > 0;
        const label = hasEn ? "跳到下方英文版对应段落" : "跳到下方英文版补写本段译文";
        const widgetKey = `en-jump:pair:${pairId}:${hasEn ? "1" : "0"}`;
        decos.push(
          Decoration.widget(
            offset + 1,
            () => {
              const btn = document.createElement("button");
              btn.type = "button";
              btn.className = "tt-en-toggle tt-en-jump" + (hasEn ? "" : " is-empty");
              btn.setAttribute("contenteditable", "false");
              btn.setAttribute("aria-label", label);
              btn.setAttribute("title", label);
              btn.dataset.enJumpPair = pairId;
              btn.textContent = hasEn ? "EN↓" : "待译↓";
              btn.addEventListener("mousedown", (e) => {
                e.preventDefault();
                e.stopPropagation();
              });
              btn.addEventListener("click", (e) => {
                e.preventDefault();
                e.stopPropagation();
                options.onJumpToEnBlock?.(pairId, "bilingualPair");
              });
              return btn;
            },
            {
              side: -1,
              key: widgetKey,
              ignoreSelection: true,
              stopEvent: (e) =>
                e.type === "mousedown" ||
                e.type === "mouseup" ||
                e.type === "click" ||
                e.type === "keydown" ||
                e.type === "keyup",
            },
          ),
        );
      } else if (pluginState.mode === "zh" && pairId) {
        const hasEn = node.childCount >= 2 && node.child(1).textContent.trim().length > 0;
        const expanded = !enHidden;
        const label = expanded ? "收起本段译文" : hasEn ? "展开本段译文" : "展开本段译文（待补写）";
        const widgetKey = `en-toggle:${pairId}:${expanded ? "1" : "0"}:${hasEn ? "1" : "0"}`;
        decos.push(
          Decoration.widget(
            offset + 1,
            () => {
              const btn = document.createElement("button");
              btn.type = "button";
              btn.className = "tt-en-toggle" + (expanded ? " is-active" : "") + (hasEn ? "" : " is-empty");
              btn.setAttribute("contenteditable", "false");
              btn.setAttribute("aria-label", label);
              btn.setAttribute("title", label);
              btn.setAttribute("aria-expanded", expanded ? "true" : "false");
              btn.dataset.enToggle = pairId;
              btn.textContent = "EN";
              btn.addEventListener("mousedown", (e) => {
                // 点击展开/收起时不抢走中文段落的输入焦点
                e.preventDefault();
                e.stopPropagation();
              });
              btn.addEventListener("click", (e) => {
                e.preventDefault();
                e.stopPropagation();
                options.onTogglePairEn?.(pairId);
              });
              return btn;
            },
            {
              side: -1,
              key: widgetKey,
              ignoreSelection: true,
              stopEvent: (e) =>
                e.type === "mousedown" ||
                e.type === "mouseup" ||
                e.type === "click" ||
                e.type === "keydown" ||
                e.type === "keyup",
            },
          ),
        );
      }
    } else if (node.type.name === "bilingualHeading") {
      const headingId = String(node.attrs.id || "");
      const enHidden = isEnChildHidden(pluginState, node);
      const classes: string[] = [];
      if (isFocusedBlock) classes.push("is-pair-focused");
      if (pluginState.splitForceHideEn) {
        classes.push("is-en-collapsed");
      } else if (pluginState.mode === "zh") {
        classes.push(enHidden ? "is-en-collapsed" : "is-en-expanded");
      }
      if (classes.length) {
        decos.push(Decoration.node(offset, nodeEnd, { class: classes.join(" ") }));
      }
      if (enHidden && node.childCount >= 2) {
        const zhNode = node.child(0);
        const enNode = node.child(1);
        const enStart = offset + 1 + zhNode.nodeSize;
        decos.push(
          Decoration.node(enStart, enStart + enNode.nodeSize, {
            class: "is-hidden-en",
            contenteditable: "false",
            "aria-hidden": "true",
          }),
        );
      }
      if (pluginState.splitForceHideEn && headingId) {
        const hasEn = node.childCount >= 2 && node.child(1).textContent.trim().length > 0;
        const label = hasEn ? "跳到下方英文版对应章节标题" : "跳到下方英文版补写章节标题";
        const widgetKey = `en-jump:heading:${headingId}:${hasEn ? "1" : "0"}`;
        decos.push(
          Decoration.widget(
            offset + 1,
            () => {
              const btn = document.createElement("button");
              btn.type = "button";
              btn.className = "tt-en-toggle tt-en-jump" + (hasEn ? "" : " is-empty");
              btn.setAttribute("contenteditable", "false");
              btn.setAttribute("aria-label", label);
              btn.setAttribute("title", label);
              btn.dataset.enJumpHeading = headingId;
              btn.textContent = hasEn ? "EN↓" : "待译↓";
              btn.addEventListener("mousedown", (e) => {
                e.preventDefault();
                e.stopPropagation();
              });
              btn.addEventListener("click", (e) => {
                e.preventDefault();
                e.stopPropagation();
                options.onJumpToEnBlock?.(headingId, "bilingualHeading");
              });
              return btn;
            },
            {
              side: -1,
              key: widgetKey,
              ignoreSelection: true,
              stopEvent: (e) =>
                e.type === "mousedown" ||
                e.type === "mouseup" ||
                e.type === "click" ||
                e.type === "keydown" ||
                e.type === "keyup",
            },
          ),
        );
      }
    }

    offset = nodeEnd;
  }

  return DecorationSet.create(doc, decos);
}

/** 更新编辑器视图状态（不改动文档 JSON、不触发保存、不写入撤销栈）。 */
export function updateBilingualViewState(
  editor: Editor,
  patch: Partial<BilingualViewPluginState>,
  options?: { moveSelectionToPairZh?: string; ensureVisibleSelection?: boolean },
): void {
  const { state, view } = editor;
  const prev = bilingualViewPluginKey.getState(state);
  if (!prev) return;
  const next: BilingualViewPluginState = {
    mode: patch.mode ?? prev.mode,
    splitForceHideEn: patch.splitForceHideEn ?? prev.splitForceHideEn,
    expandedPairIds: patch.expandedPairIds ?? prev.expandedPairIds,
    isTranslating: patch.isTranslating ?? prev.isTranslating,
  };
  const tr = state.tr.setMeta(bilingualViewPluginKey, next).setMeta("addToHistory", false);

  if (!view.composing) {
    if (options?.moveSelectionToPairZh) {
      let offset = 0;
      for (let i = 0; i < state.doc.childCount; i++) {
        const node = state.doc.child(i);
        if (
          node.type.name === "bilingualPair" &&
          String(node.attrs.pairId || "") === options.moveSelectionToPairZh &&
          node.childCount >= 2
        ) {
          const zhNode = node.child(0);
          const enStart = offset + 1 + zhNode.nodeSize;
          const enEnd = enStart + node.child(1).nodeSize;
          if (state.selection.from >= enStart && state.selection.from <= enEnd) {
            const targetPos = offset + 1 + zhNode.nodeSize - 1;
            tr.setSelection(TextSelection.create(state.doc, targetPos));
          }
          break;
        }
        offset += node.nodeSize;
      }
    } else if (options?.ensureVisibleSelection && isHiddenEnGuardActive(next)) {
      const ranges = collectHiddenEnRanges(state.doc, next);
      const hit = ranges.find((r) => state.selection.from >= r.enStart && state.selection.from <= r.enEnd);
      if (hit) {
        tr.setSelection(TextSelection.create(state.doc, Math.max(hit.zhStart + 1, hit.zhEnd - 1)));
      }
    }
  }

  view.dispatch(tr);
}

export function createBilingualViewExtension(options: BilingualViewExtensionOptions = {}) {
  let lastGuardToastAt = 0;
  const notifyBlocked = (msg: string) => {
    const now = Date.now();
    if (now - lastGuardToastAt < 900) return;
    lastGuardToastAt = now;
    options.onGuardBlocked?.(msg);
  };

  return Extension.create({
    name: "bilingualView",
    addProseMirrorPlugins() {
      return [
        new Plugin<BilingualViewPluginState>({
          key: bilingualViewPluginKey,
          state: {
            init: () => ({
              mode: options.initialMode ?? "zh",
              splitForceHideEn: Boolean(options.initialSplitForceHideEn),
              expandedPairIds: new Set<string>(),
              isTranslating: false,
            }),
            apply(tr, prev) {
              const nextMeta = tr.getMeta(bilingualViewPluginKey) as BilingualViewPluginState | undefined;
              if (nextMeta) {
                return {
                  mode: nextMeta.mode,
                  splitForceHideEn: nextMeta.splitForceHideEn,
                  expandedPairIds: new Set(nextMeta.expandedPairIds),
                  isTranslating: nextMeta.isTranslating,
                };
              }
              return prev;
            },
          },
          filterTransaction(tr: Transaction, state: EditorState) {
            if (!tr.docChanged) return true;
            if (options.isRemoteSync?.()) return true;
            if (tr.getMeta("allowHiddenEnMutation")) return true;
            if (tr.getMeta("history$") != null) return true;

            const pluginState = bilingualViewPluginKey.getState(state);
            if (!pluginState || !isHiddenEnGuardActive(pluginState)) return true;

            for (let i = 0; i < tr.steps.length; i++) {
              const step = tr.steps[i];
              if (step instanceof ReplaceStep || step instanceof ReplaceAroundStep) {
                const docBeforeStep = tr.docs[i] || state.doc;
                const hiddenRanges = collectHiddenEnRanges(docBeforeStep, pluginState);
                if (hiddenRanges.length && rangeTouchesHiddenEn(step.from, step.to, hiddenRanges)) {
                  notifyBlocked(
                    pluginState.splitForceHideEn
                      ? "已拦截跨隐藏英文段的误改；请逐段编辑，或使用工具栏「删整对」删除含译文段落。"
                      : "中文模式下已拦截跨隐藏译文的修改，请先切换到「双语」模式核对后再改。",
                  );
                  return false;
                }
              }
            }
            return true;
          },
          appendTransaction(transactions, oldState, newState) {
            const pluginState = bilingualViewPluginKey.getState(newState);
            if (!pluginState || !isHiddenEnGuardActive(pluginState)) return null;
            if (!newState.selection.empty) return null;
            const selChanged = transactions.some((t) => t.selectionSet || t.docChanged || Boolean(t.getMeta(bilingualViewPluginKey)));
            if (!selChanged) return null;

            const hiddenRanges = collectHiddenEnRanges(newState.doc, pluginState);
            const curPos = newState.selection.from;
            const hit = hiddenRanges.find((r) => curPos >= r.enStart && curPos <= r.enEnd);
            if (!hit) return null;

            const movingForward = curPos > oldState.selection.from;
            const visibleBlocks = collectVisibleTextblocks(newState.doc, pluginState);
            if (!visibleBlocks.length) return null;

            if (movingForward) {
              const nextBlock = visibleBlocks.find((b) => b.start > hit.enEnd);
              if (nextBlock) {
                return newState.tr
                  .setSelection(TextSelection.create(newState.doc, nextBlock.start))
                  .setMeta("addToHistory", false);
              }
            }
            const fallbackPos = Math.max(hit.zhStart + 1, hit.zhEnd - 1);
            return newState.tr
              .setSelection(TextSelection.create(newState.doc, fallbackPos))
              .setMeta("addToHistory", false);
          },
          props: {
            decorations(state) {
              const pluginState = bilingualViewPluginKey.getState(state);
              if (!pluginState) return DecorationSet.empty;
              return buildViewDecorations(state, pluginState, options);
            },
            transformCopied(slice, view) {
              const pluginState = bilingualViewPluginKey.getState(view.state);
              if (!pluginState || !isHiddenEnGuardActive(pluginState)) return slice;
              const cleaned = stripHiddenEnFromFragment(slice.content, pluginState);
              return cleaned === slice.content ? slice : new Slice(cleaned, slice.openStart, slice.openEnd);
            },
            clipboardTextSerializer(slice, view) {
              const pluginState = bilingualViewPluginKey.getState(view.state);
              if (!pluginState || !isHiddenEnGuardActive(pluginState)) {
                return slice.content.textBetween(0, slice.content.size, "\n\n");
              }
              return serializeVisibleSliceToText(slice, pluginState);
            },
            handleKeyDown(view: EditorView, event: KeyboardEvent) {
              if (view.composing) return false;
              const { state } = view;
              const pluginState = bilingualViewPluginKey.getState(state);
              if (!pluginState || !isHiddenEnGuardActive(pluginState)) return false;

              const { selection, doc } = state;
              const hiddenRanges = collectHiddenEnRanges(doc, pluginState);

              // 1. 跨隐藏译文选区时的删除/剪切按键拦截
              if (!selection.empty && (event.key === "Backspace" || event.key === "Delete")) {
                if (rangeTouchesHiddenEn(selection.from, selection.to, hiddenRanges)) {
                  event.preventDefault();
                  notifyBlocked(
                    pluginState.splitForceHideEn
                      ? "当前选区跨越了下方英文译文，已拦截误删；如需删除请点击「删整对」。"
                      : "当前选区跨越了隐藏译文，已拦截删除；请切换到「双语」模式核对。",
                  );
                  return true;
                }
              }

              // 2. 段首 Backspace：若本段中英均为空则安全移除该空段；否则拦截防误入/误合并隐藏译文
              if (event.key === "Backspace" && selection.empty && !event.altKey && !event.ctrlKey && !event.metaKey) {
                const { $from } = selection;
                if (
                  $from.depth >= 2 &&
                  ($from.node(2).type.name === "zhParagraph" || $from.node(2).type.name === "zhHeading") &&
                  $from.parentOffset === 0
                ) {
                  const topIndex = $from.index(0);
                  if (topIndex === 0) return false;
                  const curBlock = doc.child(topIndex);
                  const prevBlock = doc.child(topIndex - 1);
                  const prevHasHiddenEn =
                    (prevBlock.type.name === "bilingualPair" || prevBlock.type.name === "bilingualHeading") &&
                    isEnChildHidden(pluginState, prevBlock);

                  if (
                    curBlock.type.name === "bilingualPair" &&
                    curBlock.childCount >= 2 &&
                    curBlock.child(0).textContent.length === 0 &&
                    curBlock.child(1).textContent.length === 0
                  ) {
                    const blockStart = $from.before(1);
                    const blockEnd = blockStart + curBlock.nodeSize;
                    const tr = state.tr.delete(blockStart, blockEnd).setMeta("allowHiddenEnMutation", true);
                    const visibleBefore = collectVisibleTextblocks(tr.doc, pluginState).filter(
                      (b) => b.end < blockStart,
                    );
                    if (visibleBefore.length) {
                      const target = visibleBefore[visibleBefore.length - 1];
                      tr.setSelection(TextSelection.create(tr.doc, target.end));
                    }
                    view.dispatch(tr.scrollIntoView());
                    event.preventDefault();
                    return true;
                  }

                  if (prevHasHiddenEn || isEnChildHidden(pluginState, curBlock)) {
                    event.preventDefault();
                    notifyBlocked(
                      pluginState.splitForceHideEn
                        ? "为保护下方英文译文已拦截段首合并；删除含译文段落请点击「删整对」。"
                        : "中文模式下为保护隐藏译文已拦截段首合并；如需合并段落请切换到「双语」模式。",
                    );
                    return true;
                  }
                }
              }

              // 3. 段尾 Delete：防止将隐藏译文或下一段内容误拉入中文段
              if (event.key === "Delete" && selection.empty && !event.altKey && !event.ctrlKey && !event.metaKey) {
                const { $from } = selection;
                if (
                  $from.depth >= 2 &&
                  ($from.node(2).type.name === "zhParagraph" || $from.node(2).type.name === "zhHeading") &&
                  $from.parentOffset === $from.parent.content.size
                ) {
                  const topIndex = $from.index(0);
                  const curBlock = doc.child(topIndex);
                  if (isEnChildHidden(pluginState, curBlock)) {
                    event.preventDefault();
                    notifyBlocked(
                      pluginState.splitForceHideEn
                        ? "为保护下方英文译文已拦截段尾跨段删除；删除含译文段落请点击「删整对」。"
                        : "中文模式下为保护隐藏译文已拦截段尾跨段删除；请切换到「双语」模式操作。",
                    );
                    return true;
                  }
                }
              }

              // 4. 方向键上下左右移动：平滑跳过所有隐藏译文节点
              if (
                selection.empty &&
                !event.shiftKey &&
                !event.altKey &&
                !event.ctrlKey &&
                !event.metaKey &&
                (event.key === "ArrowDown" ||
                  event.key === "ArrowUp" ||
                  event.key === "ArrowRight" ||
                  event.key === "ArrowLeft")
              ) {
                const visibleBlocks = collectVisibleTextblocks(doc, pluginState);
                const curIdx = visibleBlocks.findIndex(
                  (b) => selection.from >= b.start && selection.from <= b.end,
                );
                if (curIdx === -1) return false;
                const curBlock = visibleBlocks[curIdx];

                if (event.key === "ArrowRight" && selection.from === curBlock.end) {
                  const next = visibleBlocks[curIdx + 1];
                  if (next) {
                    view.dispatch(
                      state.tr
                        .setSelection(TextSelection.create(doc, next.start))
                        .setMeta("addToHistory", false)
                        .scrollIntoView(),
                    );
                    event.preventDefault();
                    return true;
                  }
                }
                if (event.key === "ArrowLeft" && selection.from === curBlock.start) {
                  const prev = visibleBlocks[curIdx - 1];
                  if (prev) {
                    view.dispatch(
                      state.tr
                        .setSelection(TextSelection.create(doc, prev.end))
                        .setMeta("addToHistory", false)
                        .scrollIntoView(),
                    );
                    event.preventDefault();
                    return true;
                  }
                }
                if (event.key === "ArrowDown" && view.endOfTextblock("down")) {
                  const next = visibleBlocks[curIdx + 1];
                  if (next) {
                    view.dispatch(
                      state.tr
                        .setSelection(TextSelection.create(doc, next.start))
                        .setMeta("addToHistory", false)
                        .scrollIntoView(),
                    );
                    event.preventDefault();
                    return true;
                  }
                }
                if (event.key === "ArrowUp" && view.endOfTextblock("up")) {
                  const prev = visibleBlocks[curIdx - 1];
                  if (prev) {
                    view.dispatch(
                      state.tr
                        .setSelection(TextSelection.create(doc, prev.end))
                        .setMeta("addToHistory", false)
                        .scrollIntoView(),
                    );
                    event.preventDefault();
                    return true;
                  }
                }
              }

              return false;
            },
            handleDOMEvents: {
              cut(view, event) {
                const pluginState = bilingualViewPluginKey.getState(view.state);
                if (!pluginState || !isHiddenEnGuardActive(pluginState)) return false;
                const { selection, doc } = view.state;
                if (selection.empty) return false;
                const hiddenRanges = collectHiddenEnRanges(doc, pluginState);
                if (rangeTouchesHiddenEn(selection.from, selection.to, hiddenRanges)) {
                  event.preventDefault();
                  notifyBlocked(
                    pluginState.splitForceHideEn
                      ? "当前选区跨越了下方英文译文，已拦截剪切以防丢失译文。"
                      : "当前选区跨越了隐藏译文，已拦截剪切以防丢失译文；请切换到「双语」模式操作。",
                  );
                  return true;
                }
                return false;
              },
            },
            handlePaste(view, event) {
              const pluginState = bilingualViewPluginKey.getState(view.state);
              if (!pluginState || !isHiddenEnGuardActive(pluginState)) return false;
              const { selection, doc } = view.state;
              if (selection.empty) return false;
              const hiddenRanges = collectHiddenEnRanges(doc, pluginState);
              if (rangeTouchesHiddenEn(selection.from, selection.to, hiddenRanges)) {
                event.preventDefault();
                notifyBlocked(
                  pluginState.splitForceHideEn
                    ? "当前选区跨越了下方英文译文，已拦截粘贴替换。"
                    : "当前选区跨越了隐藏译文，已拦截粘贴替换；请切换到「双语」模式核对。",
                );
                return true;
              }
              return false;
            },
          },
        }),
      ];
    },
  });
}

export function buildWorkbenchExtensions(viewOptions?: BilingualViewExtensionOptions) {
  return [
    CustomDocument,
    Text,
    Paragraph,
    Bold,
    Italic,
    Code,
    Highlight,
    Underline,
    SafeLink,
    BilingualBulletList,
    BilingualOrderedList,
    ListItem,
    HardBreak,
    HorizontalRule,
    History,
    ZhHeading,
    EnHeading,
    BilingualHeading,
    ZhParagraph,
    EnParagraph,
    BilingualPair,
    ProtectedCodeBlock,
    ProtectedTable,
    OriginalImage,
    FigureGroupSlot,
    createBilingualViewExtension(viewOptions),
  ];
}

function nodeHasText(node: Record<string, unknown> | undefined): boolean {
  if (!node) return false;
  if (node.type === "text") return Boolean(String(node.text || "").trim());
  const content = (node.content as Record<string, unknown>[]) || [];
  return content.some((child) => nodeHasText(child));
}

/** 根据用户实际填写的英文子节点内容同步 enReady 标志，确保显式双语映射精确无误。 */
export function normalizeDocBeforeSave(doc: Record<string, unknown>): Record<string, unknown> {
  const clone = JSON.parse(JSON.stringify(doc)) as { type: string; content?: Record<string, unknown>[] };
  for (const node of clone.content || []) {
    if (node.type === "bilingualPair" || node.type === "bilingualHeading") {
      const attrs = (node.attrs || {}) as Record<string, unknown>;
      const children = (node.content as Record<string, unknown>[]) || [];
      const enChild = children.find((c) => c.type === "enParagraph" || c.type === "enHeading");
      attrs.enReady = nodeHasText(enChild);
      node.attrs = attrs;
    }
  }
  return clone;
}

export interface SelectionExtractResult {
  ok: boolean;
  error?: string;
  pairIds: string[];
  previewLines: { zh: string; en: string }[];
  hasPendingEn?: boolean;
}

/**
 * 整段转图选区扩展与边界校验：
 * 哪怕用户只选中半句话，也自动扩展到覆盖的完整 bilingualPair 范围；
 * 若跨标题、代码块、表格、原图或已有图组，明确报错拦阻，绝不静默跳过。
 */
export function extractSelectedPairIds(editor: Editor): SelectionExtractResult {
  const { from, to } = editor.state.selection;
  const doc = editor.state.doc;

  const startIndex = doc.resolve(from).index(0);
  const endIndex = doc.resolve(to).index(0);
  const low = Math.min(startIndex, endIndex);
  const high = Math.max(startIndex, endIndex);

  const pairIds: string[] = [];
  const previewLines: { zh: string; en: string }[] = [];
  let hasPendingEn = false;

  for (let i = low; i <= high; i++) {
    const child = doc.child(i);
    if (child.type.name === "bilingualHeading") {
      return { ok: false, error: "选区跨过章节标题，请仅选择同一节内的连续正文段落。", pairIds: [], previewLines: [] };
    }
    if (child.type.name === "protectedCodeBlock") {
      return { ok: false, error: "选区包含受保护代码块，代码块不能转为配图，请调整范围。", pairIds: [], previewLines: [] };
    }
    if (child.type.name === "protectedTable") {
      return { ok: false, error: "选区包含受保护表格，不能直接转为配图，请调整范围。", pairIds: [], previewLines: [] };
    }
    if (child.type.name === "originalImage") {
      return { ok: false, error: "选区包含原稿图片，请调整范围。", pairIds: [], previewLines: [] };
    }
    if (child.type.name === "figureGroupSlot") {
      return { ok: false, error: "选区包含已有配图卡，请先「恢复本组原文」后再重新选择。", pairIds: [], previewLines: [] };
    }
    if (child.type.name !== "bilingualPair") {
      return { ok: false, error: "请在正文段落内选择要转为配图的连续段落。", pairIds: [], previewLines: [] };
    }
    pairIds.push(String(child.attrs.pairId));
    const zhText = child.childCount > 0 ? child.child(0).textContent.trim() : "";
    const enText = child.childCount > 1 ? child.child(1).textContent.trim() : "";
    if (!enText) hasPendingEn = true;
    previewLines.push({ zh: zhText, en: enText });
  }

  if (!pairIds.length) {
    return { ok: false, error: "请先在正文中选择一段文字。", pairIds: [], previewLines: [] };
  }
  return { ok: true, pairIds, previewLines, hasPendingEn };
}
