<script setup lang="ts">
import { computed, inject, onBeforeUnmount, ref, watch } from "vue";
import { NodeViewWrapper, type NodeViewProps } from "@tiptap/vue-3";
import AppIcon from "@/components/AppIcon.vue";
import type { WorkbenchEditorBus } from "@/components/FigureGroupNodeView.vue";
import type { OriginalImageEnPolicy } from "@/types/workbench";

const props = defineProps<NodeViewProps>();
const bus = inject<WorkbenchEditorBus>("workbenchBus");
const boxRef = ref<HTMLElement | null>(null);
const fileInput = ref<HTMLInputElement | null>(null);

const nodeId = computed(() => String(props.node.attrs.id || ""));
const articleId = computed(() => bus?.article.value?.id || "");
const assetId = computed(() => props.node.attrs.assetId as string | null);
const enAssetId = computed(() => props.node.attrs.enAssetId as string | null);
const enPolicy = computed<OriginalImageEnPolicy>(() => {
  const raw = String(props.node.attrs.enPolicy || "pending");
  if (raw === "en_screenshot" || raw === "neutral_reuse" || raw === "en_steps") return raw;
  return "pending";
});
const isSplitLayout = computed(() => bus?.article.value?.readingLayout === "zh_then_en");
const src = computed(() => String(props.node.attrs.src || ""));
const captionZh = computed(() => String(props.node.attrs.captionZh || props.node.attrs.alt || ""));
const captionEn = computed(() => String(props.node.attrs.captionEn || ""));
const caption = computed(() => {
  if (isSplitLayout.value) return captionZh.value;
  return captionZh.value && captionEn.value ? `${captionZh.value} // ${captionEn.value}` : captionZh.value || captionEn.value;
});

const enResolved = computed(() => {
  if (!assetId.value) return false;
  if (captionZh.value.trim() && !captionEn.value.trim()) return false;
  if (enPolicy.value === "en_screenshot") return Boolean(enAssetId.value);
  if (enPolicy.value === "neutral_reuse") return true;
  if (enPolicy.value === "en_steps") return Boolean(String(props.node.attrs.enSteps || "").trim());
  return false;
});

const enStatusLabel = computed(() => {
  if (enPolicy.value === "en_screenshot" && enAssetId.value) return "英文已配截图";
  if (enPolicy.value === "neutral_reuse" && assetId.value) return "英文已确认中立复用";
  if (enPolicy.value === "en_steps" && String(props.node.attrs.enSteps || "").trim()) return "英文已配步骤";
  return "英文待处置";
});

const isFlashing = computed(() => {
  const f = bus?.flashingTarget?.value;
  return Boolean(f && f.lang === "zh" && f.kind === "orig" && f.id === nodeId.value);
});

watch(
  [boxRef, articleId, nodeId],
  ([el], [prevEl, prevAid, prevId]) => {
    if (prevEl && prevAid && prevId) {
      bus?.registerJumpEl?.(prevAid, "zh", "orig", prevId, null);
    }
    if (el && articleId.value && nodeId.value) {
      bus?.registerJumpEl?.(articleId.value, "zh", "orig", nodeId.value, el);
    }
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  if (articleId.value && nodeId.value) {
    bus?.registerJumpEl?.(articleId.value, "zh", "orig", nodeId.value, null);
  }
});

function pickFile() {
  fileInput.value?.click();
}

function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement;
  const f = input.files?.[0];
  input.value = "";
  if (f && nodeId.value) {
    bus?.onUploadOriginalImage(nodeId.value, f, "zh");
  }
}

function jumpToEnOrig() {
  if (!nodeId.value) return;
  bus?.onJumpToTarget?.("en", "orig", nodeId.value);
}
</script>

<template>
  <NodeViewWrapper :id="`orig-img-${nodeId}`" class="tt-orig-image" contenteditable="false">
    <div
      ref="boxRef"
      :class="{ flash: isFlashing }"
      style="
        margin: 14px 0;
        padding: 12px;
        border: 1px solid var(--line-strong);
        border-radius: var(--r-md);
        background: var(--subtle);
      "
    >
      <div v-if="assetId" style="text-align: center">
        <img
          :src="`/api/assets/${assetId}?variant=compressed`"
          :alt="caption"
          style="max-width: 100%; max-height: 260px; border-radius: 6px; display: block; margin: 0 auto"
        />
        <div class="row" style="margin-top: 8px; gap: 8px; flex-wrap: wrap; justify-content: space-between">
          <small style="color: var(--muted)">{{ caption || "原稿受保护图片（不交模型重画）" }}</small>
          <div class="row" style="gap: 6px">
            <template v-if="isSplitLayout">
              <span class="orig-en-badge" :class="enResolved ? 'is-ok' : 'is-warn'">
                {{ enStatusLabel }}
              </span>
              <button
                type="button"
                class="outline"
                style="height: 28px; font-size: 12px"
                aria-label="跳到下方英文原图处置"
                @click="jumpToEnOrig"
              >
                去英文版处置 ↓
              </button>
            </template>
            <button type="button" class="outline" style="height: 28px; font-size: 12px" @click="pickFile">
              替换原图
            </button>
          </div>
        </div>
      </div>
      <div v-else class="row" style="justify-content: space-between; gap: 8px; flex-wrap: wrap">
        <div>
          <strong style="color: var(--warn)">原稿图片缺失：{{ src }}</strong>
          <div style="font-size: 12.5px; color: var(--muted)">请原位补传本地 JPG/PNG 图片后即可参与预览与推稿</div>
        </div>
        <button type="button" class="primary" @click="pickFile">
          <AppIcon name="up" />
          原位补图
        </button>
      </div>

      <input ref="fileInput" type="file" hidden accept="image/jpeg,image/png" @change="onFileChange" />
    </div>
  </NodeViewWrapper>
</template>
