<script setup lang="ts">
import { computed, inject, ref } from "vue";
import { NodeViewWrapper, type NodeViewProps } from "@tiptap/vue-3";
import AppIcon from "@/components/AppIcon.vue";
import type { WorkbenchEditorBus } from "@/components/FigureGroupNodeView.vue";

const props = defineProps<NodeViewProps>();
const bus = inject<WorkbenchEditorBus>("workbenchBus");
const fileInput = ref<HTMLInputElement | null>(null);

const nodeId = computed(() => String(props.node.attrs.id || ""));
const assetId = computed(() => props.node.attrs.assetId as string | null);
const src = computed(() => String(props.node.attrs.src || ""));
const caption = computed(() => {
  const zh = String(props.node.attrs.captionZh || props.node.attrs.alt || "");
  const en = String(props.node.attrs.captionEn || "");
  return zh && en ? `${zh} // ${en}` : zh || en;
});

function pickFile() {
  fileInput.value?.click();
}

function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement;
  const f = input.files?.[0];
  input.value = "";
  if (f && nodeId.value) {
    bus?.onUploadOriginalImage(nodeId.value, f);
  }
}
</script>

<template>
  <NodeViewWrapper class="tt-orig-image" contenteditable="false">
    <div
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
        <div class="row" style="margin-top: 8px; justify-content: space-between">
          <small style="color: var(--muted)">{{ caption || "原稿受保护图片（不交模型重画）" }}</small>
          <button type="button" class="outline" @click="pickFile">替换原图</button>
        </div>
      </div>
      <div v-else class="row" style="justify-content: space-between">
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
