<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import AppIcon from "@/components/AppIcon.vue";
import { api, ApiError } from "@/api/client";
import { useUiStore } from "@/stores/ui";
import type { RawInputResponse } from "@/types/workbench";

const props = defineProps<{
  articleId: string;
}>();

const emit = defineEmits<{
  close: [];
}>();

const ui = useUiStore();
const loading = ref(true);
const data = ref<RawInputResponse | null>(null);
const wrapLines = ref(true);

const sourceLabel = computed(() => {
  const item = data.value;
  if (!item) return "";
  if (item.sourceType === "docx") {
    return item.filename ? `Word 文档 · ${item.filename}` : "Word 文档 (.docx)";
  }
  if (item.sourceType === "md") {
    return item.filename ? `Markdown · ${item.filename}` : "粘贴 / Markdown";
  }
  return item.filename ? `纯文本 · ${item.filename}` : "纯文本粘贴";
});

function formatDate(iso: string): string {
  return new Date(iso).toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

async function load() {
  loading.value = true;
  try {
    data.value = await api.getRawInput(props.articleId);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "加载原文失败");
    emit("close");
  } finally {
    loading.value = false;
  }
}

async function copyRawText() {
  const text = data.value?.rawText ?? "";
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    ui.showToast("已复制完整原文");
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    document.body.removeChild(ta);
    ui.showToast("已复制完整原文");
  }
}

function downloadRawText() {
  const item = data.value;
  if (!item) return;
  const baseName = (item.filename || item.title || "article")
    .replace(/\.(md|markdown|txt|docx)$/i, "")
    .replace(/[\\/:*?"<>|]/g, "_")
    .trim() || "article";
  const ext = item.sourceType === "md" ? "md" : "txt";
  const blob = new Blob([item.rawText], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${baseName}-raw.${ext}`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === "Escape") {
    e.stopPropagation();
    emit("close");
  }
}

onMounted(() => {
  void load();
  window.addEventListener("keydown", onKeydown);
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKeydown);
});
</script>

<template>
  <div class="modal-backdrop" @click.self="emit('close')">
    <div class="modal-panel wide raw-input-modal" role="dialog" aria-modal="true" aria-label="查看原文">
      <div class="row modal-title-row">
        <h2>查看原文</h2>
        <i class="spacer" />
        <button type="button" class="close" aria-label="关闭" @click="emit('close')">×</button>
      </div>

      <div v-if="loading" style="padding: 36px; text-align: center; color: var(--muted)">
        正在加载首次导入的原始文本…
      </div>

      <template v-else-if="data">
        <div class="row raw-input-toolbar">
          <div class="row" style="flex-wrap: wrap; gap: 6px">
            <span class="status-badge">{{ sourceLabel }}</span>
            <span class="status-badge gray">{{ formatDate(data.createdAt) }}</span>
            <span class="status-badge gray">
              {{ data.charCount.toLocaleString() }} 字 · {{ data.lineCount.toLocaleString() }} 行
            </span>
          </div>
          <i class="spacer" />
          <div class="row" style="gap: 6px; flex-wrap: wrap">
            <button
              type="button"
              class="outline raw-toolbar-btn"
              :class="{ 'is-active': wrapLines }"
              :title="wrapLines ? '切换为不换行（横向滚动查看原始长行）' : '切换为自动换行'"
              @click="wrapLines = !wrapLines"
            >
              {{ wrapLines ? "自动换行：开" : "自动换行：关" }}
            </button>
            <button type="button" class="outline raw-toolbar-btn" @click="copyRawText">
              <AppIcon name="copy" />
              复制原文
            </button>
            <button type="button" class="outline raw-toolbar-btn" @click="downloadRawText">
              <AppIcon name="download" />
              下载原文
            </button>
          </div>
        </div>

        <div v-if="data.warnings.length" class="raw-input-warnings">
          <strong>导入提示：</strong>
          <ul>
            <li v-for="(w, idx) in data.warnings" :key="idx">{{ w }}</li>
          </ul>
        </div>

        <div class="raw-input-box">
          <pre
            class="raw-input-pre"
            :class="{ 'is-nowrap': !wrapLines }"
          ><code>{{ data.rawText }}</code></pre>
        </div>

        <div class="row" style="margin-top: 14px">
          <small style="color: var(--muted)">
            <template v-if="data.sourceType === 'docx'">
              Word (.docx) 导入时保留的是解析提取后的原始文本内容（只读留底，不受后续编辑与 AI 排版影响）。
            </template>
            <template v-else>
              此处原样展示首次粘贴或导入的原始格式文本（只读留底，不受后续编辑与 AI 排版影响）。
            </template>
          </small>
          <i class="spacer" />
          <button type="button" class="primary" @click="emit('close')">关闭</button>
        </div>
      </template>
    </div>
  </div>
</template>
