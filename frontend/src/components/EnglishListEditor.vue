<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, ref, watch } from "vue";
import type { WorkbenchEditorBus } from "@/components/FigureGroupNodeView.vue";
import { useUiStore } from "@/stores/ui";

export interface ListSegmentInfo {
  text: string;
  isBold?: boolean;
  isItalic?: boolean;
  isUnderline?: boolean;
  isHighlight?: boolean;
  isLink?: boolean;
  href?: string;
  isCode?: boolean;
}

const props = defineProps<{
  articleId: string;
  nodeId: string;
  listType: "bulletList" | "orderedList";
  start: number;
  zhMatrix: ListSegmentInfo[][];
  enItems: string[][] | string[] | null;
  enSourceHash: string | null;
  enNeedsReview: boolean;
  complexReason?: string;
  locked?: boolean;
  isFlashing?: boolean;
}>();

const bus = inject<WorkbenchEditorBus>("workbenchBus");
const ui = useUiStore();
const rootEl = ref<HTMLElement | null>(null);

watch(
  [rootEl, () => props.articleId, () => props.nodeId],
  ([el], [prevEl, prevAid, prevId]) => {
    if (prevEl && prevAid && prevId) {
      bus?.registerJumpEl?.(prevAid, "en", "list", prevId, null);
    }
    if (el && props.articleId && props.nodeId) {
      bus?.registerJumpEl?.(props.articleId, "en", "list", props.nodeId, el);
    }
  },
  { immediate: true },
);

const sourceSignature = computed(() =>
  JSON.stringify({ t: props.listType, s: props.start, m: props.zhMatrix, c: props.complexReason || "" }),
);
const draftKey = computed(() => `${props.articleId}:list:${props.nodeId}`);

const draftItems = ref<string[][]>([]);
const draftSourceHash = ref<string | undefined>(undefined);
const dirty = ref(false);
const editing = ref(false);
const showSourceRef = ref(false);
const translating = ref(false);
const saving = ref(false);
const lastInitKey = ref("");
let translateSeq = 0;

// 维护 contenteditable 片段 DOM 引用（不直接用 {{}} 绑定，防止光标跳动）
const segElMap = new Map<string, HTMLElement>();
let activeComposingKey: string | null = null;

function segKey(ri: number, si: number): string {
  return `${ri}:${si}`;
}

function setSegEl(ri: number, si: number, el: unknown) {
  const k = segKey(ri, si);
  if (el instanceof HTMLElement) {
    segElMap.set(k, el);
  } else {
    segElMap.delete(k);
  }
}

function writeDraftIntoDom() {
  for (let ri = 0; ri < props.zhMatrix.length; ri++) {
    const row = props.zhMatrix[ri];
    for (let si = 0; si < row.length; si++) {
      const k = segKey(ri, si);
      const el = segElMap.get(k);
      if (!el || activeComposingKey === k) continue;
      const val = draftItems.value[ri]?.[si] ?? "";
      if (el.textContent !== val) {
        el.textContent = val;
      }
    }
  }
}

const hasCompleteEn = computed(() => {
  if (props.complexReason || props.enNeedsReview) return false;
  const raw = props.enItems;
  if (!Array.isArray(raw) || raw.length !== props.zhMatrix.length) return false;
  if (raw.every((x) => Array.isArray(x))) {
    const mat = raw as string[][];
    return mat.every(
      (r, i) =>
        r.length === props.zhMatrix[i].length &&
        r.every((cell, j) => !props.zhMatrix[i][j].text.trim() || Boolean(String(cell || "").trim())),
    );
  }
  const hasRichSeg = props.zhMatrix.some((row) => row.length > 1 || row.some((seg) => seg.isLink || seg.isCode));
  if (hasRichSeg) return false;
  return (raw as string[]).every(
    (s, i) => !props.zhMatrix[i].map((seg) => seg.text).join("").trim() || Boolean(String(s || "").trim()),
  );
});

const isEditMode = computed(() => !props.complexReason && (editing.value || dirty.value || !hasCompleteEn.value));

function syncDraftFromProps() {
  const raw = props.enItems;
  if (Array.isArray(raw) && raw.length === props.zhMatrix.length) {
    if (raw.every((x) => Array.isArray(x))) {
      draftItems.value = props.zhMatrix.map((row, ri) =>
        row.map((_, si) => String(((raw as string[][])[ri] || [])[si] ?? "")),
      );
    } else {
      draftItems.value = props.zhMatrix.map((row, ri) =>
        row.map((_, si) => (si === 0 ? String((raw as string[])[ri] ?? "") : "")),
      );
    }
  } else {
    draftItems.value = props.zhMatrix.map((row) => row.map(() => ""));
  }
  draftSourceHash.value = !props.enNeedsReview && props.enSourceHash ? props.enSourceHash : undefined;
  dirty.value = false;
  bus?.onBlockDraftStateChange?.(draftKey.value, false);
  nextTick(writeDraftIntoDom);
}

watch(
  [draftKey, sourceSignature, () => props.enItems, () => props.enNeedsReview],
  () => {
    const keyNow = `${draftKey.value}:${sourceSignature.value}`;
    if (lastInitKey.value !== keyNow || !dirty.value) {
      lastInitKey.value = keyNow;
      syncDraftFromProps();
    }
  },
  { immediate: true, deep: true },
);

watch(isEditMode, (now) => {
  if (now) nextTick(writeDraftIntoDom);
});

onBeforeUnmount(() => {
  bus?.onBlockDraftStateChange?.(draftKey.value, false);
  if (props.articleId && props.nodeId) {
    bus?.registerJumpEl?.(props.articleId, "en", "list", props.nodeId, null);
  }
  segElMap.clear();
});

function markDirty() {
  dirty.value = true;
  bus?.onBlockDraftStateChange?.(draftKey.value, true);
}

function enterEdit(focusRi?: number, focusSi?: number) {
  if (props.locked || props.complexReason) return;
  editing.value = true;
  nextTick(() => {
    writeDraftIntoDom();
    if (typeof focusRi === "number") {
      const target = segElMap.get(segKey(focusRi, focusSi ?? 0));
      target?.focus();
    }
  });
}

function cancelEdit() {
  syncDraftFromProps();
  editing.value = false;
  showSourceRef.value = false;
}

function onSegInput(ri: number, si: number, ev: Event) {
  if (activeComposingKey === segKey(ri, si)) return;
  const el = ev.target as HTMLElement;
  if (!draftItems.value[ri]) return;
  draftItems.value[ri][si] = el.textContent ?? "";
  markDirty();
}

function onSegCompositionStart(ri: number, si: number) {
  activeComposingKey = segKey(ri, si);
}

function onSegCompositionEnd(ri: number, si: number, ev: Event) {
  if (activeComposingKey === segKey(ri, si)) {
    activeComposingKey = null;
  }
  onSegInput(ri, si, ev);
}

function onSegKeydown(ev: KeyboardEvent) {
  if (ev.key === "Enter" && !ev.isComposing) {
    ev.preventDefault();
  } else if (ev.key === "Escape" && !ev.isComposing && !dirty.value && hasCompleteEn.value) {
    cancelEdit();
  }
}

function onSegPaste(ri: number, si: number, ev: ClipboardEvent) {
  const text = (ev.clipboardData?.getData("text/plain") || "").replace(/\r?\n/g, " ");
  if (!text) return;
  ev.preventDefault();
  const sel = window.getSelection();
  if (!sel || !sel.rangeCount) return;
  const range = sel.getRangeAt(0);
  range.deleteContents();
  const node = document.createTextNode(text);
  range.insertNode(node);
  range.setStartAfter(node);
  range.collapse(true);
  sel.removeAllRanges();
  sel.addRange(range);
  const el = segElMap.get(segKey(ri, si));
  if (el && draftItems.value[ri]) {
    draftItems.value[ri][si] = el.textContent ?? "";
    markDirty();
  }
}

function segClasses(seg: ListSegmentInfo) {
  return {
    "is-bold": Boolean(seg.isBold),
    "is-italic": Boolean(seg.isItalic),
    "is-underline": Boolean(seg.isUnderline),
    "is-highlight": Boolean(seg.isHighlight),
    "is-code": Boolean(seg.isCode),
    "is-link": Boolean(seg.isLink),
  };
}

function segTitle(seg: ListSegmentInfo): string | undefined {
  if (seg.isLink && seg.href) return `链接：${seg.href}`;
  if (seg.isCode) return "行内代码";
  if (seg.isBold) return "加粗片段";
  return undefined;
}

function isSinglePunctuation(txt: string): boolean {
  return /^[.,;:!?。，；：！？、”’)"'\]]+$/.test(txt.trim());
}

function copySourceAsEn() {
  draftItems.value = props.zhMatrix.map((row) => row.map((seg) => seg.text));
  draftSourceHash.value = undefined;
  markDirty();
  editing.value = true;
  nextTick(writeDraftIntoDom);
}

async function runAiTranslate() {
  if (!bus?.onTranslateListBlock || translating.value || props.locked || props.complexReason) return;
  const seq = ++translateSeq;
  const boundKey = `${draftKey.value}:${sourceSignature.value}`;
  translating.value = true;
  try {
    const res = await bus.onTranslateListBlock(props.nodeId);
    if (seq !== translateSeq || boundKey !== `${draftKey.value}:${sourceSignature.value}`) return;
    if (res) {
      if (dirty.value) {
        const ok = window.confirm("你已手动修改了此列表英文草案，是否用 AI 补译结果替换当前草稿？");
        if (!ok) return;
      }
      draftItems.value = res.enItems.map((r) => [...r]);
      draftSourceHash.value = res.sourceHash;
      markDirty();
      editing.value = true;
      nextTick(writeDraftIntoDom);
      ui.showToast("已生成列表英文草案，核对后点击「保存译文」");
    }
  } finally {
    if (seq === translateSeq) translating.value = false;
  }
}

async function saveTranslation() {
  if (!bus?.onSaveListTranslation || saving.value || props.locked || props.complexReason) return;
  // 保存前兜底同步 DOM 中尚未 flush 的文本
  writeFromDomIfActive();
  saving.value = true;
  try {
    const ok = await bus.onSaveListTranslation(props.nodeId, {
      enItems: draftItems.value.map((r) => [...r]),
      enSourceHash: draftSourceHash.value,
    });
    if (ok) {
      dirty.value = false;
      editing.value = false;
      showSourceRef.value = false;
      bus?.onBlockDraftStateChange?.(draftKey.value, false);
    }
  } finally {
    saving.value = false;
  }
}

function writeFromDomIfActive() {
  for (let ri = 0; ri < props.zhMatrix.length; ri++) {
    const row = props.zhMatrix[ri];
    for (let si = 0; si < row.length; si++) {
      const el = segElMap.get(segKey(ri, si));
      if (el && draftItems.value[ri]) {
        draftItems.value[ri][si] = el.textContent ?? "";
      }
    }
  }
}

function jumpToZh() {
  bus?.onJumpToTarget?.("zh", "list", props.nodeId);
}
</script>

<template>
  <div
    ref="rootEl"
    :id="`en-list-${nodeId}`"
    class="split-en-list-wrap"
    :class="{ 'is-editing': isEditMode, 'is-complex': Boolean(complexReason), flash: isFlashing }"
  >
    <!-- 复杂列表告警：需先在中文区拆平 -->
    <template v-if="complexReason">
      <div class="split-en-list-toolbar is-always">
        <span class="orig-en-badge is-warn">复杂列表需先在中文区拆平</span>
        <i class="spacer" />
        <button
          type="button"
          class="tt-en-toggle tt-zh-jump"
          aria-label="跳回上方中文列表"
          @click="jumpToZh"
        >
          中文↑
        </button>
      </div>
      <div class="split-en-list-complex-note">
        {{ complexReason }}（请在上方中文区整理为单段非嵌套条目后再补译，送稿前仍会阻断。）
      </div>
    </template>

    <!-- 方案 1 默认阅读态：干净的原生英文列表，无表单大框、无切碎输入框、无中文原文干扰 -->
    <template v-else-if="!isEditMode">
      <div class="split-en-list-reading">
        <component
          :is="listType === 'orderedList' ? 'ol' : 'ul'"
          class="split-en-native-list"
          :start="listType === 'orderedList' && start !== 1 ? start : undefined"
        >
          <li
            v-for="(rowSegs, ri) in zhMatrix"
            :key="`${nodeId}-read-${ri}`"
            class="split-en-native-li"
            title="点击编辑此英文列表"
            @click="enterEdit(ri, 0)"
          >
            <template v-for="(seg, si) in rowSegs" :key="`${nodeId}-rseg-${ri}-${si}`">
              <a
                v-if="seg.isLink && seg.href"
                :href="seg.href"
                target="_blank"
                rel="noopener noreferrer"
                class="split-en-inline"
                :class="segClasses(seg)"
                @click.stop
              >{{ draftItems[ri]?.[si] ?? "" }}</a>
              <code
                v-else-if="seg.isCode"
                class="split-en-inline"
                :class="segClasses(seg)"
              >{{ draftItems[ri]?.[si] ?? "" }}</code>
              <span
                v-else
                class="split-en-inline"
                :class="segClasses(seg)"
              >{{ draftItems[ri]?.[si] ?? "" }}</span>
            </template>
          </li>
        </component>
        <div class="split-en-list-hover-actions">
          <button
            v-if="!locked"
            type="button"
            class="tt-en-toggle tt-zh-jump"
            aria-label="编辑英文列表"
            @click="enterEdit(0, 0)"
          >
            编辑
          </button>
          <button
            type="button"
            class="tt-en-toggle tt-zh-jump"
            aria-label="跳回上方中文列表"
            @click="jumpToZh"
          >
            中文↑
          </button>
        </div>
      </div>
    </template>

    <!-- 行内流式编辑态：整条句子自然换行排版，粗体/链接/代码/句号保持在同一行内，零单行截断 -->
    <template v-else>
      <div class="split-en-list-toolbar is-always">
        <span class="orig-en-badge" :class="hasCompleteEn && !dirty ? 'is-ok' : 'is-warn'">
          {{
            dirty
              ? "草稿未保存"
              : enNeedsReview
                ? "源列表变更 · 待核对"
                : !hasCompleteEn
                  ? "待补英文译文"
                  : "编辑英文列表"
          }}
        </span>
        <i class="spacer" />
        <button
          type="button"
          class="ghost"
          style="height: 24px; font-size: 11.5px; padding: 0 7px"
          @click="showSourceRef = !showSourceRef"
        >
          {{ showSourceRef ? "隐藏中文" : "对照中文" }}
        </button>
        <button
          type="button"
          class="tt-en-toggle tt-zh-jump"
          aria-label="跳回上方中文列表"
          @click="jumpToZh"
        >
          中文↑
        </button>
        <button
          v-if="ui.auth.aiConfigured"
          type="button"
          class="outline"
          style="height: 24px; font-size: 11.5px; padding: 0 8px"
          :disabled="translating || locked"
          @click="runAiTranslate"
        >
          {{ translating ? "补译中…" : "AI 补译" }}
        </button>
        <button
          v-if="!hasCompleteEn"
          type="button"
          class="ghost"
          style="height: 24px; font-size: 11.5px; padding: 0 7px"
          :disabled="locked"
          @click="copySourceAsEn"
        >
          复制原文
        </button>
        <button
          v-if="hasCompleteEn"
          type="button"
          class="ghost"
          style="height: 24px; font-size: 11.5px; padding: 0 7px"
          :disabled="saving"
          @click="cancelEdit"
        >
          取消
        </button>
        <button
          type="button"
          class="primary"
          style="height: 24px; font-size: 11.5px; padding: 0 10px"
          :disabled="saving || locked"
          @click="saveTranslation"
        >
          {{ saving ? "保存中…" : "保存译文" }}
        </button>
      </div>

      <component
        :is="listType === 'orderedList' ? 'ol' : 'ul'"
        class="split-en-native-list is-edit-flow"
        :start="listType === 'orderedList' && start !== 1 ? start : undefined"
      >
        <li
          v-for="(rowSegs, ri) in zhMatrix"
          :key="`${nodeId}-edit-${ri}`"
          class="split-en-edit-li"
        >
          <div v-if="showSourceRef || !hasCompleteEn" class="split-en-list-src-inline">
            {{ rowSegs.map((s) => s.text).join("") }}
          </div>
          <p class="split-en-list-flow">
            <span
              v-for="(seg, si) in rowSegs"
              :key="`${nodeId}-eseg-${ri}-${si}`"
              :ref="(el) => setSegEl(ri, si, el)"
              class="split-en-seg-edit"
              :class="{
                ...segClasses(seg),
                'is-punct': isSinglePunctuation(seg.text),
              }"
              :contenteditable="locked ? 'false' : 'true'"
              spellcheck="false"
              :title="segTitle(seg)"
              :data-placeholder="seg.text ? `English` : ''"
              @input="onSegInput(ri, si, $event)"
              @compositionstart="onSegCompositionStart(ri, si)"
              @compositionend="onSegCompositionEnd(ri, si, $event)"
              @keydown="onSegKeydown"
              @paste="onSegPaste(ri, si, $event)"
            />
          </p>
        </li>
      </component>
      <div class="split-en-list-edit-hint">
        整句自然换行编辑；带底虚线的片段对应原中文的加粗、链接或行内代码。
      </div>
    </template>
  </div>
</template>
