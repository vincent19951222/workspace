<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { api, ApiError } from "@/api/client";
import { useUiStore } from "@/stores/ui";
import type { ArticleDetail, RecoveryItem, RecoveryResponse } from "@/types/workbench";

const props = defineProps<{
  articleId: string;
  revision: number;
}>();

const emit = defineEmits<{
  close: [];
  restored: [article: ArticleDetail];
}>();

const ui = useUiStore();
const loading = ref(true);
const restoring = ref(false);
const data = ref<RecoveryResponse | null>(null);
const selectedIdx = ref(0);

const items = computed<RecoveryItem[]>(() => {
  if (!data.value) return [];
  return [data.value.rawInput, ...data.value.snapshots];
});

const currentItem = computed<RecoveryItem | null>(() => items.value[selectedIdx.value] || null);

function formatDate(iso: string): string {
  return new Date(iso).toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function docSnippetLines(doc: Record<string, unknown>): string[] {
  const extract = (n: Record<string, unknown>): string => {
    if (n.type === "text") return String(n.text || "");
    if (n.type === "figureGroupSlot") return "[配图卡槽位]";
    if (n.type === "protectedCodeBlock") return "[代码块]";
    return ((n.content as Record<string, unknown>[]) || []).map(extract).join(" ");
  };
  const blocks = (doc.content as Record<string, unknown>[]) || [];
  return blocks.map(extract).filter((s) => s.trim()).slice(0, 12);
}

async function load() {
  loading.value = true;
  try {
    data.value = await api.getRecovery(props.articleId);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "读取恢复点失败");
    emit("close");
  } finally {
    loading.value = false;
  }
}

async function applyRestore() {
  const target = currentItem.value;
  if (!target) return;
  restoring.value = true;
  try {
    const updated = await api.restoreArticle(
      props.articleId,
      props.revision,
      target.targetType,
      target.targetType === "snapshot" ? target.id : undefined,
    );
    emit("restored", updated);
    ui.showToast(
      target.targetType === "raw_input"
        ? "已恢复至首次导入原稿（恢复前已自动备份）"
        : "已恢复到所选恢复点（恢复前已自动备份）",
    );
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "恢复失败");
  } finally {
    restoring.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="modal-backdrop" @click.self="emit('close')">
    <div class="modal-panel wide" role="dialog" aria-label="恢复稿件">
      <div class="row modal-title-row">
        <h2>恢复稿件</h2>
        <i class="spacer" />
        <button type="button" class="close" aria-label="关闭" @click="emit('close')">×</button>
      </div>
      <p style="margin: 0 0 12px; font-size: 13px; color: var(--muted)">
        团队列表始终只展示一份最新稿。确认恢复前会自动留点备份当前稿件，支持随时撤回，不会自动触发 AI 或改动微信草稿。
      </p>

      <div v-if="loading" style="padding: 24px; text-align: center; color: var(--muted)">正在加载恢复点...</div>
      <div v-else class="rec-grid">
        <div class="rec-list">
          <button
            v-for="(item, idx) in items"
            :key="item.id"
            type="button"
            class="rec-item"
            :class="{ on: idx === selectedIdx }"
            @click="selectedIdx = idx"
          >
            <strong>{{ item.label }}</strong>
            <small style="color: var(--muted)">{{ formatDate(item.createdAt) }} · v{{ item.revision }}</small>
          </button>
        </div>

        <div v-if="currentItem" class="rec-preview">
          <strong style="display: block; margin-bottom: 4px">{{ currentItem.title }}</strong>
          <small style="display: block; color: var(--muted); margin-bottom: 10px">
            {{ currentItem.reason }} · 正文 {{ currentItem.pairCount }} 组 · 配图槽位 {{ currentItem.cardCount }} 个（已采用 {{ currentItem.adoptedCount }} 张）
          </small>
          <div style="font-size: 13px; line-height: 1.65; color: var(--ink-2)">
            <p v-for="(line, li) in docSnippetLines(currentItem.document)" :key="li" style="margin: 0 0 8px">
              {{ line }}
            </p>
          </div>
        </div>
      </div>

      <div class="row">
        <i class="spacer" />
        <button type="button" class="ghost" @click="emit('close')">取消</button>
        <button
          type="button"
          class="primary"
          :disabled="loading || restoring || !currentItem"
          @click="applyRestore"
        >
          {{ restoring ? "正在恢复..." : "恢复到此版本" }}
        </button>
      </div>
    </div>
  </div>
</template>
