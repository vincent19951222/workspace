<script setup lang="ts">
import { computed, inject, onBeforeUnmount, ref, watch } from "vue";
import type { WorkbenchEditorBus } from "@/components/FigureGroupNodeView.vue";
import { useUiStore } from "@/stores/ui";

const props = defineProps<{
  articleId: string;
  nodeId: string;
  headers: string[];
  rows: string[][];
  headersEn: string[] | null;
  rowsEn: string[][] | null;
  enSourceHash: string | null;
  enNeedsReview: boolean;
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
      bus?.registerJumpEl?.(prevAid, "en", "table", prevId, null);
    }
    if (el && props.articleId && props.nodeId) {
      bus?.registerJumpEl?.(props.articleId, "en", "table", props.nodeId, el);
    }
  },
  { immediate: true },
);

const sourceSignature = computed(() => JSON.stringify({ h: props.headers, r: props.rows }));
const draftKey = computed(() => `${props.articleId}:table:${props.nodeId}`);

const draftHeadersEn = ref<string[]>([]);
const draftRowsEn = ref<string[][]>([]);
const draftSourceHash = ref<string | undefined>(undefined);
const dirty = ref(false);
const translating = ref(false);
const saving = ref(false);
const lastInitKey = ref("");
let translateSeq = 0;

const hasCompleteEn = computed(() => {
  if (!props.headersEn || !props.rowsEn) return false;
  if (props.headersEn.length !== props.headers.length || props.rowsEn.length !== props.rows.length) {
    return false;
  }
  for (let i = 0; i < props.headers.length; i += 1) {
    if (props.headers[i].trim() && !String(props.headersEn[i] || "").trim()) return false;
  }
  for (let r = 0; r < props.rows.length; r += 1) {
    if (!Array.isArray(props.rowsEn[r]) || props.rowsEn[r].length !== props.rows[r].length) return false;
    for (let c = 0; c < props.rows[r].length; c += 1) {
      if (props.rows[r][c].trim() && !String(props.rowsEn[r][c] || "").trim()) return false;
    }
  }
  return !props.enNeedsReview;
});

function syncDraftFromProps() {
  draftHeadersEn.value = props.headers.map((_, i) => String(props.headersEn?.[i] ?? ""));
  draftRowsEn.value = props.rows.map((r, ri) => r.map((_, ci) => String(props.rowsEn?.[ri]?.[ci] ?? "")));
  draftSourceHash.value = !props.enNeedsReview && props.enSourceHash ? props.enSourceHash : undefined;
  dirty.value = false;
  bus?.onBlockDraftStateChange?.(draftKey.value, false);
}

watch(
  [draftKey, sourceSignature, () => props.headersEn, () => props.rowsEn, () => props.enNeedsReview],
  () => {
    const keyNow = `${draftKey.value}:${sourceSignature.value}`;
    if (lastInitKey.value !== keyNow || !dirty.value) {
      lastInitKey.value = keyNow;
      syncDraftFromProps();
    }
  },
  { immediate: true, deep: true },
);

onBeforeUnmount(() => {
  bus?.onBlockDraftStateChange?.(draftKey.value, false);
  if (props.articleId && props.nodeId) {
    bus?.registerJumpEl?.(props.articleId, "en", "table", props.nodeId, null);
  }
});

function markDirty() {
  dirty.value = true;
  bus?.onBlockDraftStateChange?.(draftKey.value, true);
}

function copySourceAsEn() {
  draftHeadersEn.value = [...props.headers];
  draftRowsEn.value = props.rows.map((r) => [...r]);
  draftSourceHash.value = undefined;
  markDirty();
}

async function runAiTranslate() {
  if (!bus?.onTranslateTableBlock || translating.value || props.locked) return;
  const seq = ++translateSeq;
  const boundKey = `${draftKey.value}:${sourceSignature.value}`;
  translating.value = true;
  try {
    const res = await bus.onTranslateTableBlock(props.nodeId);
    if (seq !== translateSeq || boundKey !== `${draftKey.value}:${sourceSignature.value}`) return;
    if (res) {
      if (dirty.value) {
        const ok = window.confirm("你已手动修改了此表英文草案，是否用 AI 补译结果替换当前草稿？");
        if (!ok) return;
      }
      draftHeadersEn.value = [...res.headersEn];
      draftRowsEn.value = res.rowsEn.map((r) => [...r]);
      draftSourceHash.value = res.sourceHash;
      markDirty();
      ui.showToast("已生成表格英文草案，核对后点击「确认保存译文」");
    }
  } finally {
    if (seq === translateSeq) translating.value = false;
  }
}

async function saveTranslation() {
  if (!bus?.onSaveTableTranslation || saving.value || props.locked) return;
  saving.value = true;
  try {
    const ok = await bus.onSaveTableTranslation(props.nodeId, {
      headersEn: [...draftHeadersEn.value],
      rowsEn: draftRowsEn.value.map((r) => [...r]),
      enSourceHash: draftSourceHash.value,
    });
    if (ok) {
      dirty.value = false;
      bus?.onBlockDraftStateChange?.(draftKey.value, false);
    }
  } finally {
    saving.value = false;
  }
}

function jumpToZh() {
  bus?.onJumpToTarget?.("zh", "table", props.nodeId);
}
</script>

<template>
  <div
    ref="rootEl"
    :id="`en-table-${nodeId}`"
    class="split-en-card"
    :class="{ flash: isFlashing }"
  >
    <div class="row split-en-card-head">
      <strong>English Table</strong>
      <span class="orig-en-badge" :class="hasCompleteEn && !dirty ? 'is-ok' : 'is-warn'">
        {{
          dirty
            ? "草稿未确认"
            : hasCompleteEn
              ? "英文译文已确认"
              : enNeedsReview
                ? "源表变更 · 待核对"
                : "待补英文译文（阻断送稿）"
        }}
      </span>
      <i class="spacer" />
      <button
        type="button"
        class="ghost"
        style="height: 26px; font-size: 11.5px"
        aria-label="跳回上方中文表格"
        @click="jumpToZh"
      >
        中文↑
      </button>
      <button
        v-if="ui.auth.aiConfigured"
        type="button"
        class="outline"
        style="height: 26px; font-size: 11.5px"
        :disabled="translating || locked"
        @click="runAiTranslate"
      >
        {{ translating ? "补译中…" : "AI 一键补译" }}
      </button>
      <button
        type="button"
        class="ghost"
        style="height: 26px; font-size: 11.5px"
        :disabled="locked"
        @click="copySourceAsEn"
      >
        复制原文
      </button>
      <button
        type="button"
        class="primary"
        style="height: 26px; font-size: 11.5px"
        :disabled="saving || locked"
        @click="saveTranslation"
      >
        {{ saving ? "保存中…" : "确认保存译文" }}
      </button>
    </div>

    <div style="overflow-x: auto">
      <table class="split-en-table">
        <thead>
          <tr>
            <th v-for="(h, i) in headers" :key="`eh-${i}`">
              <div class="split-en-cell-src">{{ h || "（空表头）" }}</div>
              <input
                v-model="draftHeadersEn[i]"
                type="text"
                :disabled="locked"
                :placeholder="h ? `English: ${h}` : '（保持空）'"
                @input="markDirty"
              />
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(r, ri) in rows" :key="`er-${ri}`">
            <td v-for="(cell, ci) in r" :key="`ec-${ri}-${ci}`">
              <div class="split-en-cell-src">{{ cell || "（空格）" }}</div>
              <input
                v-model="draftRowsEn[ri][ci]"
                type="text"
                :disabled="locked"
                :placeholder="cell ? `English: ${cell}` : '（保持空）'"
                @input="markDirty"
              />
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
