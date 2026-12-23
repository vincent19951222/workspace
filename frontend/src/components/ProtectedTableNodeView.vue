<script setup lang="ts">
import { computed, inject, onBeforeUnmount, ref, watch } from "vue";
import { NodeViewWrapper, type NodeViewProps } from "@tiptap/vue-3";
import type { WorkbenchEditorBus } from "@/components/FigureGroupNodeView.vue";

const props = defineProps<NodeViewProps>();
const bus = inject<WorkbenchEditorBus>("workbenchBus");
const boxRef = ref<HTMLElement | null>(null);

const nodeId = computed(() => String(props.node.attrs.id || ""));
const articleId = computed(() => bus?.article.value?.id || "");
const headers = computed<string[]>(() => (props.node.attrs.headers as string[]) || []);
const rows = computed<string[][]>(() => (props.node.attrs.rows as string[][]) || []);
const isSplitLayout = computed(() => bus?.article.value?.readingLayout === "zh_then_en");
const enNeedsReview = computed(() => Boolean(props.node.attrs.enNeedsReview));

const storedHeadersEn = computed<string[] | null>(() => {
  const raw = props.node.attrs.headersEn;
  return Array.isArray(raw) ? raw.map((x) => String(x ?? "")) : null;
});
const storedRowsEn = computed<string[][] | null>(() => {
  const raw = props.node.attrs.rowsEn;
  return Array.isArray(raw) ? raw.map((r) => (Array.isArray(r) ? r.map((x) => String(x ?? "")) : [])) : null;
});

const hasCompleteEn = computed(() => {
  if (!storedHeadersEn.value || !storedRowsEn.value) return false;
  if (storedHeadersEn.value.length !== headers.value.length || storedRowsEn.value.length !== rows.value.length) {
    return false;
  }
  for (let i = 0; i < headers.value.length; i += 1) {
    if (headers.value[i].trim() && !storedHeadersEn.value[i].trim()) return false;
  }
  for (let r = 0; r < rows.value.length; r += 1) {
    if (storedRowsEn.value[r].length !== rows.value[r].length) return false;
    for (let c = 0; c < rows.value[r].length; c += 1) {
      if (rows.value[r][c].trim() && !storedRowsEn.value[r][c].trim()) return false;
    }
  }
  return !enNeedsReview.value;
});

const isFlashing = computed(() => {
  const f = bus?.flashingTarget?.value;
  return Boolean(f && f.lang === "zh" && f.kind === "table" && f.id === nodeId.value);
});

watch(
  [boxRef, articleId, nodeId],
  ([el], [prevEl, prevAid, prevId]) => {
    if (prevEl && prevAid && prevId) {
      bus?.registerJumpEl?.(prevAid, "zh", "table", prevId, null);
    }
    if (el && articleId.value && nodeId.value) {
      bus?.registerJumpEl?.(articleId.value, "zh", "table", nodeId.value, el);
    }
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  if (articleId.value && nodeId.value) {
    bus?.registerJumpEl?.(articleId.value, "zh", "table", nodeId.value, null);
  }
});

function jumpToEnTable() {
  if (!nodeId.value) return;
  bus?.onJumpToTarget?.("en", "table", nodeId.value);
}
</script>

<template>
  <NodeViewWrapper :id="`node-${nodeId}`" contenteditable="false">
    <div
      ref="boxRef"
      :class="{ flash: isFlashing }"
      style="
        margin: 14px 0;
        border: 1px solid var(--line-strong);
        border-radius: var(--r-md);
        overflow-x: auto;
        background: var(--paper);
      "
    >
      <div
        class="row"
        style="
          padding: 6px 10px;
          gap: 8px;
          flex-wrap: wrap;
          font-size: 11.5px;
          color: var(--muted);
          background: var(--subtle);
          border-bottom: 1px solid var(--line);
        "
      >
        <span>受保护表格（保持原结构，不参与整段转图）</span>
        <i class="spacer" />
        <template v-if="isSplitLayout">
          <span class="orig-en-badge" :class="hasCompleteEn ? 'is-ok' : 'is-warn'">
            {{
              hasCompleteEn
                ? "英文译文已确认"
                : enNeedsReview
                  ? "源表变更 · 英文待核对"
                  : "英文待补译"
            }}
          </span>
          <button
            type="button"
            class="outline"
            style="height: 24px; font-size: 11.5px; padding: 0 8px"
            aria-label="跳到下方英文表格译文"
            @click="jumpToEnTable"
          >
            去英文版编辑 ↓
          </button>
        </template>
      </div>
      <table style="width: 100%; border-collapse: collapse; font-size: 13px">
        <thead>
          <tr>
            <th
              v-for="(h, i) in headers"
              :key="i"
              style="padding: 8px 10px; text-align: left; border-bottom: 1px solid var(--line-strong); background: var(--subtle)"
            >
              <div>{{ h }}</div>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(r, ri) in rows" :key="ri">
            <td
              v-for="(cell, ci) in r"
              :key="ci"
              style="padding: 8px 10px; border-bottom: 1px solid var(--line)"
            >
              <div>{{ cell }}</div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </NodeViewWrapper>
</template>
