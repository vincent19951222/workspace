<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, ref, watch } from "vue";
import type { Editor } from "@tiptap/core";
import { EditorState, TextSelection, type Transaction } from "@tiptap/pm/state";
import { EditorView } from "@tiptap/pm/view";
import { Slice, type Schema } from "@tiptap/pm/model";
import { toggleMark } from "@tiptap/pm/commands";
import type { WorkbenchEditorBus } from "@/components/FigureGroupNodeView.vue";
import {
  applyEnSubStepsToMainEditor,
  buildSubDocFromMainEnNode,
  createSingleEnBlockSchema,
  findEnBlockLocation,
  fragmentSignature,
  type EnBlockKind,
} from "@/editor/splitBridge";
import { useUiStore } from "@/stores/ui";

const props = defineProps<{
  mainEditor: Editor;
  articleId: string;
  blockId: string;
  blockType: EnBlockKind;
  tag?: string;
  level?: number;
  enNodeJson: Record<string, unknown>;
  enContentSig: string;
  locked: boolean;
  isActive: boolean;
  isFlashing: boolean;
}>();

const emit = defineEmits<{
  activate: [blockId: string];
  deactivate: [blockId: string];
  moveNext: [blockId: string];
  movePrev: [blockId: string];
  composingChange: [composing: boolean];
  selectionChange: [];
}>();

const bus = inject<WorkbenchEditorBus>("workbenchBus");
const ui = useUiStore();

const wrapperRef = ref<HTMLElement | null>(null);
const mountRef = ref<HTMLElement | null>(null);

let subView: EditorView | null = null;
let subSchema: Schema | null = null;
let lastKnownMainSig = props.enContentSig;
let isComposing = false;
let preCompMainSig = "";
let deferredExternalSig: string | null = null;
let hasLocalConflictDraft = false;

const jumpKind = computed<"heading" | "pair">(() =>
  props.blockType === "bilingualHeading" ? "heading" : "pair",
);

const childNodeName = computed<"enParagraph" | "enHeading">(() =>
  props.blockType === "bilingualHeading" ? "enHeading" : "enParagraph",
);

watch(
  [wrapperRef, () => props.articleId, jumpKind, () => props.blockId],
  ([el], [prevEl, prevAid, prevKind, prevId]) => {
    if (prevEl && prevAid && prevKind && prevId) {
      bus?.registerJumpEl?.(prevAid, "en", prevKind, prevId, null);
    }
    if (el && props.articleId && props.blockId) {
      bus?.registerJumpEl?.(props.articleId, "en", jumpKind.value, props.blockId, el);
    }
  },
  { immediate: true },
);

function escapeHtml(s: string): string {
  return s
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function renderInlineNodeHtml(node: Record<string, unknown>): string {
  const ntype = String(node.type || "");
  if (ntype === "hardBreak") return "<br />";
  if (ntype === "text") {
    let out = escapeHtml(String(node.text || ""));
    const marks = (node.marks as Array<{ type: string; attrs?: Record<string, unknown> }>) || [];
    for (const m of marks) {
      if (m.type === "bold") out = `<strong>${out}</strong>`;
      else if (m.type === "italic") out = `<em>${out}</em>`;
      else if (m.type === "underline") out = `<u>${out}</u>`;
      else if (m.type === "highlight") out = `<mark>${out}</mark>`;
      else if (m.type === "code") out = `<code>${out}</code>`;
      else if (m.type === "link") {
        const href = String(m.attrs?.href || "");
        if (/^https?:\/\//i.test(href)) {
          out = `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${out}</a>`;
        }
      }
    }
    return out;
  }
  const children = (node.content as Record<string, unknown>[]) || [];
  return children.map(renderInlineNodeHtml).join("");
}

const previewHtml = computed(() => {
  const children = (props.enNodeJson.content as Record<string, unknown>[]) || [];
  return children.map(renderInlineNodeHtml).join("");
});

const hasText = computed(() => {
  const walk = (n: Record<string, unknown>): boolean => {
    if (n.type === "text") return Boolean(String(n.text || "").trim());
    const ch = (n.content as Record<string, unknown>[]) || [];
    return ch.some(walk);
  };
  return walk(props.enNodeJson);
});

const roleBadge = computed(() => {
  if (props.blockType === "bilingualHeading") return `H${props.level || 2}`;
  if (props.tag === "blockquote") return "Quote";
  if (props.tag === "elder") return "Elder";
  if (props.tag === "robot") return "Robot";
  return "";
});

const placeholderText = computed(() =>
  props.blockType === "bilingualHeading"
    ? "点击输入英文小标题（当前为空，将阻断送稿）…"
    : "点击输入英文段落译文（当前为空，将阻断送稿）…",
);

function syncSubViewFromMain() {
  if (!subView || !subSchema || isComposing || hasLocalConflictDraft) return;
  const loc = findEnBlockLocation(props.mainEditor.state.doc, props.blockId, props.blockType);
  if (!loc) return;
  const mainSig = fragmentSignature(loc.enNode.content);
  if (mainSig === lastKnownMainSig) return;
  const nextDoc = buildSubDocFromMainEnNode(subSchema, loc.enNode);
  const maxPos = Math.max(1, nextDoc.child(0).nodeSize - 1);
  const oldFrom = Math.min(Math.max(1, subView.state.selection.from), maxPos);
  const oldTo = Math.min(Math.max(1, subView.state.selection.to), maxPos);
  const nextState = EditorState.create({
    schema: subSchema,
    doc: nextDoc,
    selection: TextSelection.create(nextDoc, oldFrom, oldTo),
  });
  lastKnownMainSig = mainSig;
  subView.updateState(nextState);
  emit("selectionChange");
}

function commitCompositionToMain() {
  if (!subView) return;
  const curContent = subView.state.doc.child(0).content;
  const curSig = fragmentSignature(curContent);
  if (curSig === preCompMainSig) {
    lastKnownMainSig = curSig;
    if (deferredExternalSig && deferredExternalSig !== curSig) {
      deferredExternalSig = null;
      syncSubViewFromMain();
    }
    return;
  }
  const loc = findEnBlockLocation(props.mainEditor.state.doc, props.blockId, props.blockType);
  if (!loc || fragmentSignature(loc.enNode.content) !== preCompMainSig) {
    hasLocalConflictDraft = true;
    ui.showToast("该段英文在输入法组词期间被外部更新，已保留你的草稿，请核对后继续编辑");
    return;
  }
  // 将组合结果构造成一次局部替换步骤并经安全桥提交主文档
  const dummyOldDoc = buildSubDocFromMainEnNode(subSchema!, loc.enNode);
  const oldEnd = 1 + dummyOldDoc.child(0).content.size;
  const replaceTr = EditorState.create({ schema: subSchema!, doc: dummyOldDoc }).tr.replaceWith(
    1,
    oldEnd,
    curContent,
  );
  const res = applyEnSubStepsToMainEditor(props.mainEditor, {
    blockId: props.blockId,
    blockType: props.blockType,
    expectedOldEnContentJson: preCompMainSig,
    subSteps: replaceTr.steps,
    newEnHasText: subView.state.doc.child(0).textContent.trim().length > 0,
  });
  if (res.ok) {
    lastKnownMainSig = curSig;
    hasLocalConflictDraft = false;
  } else {
    hasLocalConflictDraft = true;
    ui.showToast("英文段映射失败，已保留本地草稿，请核对后再保存");
  }
  if (deferredExternalSig && deferredExternalSig !== lastKnownMainSig && !hasLocalConflictDraft) {
    deferredExternalSig = null;
    syncSubViewFromMain();
  }
}

function destroySubView() {
  if (isComposing) {
    isComposing = false;
    emit("composingChange", false);
  }
  if (subView) {
    subView.destroy();
    subView = null;
  }
  subSchema = null;
  deferredExternalSig = null;
  hasLocalConflictDraft = false;
}

function mountSubView() {
  destroySubView();
  if (!mountRef.value || props.locked) return;
  const loc = findEnBlockLocation(props.mainEditor.state.doc, props.blockId, props.blockType);
  if (!loc) return;

  subSchema = createSingleEnBlockSchema(props.mainEditor.state.schema, childNodeName.value);
  const initialDoc = buildSubDocFromMainEnNode(subSchema, loc.enNode);
  lastKnownMainSig = fragmentSignature(loc.enNode.content);
  hasLocalConflictDraft = false;

  const endPos = Math.max(1, initialDoc.child(0).nodeSize - 1);
  const state = EditorState.create({
    schema: subSchema,
    doc: initialDoc,
    selection: TextSelection.create(initialDoc, endPos),
  });

  subView = new EditorView(mountRef.value, {
    state,
    editable: () => !props.locked,
    attributes: {
      class: "split-en-subview-content",
      role: "textbox",
      "aria-multiline": "true",
      "aria-label": props.blockType === "bilingualHeading" ? "英文小标题编辑区" : "英文段落编辑区",
    },
    transformPasted(slice) {
      // 严禁粘贴造块：将粘贴内容拍平为纯行内文本与受控 hardBreak
      if (!subSchema) return slice;
      const text = slice.content.textBetween(0, slice.content.size, "\n").replace(/\r\n?/g, "\n");
      const lines = text.split("\n");
      const nodes: Array<ReturnType<Schema["text"]>> = [];
      lines.forEach((line, idx) => {
        if (idx > 0 && subSchema?.nodes.hardBreak) {
          nodes.push(subSchema.nodes.hardBreak.create() as unknown as ReturnType<Schema["text"]>);
        }
        if (line) {
          nodes.push(subSchema!.text(line));
        }
      });
      const frag = subSchema.nodes[childNodeName.value].create(null, nodes).content;
      return new Slice(frag, 0, 0);
    },
    handleKeyDown(view, event) {
      if (isComposing || view.composing) return false;
      const mod = event.metaKey || event.ctrlKey;
      // Undo / Redo 统一路由到主编辑器 History
      if (mod && !event.altKey && event.key.toLowerCase() === "z") {
        event.preventDefault();
        if (event.shiftKey) {
          props.mainEditor.commands.redo();
        } else {
          props.mainEditor.commands.undo();
        }
        return true;
      }
      if (mod && !event.altKey && event.key.toLowerCase() === "y") {
        event.preventDefault();
        props.mainEditor.commands.redo();
        return true;
      }
      // 常用行内格式快捷键（仅发给当前英文子视图）
      if (mod && !event.altKey && event.key.toLowerCase() === "b") {
        event.preventDefault();
        toggleSubMark("bold");
        return true;
      }
      if (mod && !event.altKey && event.key.toLowerCase() === "u") {
        event.preventDefault();
        toggleSubMark("underline");
        return true;
      }
      if (mod && !event.altKey && event.key.toLowerCase() === "i") {
        event.preventDefault();
        toggleSubMark("italic");
        return true;
      }
      // Enter 跳下段，Shift+Enter 插入受控 hardBreak
      if (event.key === "Enter") {
        event.preventDefault();
        if (event.shiftKey && subSchema?.nodes.hardBreak) {
          const tr = view.state.tr.replaceSelectionWith(subSchema.nodes.hardBreak.create());
          view.dispatch(tr);
        } else {
          emit("moveNext", props.blockId);
        }
        return true;
      }
      // 严禁跨段删除
      if (event.key === "Backspace" && view.state.selection.empty && view.state.selection.from <= 1) {
        event.preventDefault();
        return true;
      }
      const maxPos = Math.max(1, view.state.doc.child(0).nodeSize - 1);
      if (event.key === "Delete" && view.state.selection.empty && view.state.selection.to >= maxPos) {
        event.preventDefault();
        return true;
      }
      if (event.key === "ArrowUp" && view.state.selection.empty && view.endOfTextblock("up")) {
        event.preventDefault();
        emit("movePrev", props.blockId);
        return true;
      }
      if (event.key === "ArrowDown" && view.state.selection.empty && view.endOfTextblock("down")) {
        event.preventDefault();
        emit("moveNext", props.blockId);
        return true;
      }
      return false;
    },
    handleDOMEvents: {
      compositionstart() {
        isComposing = true;
        preCompMainSig = lastKnownMainSig;
        emit("composingChange", true);
        return false;
      },
      compositionend() {
        isComposing = false;
        emit("composingChange", false);
        window.setTimeout(() => {
          commitCompositionToMain();
        }, 0);
        return false;
      },
      blur(_view, e) {
        const nextTarget = (e as FocusEvent).relatedTarget as HTMLElement | null;
        if (nextTarget && nextTarget.closest(".editor-tools")) {
          // 点击顶栏行内格式按钮时不销毁子视图，保持选区可格式化
          return false;
        }
        if (isComposing) {
          isComposing = false;
          emit("composingChange", false);
          commitCompositionToMain();
        }
        emit("deactivate", props.blockId);
        return false;
      },
    },
    dispatchTransaction(tr: Transaction) {
      if (!subView) return;
      const oldContent = subView.state.doc.child(0).content;
      const oldSig = fragmentSignature(oldContent);
      const nextState = subView.state.apply(tr);
      subView.updateState(nextState);
      emit("selectionChange");

      if (!tr.docChanged) return;
      if (isComposing || subView.composing) {
        // 输入法组词期间不向主文档落中间态
        return;
      }
      const nextContent = nextState.doc.child(0).content;
      const nextSig = fragmentSignature(nextContent);
      const res = applyEnSubStepsToMainEditor(props.mainEditor, {
        blockId: props.blockId,
        blockType: props.blockType,
        expectedOldEnContentJson: oldSig,
        subSteps: tr.steps,
        newEnHasText: nextState.doc.child(0).textContent.trim().length > 0,
      });
      if (res.ok) {
        lastKnownMainSig = nextSig;
        hasLocalConflictDraft = false;
      } else {
        hasLocalConflictDraft = true;
        ui.showToast("英文段结构已变更，已保留你的草稿，请核对后重新编辑");
      }
    },
  });

  subView.focus();
  emit("selectionChange");
}

function toggleSubMark(markName: "bold" | "italic" | "highlight" | "underline" | "code"): boolean {
  if (!subView || !subSchema) return false;
  const markType = subSchema.marks[markName];
  if (!markType) return false;
  const ok = toggleMark(markType)(subView.state, subView.dispatch);
  subView.focus();
  emit("selectionChange");
  return ok;
}

function isSubMarkActive(markName: "bold" | "italic" | "highlight" | "underline" | "code"): boolean {
  if (!subView || !subSchema) return false;
  const markType = subSchema.marks[markName];
  if (!markType) return false;
  const { from, $from, to, empty } = subView.state.selection;
  if (empty) {
    const stored = subView.state.storedMarks || $from.marks();
    return Boolean(markType.isInSet(stored));
  }
  return subView.state.doc.rangeHasMark(from, to, markType);
}

function commitAndFlush(): void {
  if (isComposing && subView) {
    isComposing = false;
    emit("composingChange", false);
    commitCompositionToMain();
  }
}

watch(
  () => [props.isActive, props.locked] as const,
  async ([active, locked]) => {
    if (active && !locked) {
      await nextTick();
      if (!subView) {
        mountSubView();
      } else {
        subView.focus();
      }
    } else {
      commitAndFlush();
      destroySubView();
    }
  },
  { immediate: true },
);

watch(
  () => props.enContentSig,
  (nextSig) => {
    if (!subView) {
      lastKnownMainSig = nextSig;
      return;
    }
    if (nextSig === lastKnownMainSig) return;
    if (isComposing) {
      deferredExternalSig = nextSig;
      return;
    }
    syncSubViewFromMain();
  },
);

onBeforeUnmount(() => {
  destroySubView();
  if (props.articleId && props.blockId) {
    bus?.registerJumpEl?.(props.articleId, "en", jumpKind.value, props.blockId, null);
  }
});

function handleActivate() {
  if (props.locked) return;
  emit("activate", props.blockId);
}

function handleJumpZh(e: MouseEvent) {
  e.stopPropagation();
  bus?.onJumpToTarget?.("zh", jumpKind.value, props.blockId);
}

defineExpose({
  toggleSubMark,
  isSubMarkActive,
  commitAndFlush,
  focusBlock: handleActivate,
});
</script>

<template>
  <div
    ref="wrapperRef"
    :id="`en-block-${blockId}`"
    class="split-en-block"
    :class="[
      blockType === 'bilingualHeading' ? `is-heading is-h${level || 2}` : `is-tag-${tag || 'p'}`,
      {
        'is-active': isActive && !locked,
        'is-empty': !hasText,
        flash: isFlashing,
      },
    ]"
  >
    <div class="split-en-block-side">
      <button
        type="button"
        class="tt-en-toggle tt-zh-jump"
        :aria-label="blockType === 'bilingualHeading' ? '跳回上方中文对应章节标题' : '跳回上方中文对应段落'"
        :title="blockType === 'bilingualHeading' ? '跳回中文小标题' : '跳回中文段落'"
        @mousedown.prevent
        @click="handleJumpZh"
      >
        中文↑
      </button>
    </div>
    <div class="split-en-block-main">
      <span v-if="roleBadge" class="split-en-role-tag">{{ roleBadge }}</span>
      <div v-if="isActive && !locked" ref="mountRef" class="split-en-mount" />
      <div
        v-else
        class="split-en-display"
        :class="{ 'is-placeholder': !hasText }"
        tabindex="0"
        role="textbox"
        :aria-label="blockType === 'bilingualHeading' ? '英文小标题，点击或回车编辑' : '英文段落，点击或回车编辑'"
        @click="handleActivate"
        @keydown.enter.prevent="handleActivate"
        @keydown.space.prevent="handleActivate"
      >
        <div v-if="hasText" v-html="previewHtml" />
        <span v-else>{{ placeholderText }}</span>
      </div>
    </div>
  </div>
</template>
