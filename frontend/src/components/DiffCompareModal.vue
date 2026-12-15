<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import AppIcon from "@/components/AppIcon.vue";
import { api, ApiError } from "@/api/client";
import { useUiStore } from "@/stores/ui";
import type { ArticleDetail, ArticleDiffResponse, DiffRow } from "@/types/workbench";

const props = defineProps<{
  articleId: string;
  revision: number;
}>();

const emit = defineEmits<{
  close: [];
  restoredGroup: [article: ArticleDetail];
}>();

const ui = useUiStore();
const loading = ref(true);
const restoringId = ref<string | null>(null);
const diffData = ref<ArticleDiffResponse | null>(null);
const filterMode = ref<"all" | "changed" | "converted">("all");

const filteredRows = computed<DiffRow[]>(() => {
  const rows = diffData.value?.rows || [];
  if (filterMode.value === "changed") {
    return rows.filter((r) => r.status !== "unchanged");
  }
  if (filterMode.value === "converted") {
    return rows.filter((r) => r.status === "converted");
  }
  return rows;
});

function statusBadgeLabel(status: DiffRow["status"]): string {
  switch (status) {
    case "polished":
      return "中文润色";
    case "translated":
      return "已补译英文";
    case "converted":
      return "已转为配图";
    case "added":
      return "新增段落";
    case "removed":
      return "已移除";
    default:
      return "保持原样";
  }
}

async function load() {
  loading.value = true;
  try {
    diffData.value = await api.getDiff(props.articleId);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "加载原稿对照失败");
    emit("close");
  } finally {
    loading.value = false;
  }
}

async function restoreGroup(groupId: string) {
  restoringId.value = groupId;
  try {
    const updated = await api.restoreGroup(groupId, props.revision);
    emit("restoredGroup", updated);
    ui.showToast("已将该配图组还原为中英原文");
    await load();
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "还原原文失败");
  } finally {
    restoringId.value = null;
  }
}

onMounted(load);
</script>

<template>
  <div class="modal-backdrop" @click.self="emit('close')">
    <div class="modal-panel wide" style="width: 960px" role="dialog" aria-label="原稿与 AI 排版前后对照">
      <div class="row modal-title-row">
        <h2>原稿与 AI 排版前后对照</h2>
        <i class="spacer" />
        <button type="button" class="close" aria-label="关闭" @click="emit('close')">×</button>
      </div>

      <div v-if="loading" style="padding: 36px; text-align: center; color: var(--muted)">
        正在比对只读首次导入原稿与当前最新稿…
      </div>

      <template v-else-if="diffData">
        <div class="row" style="margin-bottom: 12px; flex-wrap: wrap">
          <span class="status-badge">润色 {{ diffData.stats.polishedCount }} 段中文</span>
          <span class="status-badge">补译 {{ diffData.stats.translatedCount }} 段英文</span>
          <span class="status-badge warn">转图 {{ diffData.stats.convertedParagraphs }} 段 → {{ diffData.stats.bodyCardCount }} 张正文图</span>
          <i class="spacer" />
          <div class="seg-tabs" style="margin: 0; width: 260px">
            <button type="button" :class="{ on: filterMode === 'all' }" @click="filterMode = 'all'">
              全部 ({{ diffData.rows.length }})
            </button>
            <button type="button" :class="{ on: filterMode === 'changed' }" @click="filterMode = 'changed'">
              仅看改动
            </button>
            <button type="button" :class="{ on: filterMode === 'converted' }" @click="filterMode = 'converted'">
              已转配图
            </button>
          </div>
        </div>

        <div
          v-if="diffData.titleDiff.changed || diffData.titleDiff.afterEn"
          style="
            margin-bottom: 12px;
            padding: 10px 12px;
            border-radius: var(--r-sm);
            background: var(--subtle);
            border: 1px solid var(--line);
            font-size: 13px;
          "
        >
          <div class="row">
            <strong>标题对照：</strong>
            <span style="color: var(--muted)">原稿「{{ diffData.titleDiff.before }}」</span>
            <span>→</span>
            <strong>「{{ diffData.titleDiff.after }}」</strong>
            <span v-if="diffData.titleDiff.afterEn" style="color: var(--green)">
              / {{ diffData.titleDiff.afterEn }}
            </span>
          </div>
        </div>

        <div class="diff-table" style="max-height: 60vh; overflow-y: auto">
          <div class="diff-row is-head">
            <div class="diff-cell">首次导入原稿（只读事实依据）</div>
            <div class="diff-cell">AI 排版后成稿（含润色高亮、英文与配图槽位）</div>
          </div>

          <div v-if="!filteredRows.length" style="padding: 28px; text-align: center; color: var(--muted)">
            当前筛选条件下无对应段落。
          </div>

          <div v-for="row in filteredRows" :key="row.id" class="diff-row">
            <!-- Left: Original Read-only Input -->
            <div class="diff-cell">
              <div class="row" style="margin-bottom: 4px">
                <small style="color: var(--muted)">
                  {{ row.kind === "heading" ? "小标题" : row.kind === "code" ? "代码块（受保护）" : "正文段落" }}
                </small>
                <i class="spacer" />
                <span
                  class="status-badge"
                  :class="{
                    warn: row.status === 'converted' || row.status === 'removed',
                    gray: row.status === 'unchanged',
                  }"
                >
                  {{ statusBadgeLabel(row.status) }}
                </span>
              </div>
              <template v-if="row.beforeZh">
                <template v-if="row.status === 'polished'">
                  <template v-for="(op, oi) in row.zhDiffOps" :key="oi">
                    <span v-if="op.op === 'equal'">{{ op.text }}</span>
                    <span v-else-if="op.op === 'delete'" class="diff-del">{{ op.text }}</span>
                  </template>
                </template>
                <span v-else>{{ row.beforeZh }}</span>
              </template>
              <span v-else style="color: var(--muted)">（原稿中无此段）</span>
            </div>

            <!-- Right: Current AI-Processed Output -->
            <div class="diff-cell">
              <div v-if="row.status === 'converted' && row.convertedTo" class="diff-converted-box">
                <div class="row" style="margin-bottom: 6px">
                  <strong style="color: var(--green)">
                    已转为配图：
                    {{
                      row.convertedTo.cards
                        .map((c) => `图 ${String(c.cardNumber).padStart(2, "0")} · ${c.name}`)
                        .join(" / ")
                    }}
                  </strong>
                  <i class="spacer" />
                  <button
                    type="button"
                    class="outline"
                    style="height: 26px; font-size: 12px"
                    :disabled="restoringId === row.convertedTo.groupId"
                    @click="restoreGroup(row.convertedTo.groupId)"
                  >
                    <AppIcon name="undo" />
                    {{ restoringId === row.convertedTo.groupId ? "还原中…" : "改回文字" }}
                  </button>
                </div>
                <div
                  v-for="c in row.convertedTo.cards"
                  :key="c.id"
                  style="font-size: 12px; color: var(--ink-2); margin-top: 2px"
                >
                  • {{ c.summary }}
                </div>
              </div>

              <div v-else-if="row.status === 'removed'" style="color: var(--muted)">
                （该段已在当前稿中删除）
              </div>

              <template v-else>
                <div>
                  <template v-for="(op, oi) in row.zhDiffOps" :key="oi">
                    <span v-if="op.op === 'equal'">{{ op.text }}</span>
                    <span v-else-if="op.op === 'insert'" class="diff-ins">{{ op.text }}</span>
                  </template>
                </div>
                <div v-if="row.afterEn" class="diff-en-box">
                  <span style="font-size: 11px; font-weight: 700; color: var(--green); margin-right: 6px">EN</span>
                  {{ row.afterEn }}
                </div>
              </template>
            </div>
          </div>
        </div>

        <div class="row" style="margin-top: 14px">
          <small style="color: var(--muted)">
            左侧始终读取不可修改的首次导入原稿（raw_input）；随时可在「更多 → 恢复稿件」整篇回退。
          </small>
          <i class="spacer" />
          <button type="button" class="primary" @click="emit('close')">核对完成，返回编辑</button>
        </div>
      </template>
    </div>
  </div>
</template>
