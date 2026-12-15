<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import AppIcon from "@/components/AppIcon.vue";
import { api, ApiError } from "@/api/client";
import { useCardSuggestStore } from "@/stores/cardSuggest";
import { useUiStore } from "@/stores/ui";
import type { ArticleDetail, CardItem, FigureGroup, UploadedAsset } from "@/types/workbench";

const REF_LABELS: Record<string, string> = {
  elder: "老师傅",
  robot: "小机器人",
  sheet: "角色设定图",
};

const props = defineProps<{
  card: CardItem;
  group: FigureGroup | null;
  allCards: CardItem[];
  articleId: string;
  revision: number;
}>();

const emit = defineEmits<{
  close: [];
  updated: [article: ArticleDetail];
  restored: [article: ArticleDetail];
  switchCard: [card: CardItem];
  generateImage: [card: CardItem, promptOverride?: string];
  reviseCard: [card: CardItem, feedback: string];
}>();

const ui = useUiStore();
const suggestStore = useCardSuggestStore();

const drawerTab = ref<"visual" | "advanced">("visual");
const promptDraft = ref(props.card.prompt);
const dragOver = ref(false);
const uploading = ref(false);
const saving = ref(false);
const compareOld = ref(false);
const manualCandidate = ref<UploadedAsset | null>(null);
const uploadError = ref("");
const fileInput = ref<HTMLInputElement | null>(null);
const nowTick = ref(Date.now());
let tickTimer: number | null = null;

const suggestEntry = computed(() => suggestStore.getEntry(props.card.id));

const feedback = computed({
  get: () => suggestEntry.value?.feedback ?? "",
  set: (val: string) => suggestStore.setFeedback(props.card.id, val),
});

const latestGen = computed(() => props.card.latestGeneration || null);
const aiEnabled = computed(() => Boolean(ui.auth.aiConfigured));
const aiImageEnabled = computed(() => Boolean(ui.auth.aiImageConfigured));

const isRevising = computed(() => suggestEntry.value?.status === "revising");
const isAiGenerating = computed(
  () => latestGen.value?.status === "queued" || latestGen.value?.status === "running",
);
const isBusy = computed(() => isRevising.value || isAiGenerating.value || saving.value || uploading.value);

const aiGenFailed = computed(() => latestGen.value?.status === "failed");
const suggestError = computed(() => (suggestEntry.value?.status === "error" ? suggestEntry.value.error : ""));
const scopeWarning = computed(() =>
  suggestEntry.value?.status === "scope_warn" ? suggestEntry.value.changeSummary : "",
);

const activeCandidate = computed<UploadedAsset | null>(() => {
  if (manualCandidate.value) return manualCandidate.value;
  if (latestGen.value?.isPendingAdopt && latestGen.value.asset) {
    return latestGen.value.asset;
  }
  return null;
});

const hasAnyImage = computed(() => Boolean(activeCandidate.value || props.card.imageUrl));

const elapsedSeconds = computed(() => {
  if (isRevising.value && suggestEntry.value?.startedAt) {
    return Math.max(0, Math.floor((nowTick.value - suggestEntry.value.startedAt) / 1000));
  }
  if (isAiGenerating.value && latestGen.value?.createdAt) {
    const started = Date.parse(latestGen.value.createdAt);
    if (!Number.isNaN(started)) {
      return Math.max(0, Math.floor((nowTick.value - started) / 1000));
    }
  }
  return 0;
});

const label = computed(() =>
  props.card.isCover ? "封面" : `图 ${String(props.card.cardNumber).padStart(2, "0")}`,
);

const currentIndex = computed(() => props.allCards.findIndex((c) => c.id === props.card.id));
const prevCard = computed(() => (currentIndex.value > 0 ? props.allCards[currentIndex.value - 1] : null));
const nextCard = computed(() =>
  currentIndex.value >= 0 && currentIndex.value < props.allCards.length - 1
    ? props.allCards[currentIndex.value + 1]
    : null,
);

const reviseIsPrimary = computed(
  () => !activeCandidate.value && Boolean(props.card.imageUrl) && Boolean(feedback.value.trim()),
);

const sourceLines = computed(() => {
  if (!props.group) return [];
  const extract = (node: Record<string, unknown> | undefined): string => {
    if (!node) return "";
    if (node.type === "text") return String(node.text || "");
    return ((node.content as Record<string, unknown>[]) || []).map(extract).join("");
  };
  return props.group.sourceNodes.map((n) => {
    const ch = (n.content as Record<string, unknown>[]) || [];
    return {
      zh: extract(ch.find((c) => c.type === "zhParagraph")),
      en: extract(ch.find((c) => c.type === "enParagraph")),
    };
  });
});

watch(
  () => props.card.id,
  () => {
    promptDraft.value = props.card.prompt;
    manualCandidate.value = null;
    compareOld.value = false;
    uploadError.value = "";
    drawerTab.value = "visual";
  },
  { immediate: true },
);

watch(
  () => props.card.prompt,
  (nextPrompt, prevPrompt) => {
    if (promptDraft.value === prevPrompt || !promptDraft.value.trim()) {
      promptDraft.value = nextPrompt;
    }
  },
);

watch(
  () => isRevising.value || isAiGenerating.value,
  (active) => {
    if (active) {
      nowTick.value = Date.now();
      if (tickTimer === null) {
        tickTimer = window.setInterval(() => {
          nowTick.value = Date.now();
        }, 1000);
      }
    } else if (tickTimer !== null) {
      window.clearInterval(tickTimer);
      tickTimer = null;
    }
  },
  { immediate: true },
);

async function savePromptIfChanged(): Promise<string> {
  const trimmed = promptDraft.value.trim();
  if (!trimmed || trimmed === props.card.prompt) return trimmed;
  saving.value = true;
  try {
    const updated = await api.updateCard(props.card.id, {
      revision: props.revision,
      prompt: trimmed,
    });
    emit("updated", updated);
    ui.showToast("提示词已保存");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "保存提示词失败");
  } finally {
    saving.value = false;
  }
  return trimmed;
}

async function triggerAiGenerate() {
  const trimmed = await savePromptIfChanged();
  if (!trimmed) {
    ui.showToast("请先填写生图提示词");
    drawerTab.value = "advanced";
    return;
  }
  manualCandidate.value = null;
  compareOld.value = false;
  uploadError.value = "";
  drawerTab.value = "visual";
  suggestStore.clearNotice(props.card.id);
  emit("generateImage", props.card, trimmed);
}

function triggerRevise() {
  if (!feedback.value.trim()) {
    ui.showToast("请先说说想怎么改");
    return;
  }
  manualCandidate.value = null;
  compareOld.value = false;
  drawerTab.value = "visual";
  emit("reviseCard", props.card, feedback.value.trim());
}

async function copyPrompt() {
  try {
    await navigator.clipboard.writeText(promptDraft.value);
    ui.showToast("提示词已复制");
  } catch {
    ui.showToast("请手动全选复制");
  }
}

async function handleFile(file: File | undefined | null) {
  if (!file) return;
  uploadError.value = "";
  uploading.value = true;
  try {
    manualCandidate.value = await api.uploadCardAsset(props.card.id, file);
    compareOld.value = false;
    drawerTab.value = "visual";
    ui.showToast("图片已上传，确认后点击采用");
  } catch (e) {
    uploadError.value = e instanceof ApiError ? e.message : "图片校验失败，请重选 JPG 或 PNG";
  } finally {
    uploading.value = false;
  }
}

function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement;
  const f = input.files?.[0];
  input.value = "";
  handleFile(f);
}

function onDrop(e: DragEvent) {
  dragOver.value = false;
  handleFile(e.dataTransfer?.files?.[0]);
}

function onPaste(e: ClipboardEvent) {
  const file = e.clipboardData?.files?.[0];
  if (file) {
    e.preventDefault();
    handleFile(file);
  }
}

async function adoptCandidate() {
  const target = activeCandidate.value;
  if (!target) return;
  saving.value = true;
  try {
    const updated = await api.updateCard(props.card.id, {
      revision: props.revision,
      adoptAssetId: target.id,
    });
    manualCandidate.value = null;
    compareOld.value = false;
    suggestStore.clearNotice(props.card.id);
    emit("updated", updated);
    ui.showToast(`${label.value} 已采用`);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "采用图片失败");
  } finally {
    saving.value = false;
  }
}

async function confirmStale() {
  saving.value = true;
  try {
    const updated = await api.updateCard(props.card.id, {
      revision: props.revision,
      confirmStaleImage: true,
    });
    emit("updated", updated);
    ui.showToast("已保留当前旧图");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "操作失败");
  } finally {
    saving.value = false;
  }
}

async function restoreGroupText() {
  if (!props.group) return;
  saving.value = true;
  try {
    const updated = await api.restoreGroup(props.group.id, props.revision);
    emit("restored", updated);
    ui.showToast("已撤回配图并恢复原文");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "恢复原文失败");
  } finally {
    saving.value = false;
  }
}

onMounted(() => {
  window.addEventListener("paste", onPaste);
});

onBeforeUnmount(() => {
  window.removeEventListener("paste", onPaste);
  if (tickTimer !== null) {
    window.clearInterval(tickTimer);
    tickTimer = null;
  }
});
</script>

<template>
  <div class="modal-backdrop is-drawer" @click.self="emit('close')">
    <div class="modal-panel drawer-shell" role="dialog" aria-label="配图调整">
      <input ref="fileInput" type="file" hidden accept="image/jpeg,image/png" @change="onFileChange" />

      <!-- Sticky Top Header + Clean 2-Tab Switch -->
      <div class="drawer-sticky-top">
        <div class="drawer-head">
          <div class="drawer-title">
            <span class="slot-id">{{ label }}</span>
            <h2>{{ card.isCover ? "公众号头图" : card.name || "正文配图" }}</h2>
          </div>
          <div class="drawer-nav">
            <button
              type="button"
              class="icon-btn"
              :disabled="!prevCard"
              :title="prevCard ? `上一张：${prevCard.isCover ? '封面' : '图 ' + String(prevCard.cardNumber).padStart(2, '0')}` : '已是第一张'"
              aria-label="上一张"
              @click="prevCard && emit('switchCard', prevCard)"
            >
              <AppIcon name="chevronLeft" />
            </button>
            <button
              type="button"
              class="icon-btn"
              :disabled="!nextCard"
              :title="nextCard ? `下一张：${nextCard.isCover ? '封面' : '图 ' + String(nextCard.cardNumber).padStart(2, '0')}` : '已是最后一张'"
              aria-label="下一张"
              @click="nextCard && emit('switchCard', nextCard)"
            >
              <AppIcon name="chevronRight" />
            </button>
            <button type="button" class="close" aria-label="关闭" @click="emit('close')">×</button>
          </div>
        </div>

        <div class="seg-tabs drawer-tabs" role="tablist">
          <button type="button" :class="{ on: drawerTab === 'visual' }" @click="drawerTab = 'visual'">
            配图
          </button>
          <button type="button" :class="{ on: drawerTab === 'advanced' }" @click="drawerTab = 'advanced'">
            提示词与设置
          </button>
        </div>
      </div>

      <!-- Scrollable Drawer Body -->
      <div class="drawer-body">
        <!-- TAB 1: Visual First (Adapts cleanly to Empty / Generating / Candidate / Adopted) -->
        <template v-if="drawerTab === 'visual'">
          <!-- Live Progress Banner -->
          <div v-if="isRevising || isAiGenerating" class="drawer-progress">
            <div class="row" style="margin-bottom: 6px">
              <span class="ai-pulse-dot" style="color: var(--green)" />
              <strong>
                {{
                  isRevising
                    ? "1/2 正在按意见调整方案…"
                    : suggestEntry?.changeSummary
                      ? "2/2 正在生成新图…"
                      : "正在生成配图…"
                }}
              </strong>
              <i class="spacer" />
              <span class="ai-gen-timer">{{ elapsedSeconds }}s</span>
            </div>
            <div class="ai-gen-bar-track">
              <div class="ai-gen-bar-indeterminate" />
            </div>
            <small>
              {{
                isRevising
                  ? "约 15～35 秒，完成后会自动开始生图。可先关闭抽屉继续编辑。"
                  : "约 25～75 秒，可先关闭抽屉稍后回来确认。"
              }}
            </small>
          </div>

          <!-- State A: Pending Candidate Image -->
          <div v-if="activeCandidate" class="drawer-stage is-candidate">
            <div class="drawer-stage-bar">
              <span class="drawer-pill is-new">{{ compareOld ? "当前旧图" : "新图待采用" }}</span>
              <i class="spacer" />
              <button
                v-if="card.imageUrl"
                type="button"
                class="ghost"
                style="height: 26px; font-size: 12px"
                @click="compareOld = !compareOld"
              >
                {{ compareOld ? "看新图" : "对比旧图" }}
              </button>
            </div>
            <img
              :src="compareOld && card.imageUrl ? card.imageUrl : activeCandidate.url"
              :alt="compareOld ? '当前旧图' : '新生成配图'"
              class="drawer-img"
            />
            <div class="row drawer-stage-actions">
              <button
                v-if="aiImageEnabled"
                type="button"
                class="outline"
                :disabled="isBusy"
                @click="triggerAiGenerate"
              >
                <AppIcon name="refresh" />
                换一张
              </button>
              <i class="spacer" />
              <button type="button" class="primary" :disabled="saving" @click="adoptCandidate">
                {{ saving ? "应用中…" : card.imageUrl ? "采用并替换" : "采用这张图" }}
              </button>
            </div>
          </div>

          <!-- State B: Adopted Image -->
          <div v-else-if="card.imageUrl" class="drawer-stage">
            <img :src="card.imageUrl" alt="当前配图" class="drawer-img" />
            <div class="row drawer-stage-actions">
              <span v-if="card.state === 'stale' && !isBusy" style="font-size: 12.5px; color: var(--warn)">
                提示词已更新
              </span>
              <span v-else style="font-size: 12.5px; color: var(--muted)">已采用</span>
              <i class="spacer" />
              <button
                v-if="card.state === 'stale' && !isBusy"
                type="button"
                class="ghost"
                :disabled="saving"
                @click="confirmStale"
              >
                保留旧图
              </button>
              <button
                v-if="aiImageEnabled"
                type="button"
                class="outline"
                :disabled="isBusy || !promptDraft.trim()"
                @click="triggerAiGenerate"
              >
                <AppIcon name="refresh" />
                {{ card.state === "stale" ? "按新提示词生图" : "换一张" }}
              </button>
            </div>
          </div>

          <!-- State C: Empty (Not Generated Yet — Focused & Minimal!) -->
          <div v-else class="drawer-empty">
            <AppIcon name="img" />
            <p>{{ card.summary || "尚未生成配图" }}</p>
            <button
              v-if="aiImageEnabled"
              type="button"
              class="primary big"
              :disabled="isBusy || !promptDraft.trim()"
              @click="triggerAiGenerate"
            >
              <AppIcon name="ai" />
              {{ isAiGenerating ? "生成中…" : "AI 生成配图" }}
            </button>
            <button
              type="button"
              class="link"
              style="font-size: 12.5px"
              :disabled="uploading"
              @click="fileInput?.click()"
            >
              {{ uploading ? "上传中…" : "或上传本地图片 / Ctrl+V 粘贴" }}
            </button>
          </div>

          <!-- Inline Errors -->
          <div v-if="uploadError" class="pop-status is-error" role="alert">{{ uploadError }}</div>
          <div v-if="suggestError" class="pop-status is-error" role="alert">
            <div class="row" style="align-items: flex-start">
              <span style="flex: 1; word-break: break-word">{{ suggestError }}</span>
              <button type="button" class="outline" :disabled="isBusy" @click="triggerRevise">重试</button>
            </div>
          </div>
          <div v-else-if="scopeWarning" class="pop-status is-warn">
            <strong>未自动改图：</strong>{{ scopeWarning }}
          </div>
          <div v-else-if="aiGenFailed && latestGen && !isAiGenerating" class="pop-status is-error" role="alert">
            <div class="row" style="align-items: flex-start">
              <span style="flex: 1; word-break: break-word">
                {{ latestGen.errorMessage || "AI 生图失败，可重试或上传本地图片。" }}
              </span>
              <button
                v-if="aiImageEnabled"
                type="button"
                class="outline"
                :disabled="isBusy"
                @click="triggerAiGenerate"
              >
                重试
              </button>
            </div>
          </div>

          <!-- One-Line AI Revision: ONLY show once there is an image to revise! -->
          <div v-if="aiEnabled && hasAnyImage" class="drawer-revise">
            <label class="drawer-section-label" :for="`revise-input-${card.id}`">
              不满意？告诉 AI 怎么改
            </label>
            <textarea
              :id="`revise-input-${card.id}`"
              v-model="feedback"
              class="pop-textarea"
              style="min-height: 68px; margin: 6px 0 8px"
              :disabled="isRevising"
              :placeholder="
                card.isCover
                  ? '例如：换成科技蓝背景 / 加上小机器人互动 / 放大标题'
                  : '例如：减少图中文字 / 换成四格漫画 / 背景换成清爽医疗蓝'
              "
            />
            <div class="row" style="flex-wrap: wrap">
              <button
                type="button"
                class="chip-btn"
                :disabled="isRevising"
                @click="
                  feedback = card.isCover
                    ? '背景换成更丰富的科技蓝与暖橙对比，突出双 IP 互动'
                    : '减少文字，增加 IP 插画场景占比并换更丰富的主题色'
                "
              >
                画面更丰富
              </button>
              <button
                v-if="!card.isCover"
                type="button"
                class="chip-btn"
                :disabled="isRevising"
                @click="feedback = '换成四格漫画，把文字放进对话气泡'"
              >
                换成漫画
              </button>
              <i class="spacer" />
              <button
                type="button"
                :class="reviseIsPrimary ? 'primary' : 'outline'"
                :disabled="isBusy || !feedback.trim()"
                @click="triggerRevise"
              >
                <span v-if="isRevising" class="ai-pulse-dot" />
                <AppIcon v-else name="edit" />
                {{ isRevising ? "调整中…" : aiImageEnabled ? "改图并重生成" : "更新提示词" }}
              </button>
            </div>
          </div>
        </template>

        <!-- TAB 2: Prompt, Manual Upload, References & Restore Original Text -->
        <template v-else>
          <div class="drawer-block">
            <div class="row" style="margin-bottom: 6px">
              <strong class="drawer-section-label">生图提示词</strong>
              <i class="spacer" />
              <button type="button" class="ghost" style="height: 26px; font-size: 12px" @click="copyPrompt">
                <AppIcon name="copy" />
                复制
              </button>
            </div>
            <textarea
              v-model="promptDraft"
              class="pop-textarea"
              style="min-height: 180px; margin: 0 0 10px; font-size: 12.5px"
              @blur="savePromptIfChanged"
            />
            <div v-if="aiImageEnabled" class="row">
              <i class="spacer" />
              <button
                type="button"
                class="primary"
                :disabled="isBusy || !promptDraft.trim()"
                @click="triggerAiGenerate"
              >
                <AppIcon name="ai" />
                按此提示词生图
              </button>
            </div>
          </div>

          <div class="drawer-block">
            <strong class="drawer-section-label" style="margin-bottom: 8px">手动上传或粘贴图片</strong>
            <button
              type="button"
              class="upload-zone"
              style="padding: 16px 12px"
              :class="{ 'drag-over': dragOver }"
              :disabled="uploading"
              @click="fileInput?.click()"
              @dragover.prevent="dragOver = true"
              @dragleave="dragOver = false"
              @drop.prevent="onDrop"
            >
              <AppIcon name="up" />
              <span>{{ uploading ? "上传中…" : "点击 / 拖入 JPG 或 PNG，或直接 Ctrl+V 粘贴" }}</span>
            </button>
            <p v-if="uploadError" style="color: var(--err); font-size: 12.5px; margin: 6px 0 0">{{ uploadError }}</p>

            <div v-if="card.refIds.length" style="margin-top: 12px">
              <small style="color: var(--muted); display: block; margin-bottom: 6px">
                外部生图参考素材（点击下载）：
              </small>
              <div class="ref-strip">
                <a
                  v-for="(refId, idx) in card.refIds"
                  :key="refId"
                  class="ref-chip"
                  :href="`/api/assets/ip/${refId}?download=1`"
                  download
                >
                  <img :src="`/api/assets/ip/${refId}`" :alt="REF_LABELS[refId] || refId" />
                  <span>图{{ idx + 1 }} · {{ REF_LABELS[refId] || refId }}</span>
                  <AppIcon name="download" />
                </a>
              </div>
            </div>
          </div>

          <div v-if="!card.isCover && group" class="drawer-block">
            <strong class="drawer-section-label" style="margin-bottom: 8px">被替换原文</strong>
            <div class="drawer-source-box">
              <div v-for="(line, idx) in sourceLines" :key="idx" style="margin-bottom: 8px">
                <div>{{ line.zh }}</div>
                <div v-if="line.en" style="color: var(--muted); font-size: 12px; margin-top: 2px">{{ line.en }}</div>
              </div>
            </div>
            <button type="button" class="outline" :disabled="isBusy" @click="restoreGroupText">
              <AppIcon name="undo" />
              {{ group.cardIds.length > 1 ? "撤回本组配图，恢复原文" : "不要这张图，恢复文字" }}
            </button>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>
