<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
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
const compareMode = ref(false);
const zoomed = ref(false);
const manualCandidate = ref<UploadedAsset | null>(null);
const uploadError = ref("");
const fileInput = ref<HTMLInputElement | null>(null);
const filmstripRef = ref<HTMLElement | null>(null);
const primaryActionBtnRef = ref<HTMLButtonElement | null>(null);
const drawerHeadingRef = ref<HTMLElement | null>(null);
const reviseExpanded = ref(false);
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

const displayImageUrl = computed(() => activeCandidate.value?.url || props.card.imageUrl || "");
const hasAnyImage = computed(() => Boolean(displayImageUrl.value));
const canSideBySideCompare = computed(() => Boolean(activeCandidate.value && props.card.imageUrl));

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

function cardShortLabel(c: CardItem): string {
  return c.isCover ? "封面" : `图 ${String(c.cardNumber).padStart(2, "0")}`;
}

function cardHasPending(c: CardItem): boolean {
  return Boolean(c.latestGeneration?.isPendingAdopt && c.latestGeneration?.asset);
}

function cardIsGenerating(c: CardItem): boolean {
  const st = c.latestGeneration?.status;
  return st === "queued" || st === "running" || suggestStore.getEntry(c.id)?.status === "revising";
}

function cardIsFailed(c: CardItem): boolean {
  return (
    c.state === "failed" ||
    c.latestGeneration?.status === "failed" ||
    suggestStore.getEntry(c.id)?.status === "error"
  );
}

function cardIsAdopted(c: CardItem): boolean {
  return !cardHasPending(c) && !cardIsGenerating(c) && !cardIsFailed(c) && c.state === "adopted" && Boolean(c.imageUrl);
}

function cardThumbUrl(c: CardItem): string | null {
  if (c.id === props.card.id && manualCandidate.value?.url) {
    return manualCandidate.value.url;
  }
  if (cardHasPending(c) && c.latestGeneration?.asset?.url) {
    return c.latestGeneration.asset.url;
  }
  return c.imageUrl || null;
}

function cardStripState(c: CardItem): "pending" | "generating" | "adopted" | "stale" | "failed" | "empty" {
  if (cardIsGenerating(c)) return "generating";
  if (cardHasPending(c) || (c.id === props.card.id && Boolean(manualCandidate.value))) return "pending";
  if (cardIsFailed(c)) return "failed";
  if (c.state === "stale") return "stale";
  if (cardIsAdopted(c)) return "adopted";
  return "empty";
}

const label = computed(() => cardShortLabel(props.card));

const currentIndex = computed(() => props.allCards.findIndex((c) => c.id === props.card.id));
const prevCard = computed(() => (currentIndex.value > 0 ? props.allCards[currentIndex.value - 1] : null));
const nextCard = computed(() =>
  currentIndex.value >= 0 && currentIndex.value < props.allCards.length - 1
    ? props.allCards[currentIndex.value + 1]
    : null,
);

const pendingCards = computed(() =>
  props.allCards.filter((c) => cardHasPending(c) || (c.id === props.card.id && Boolean(manualCandidate.value))),
);

const adoptedCount = computed(() => props.allCards.filter((c) => cardIsAdopted(c)).length);

function findNextPendingCard(cardsList: CardItem[], excludeId: string): CardItem | null {
  if (!cardsList.length) return null;
  const idx = cardsList.findIndex((c) => c.id === excludeId);
  const start = idx >= 0 ? idx + 1 : 0;
  for (let offset = 0; offset < cardsList.length; offset += 1) {
    const candidate = cardsList[(start + offset) % cardsList.length];
    if (candidate.id !== excludeId && cardHasPending(candidate)) {
      return candidate;
    }
  }
  return null;
}

const nextPendingCard = computed(() => findNextPendingCard(props.allCards, props.card.id));

const statusMeta = computed<{ text: string; tone: "pending" | "generating" | "adopted" | "stale" | "failed" | "empty" }>(() => {
  if (isRevising.value) return { text: "调整方案中…", tone: "generating" };
  if (isAiGenerating.value) return { text: "生图中…", tone: "generating" };
  if (activeCandidate.value) return { text: props.card.imageUrl ? "新图待替换" : "新图待采用", tone: "pending" };
  if (suggestError.value || aiGenFailed.value || props.card.state === "failed") return { text: "生成失败", tone: "failed" };
  if (props.card.state === "stale" && props.card.imageUrl) return { text: "提示词已更新", tone: "stale" };
  if (props.card.imageUrl) return { text: "已采用", tone: "adopted" };
  return { text: "待制作", tone: "empty" };
});

const adoptButtonLabel = computed(() => {
  if (saving.value) return "正在采用…";
  if (nextPendingCard.value) {
    return props.card.imageUrl ? "采用并看下一张" : "采用这张图并看下一张";
  }
  return props.card.imageUrl ? "采用并替换旧图" : "采用这张图";
});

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

function computeDefaultReviseExpanded(): boolean {
  if (!aiEnabled.value || !hasAnyImage.value) return false;
  if (isRevising.value || Boolean(suggestError.value) || Boolean(scopeWarning.value)) return true;
  if (feedback.value.trim().length > 0) return true;
  // 有待采用候选时默认折叠修改区，优先检查与采用；已采用/旧图无候选时默认展开方便调整
  return !activeCandidate.value;
}

watch(
  () => props.card.id,
  () => {
    promptDraft.value = props.card.prompt;
    manualCandidate.value = null;
    compareMode.value = false;
    zoomed.value = false;
    uploadError.value = "";
    drawerTab.value = "visual";
    reviseExpanded.value = computeDefaultReviseExpanded();
    void nextTick(() => {
      const activeEl = filmstripRef.value?.querySelector<HTMLElement>(".lb-strip-item.is-active");
      activeEl?.scrollIntoView({ behavior: "smooth", inline: "center", block: "nearest" });
    });
  },
  { immediate: true },
);

watch(
  [isRevising, suggestError, scopeWarning],
  ([revising, err, warn]) => {
    if (revising || err || warn) {
      reviseExpanded.value = true;
    }
  },
);

watch(
  () => Boolean(activeCandidate.value),
  (hasCandidate, prevHasCandidate) => {
    if (hasCandidate && !prevHasCandidate) {
      if (!feedback.value.trim() && !isRevising.value && !suggestError.value && !scopeWarning.value) {
        reviseExpanded.value = false;
      }
    } else if (!hasCandidate && prevHasCandidate && props.card.imageUrl) {
      reviseExpanded.value = true;
    }
  },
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
  () => canSideBySideCompare.value,
  (allowed) => {
    if (!allowed) compareMode.value = false;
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

function toggleZoom() {
  if (!hasAnyImage.value || compareMode.value) return;
  zoomed.value = !zoomed.value;
}

function toggleCompare() {
  if (!canSideBySideCompare.value) return;
  compareMode.value = !compareMode.value;
  if (compareMode.value) zoomed.value = false;
}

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
  compareMode.value = false;
  zoomed.value = false;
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
  reviseExpanded.value = true;
  manualCandidate.value = null;
  compareMode.value = false;
  zoomed.value = false;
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
    compareMode.value = false;
    zoomed.value = false;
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
  if (!target || saving.value) return;
  const currentId = props.card.id;
  const adoptedLabel = label.value;
  saving.value = true;
  try {
    const updated = await api.updateCard(currentId, {
      revision: props.revision,
      adoptAssetId: target.id,
    });
    manualCandidate.value = null;
    compareMode.value = false;
    zoomed.value = false;
    suggestStore.clearNotice(currentId);
    emit("updated", updated);

    const updatedById = new Map(updated.cards.map((c) => [c.id, c]));
    const freshActiveCards = props.allCards.map((c) => updatedById.get(c.id) || c);
    const nextPending = findNextPendingCard(freshActiveCards, currentId);

    if (nextPending) {
      emit("switchCard", nextPending);
      ui.showToast(`${adoptedLabel} 已采用，已切到 ${cardShortLabel(nextPending)}`);
    } else {
      const allConfirmed = freshActiveCards.every(
        (c) => c.state === "adopted" && Boolean(c.imageUrl) && !cardHasPending(c),
      );
      ui.showToast(allConfirmed ? `${adoptedLabel} 已采用 · 本篇配图已全部确认` : `${adoptedLabel} 已采用`);
    }
    void nextTick(() => {
      if (primaryActionBtnRef.value && !primaryActionBtnRef.value.disabled) {
        primaryActionBtnRef.value.focus();
      } else {
        drawerHeadingRef.value?.focus();
      }
    });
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

function isEditableTarget(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  const tag = el.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
}

function isInteractiveTarget(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  return isEditableTarget(el) || Boolean(el.closest("button, a"));
}

function onKeydown(e: KeyboardEvent) {
  if (e.metaKey || e.ctrlKey || e.altKey) return;

  if (e.key === "Escape") {
    e.preventDefault();
    if (zoomed.value) {
      zoomed.value = false;
    } else {
      emit("close");
    }
    return;
  }

  if (isEditableTarget(e.target)) return;

  if (e.key === "ArrowLeft" && prevCard.value) {
    e.preventDefault();
    emit("switchCard", prevCard.value);
    return;
  }
  if (e.key === "ArrowRight" && nextCard.value) {
    e.preventDefault();
    emit("switchCard", nextCard.value);
    return;
  }
  if (e.key === " " && !isInteractiveTarget(e.target) && hasAnyImage.value && !compareMode.value) {
    e.preventDefault();
    toggleZoom();
    return;
  }
  if (
    e.key === "Enter" &&
    !isInteractiveTarget(e.target) &&
    drawerTab.value === "visual" &&
    activeCandidate.value &&
    !saving.value
  ) {
    e.preventDefault();
    void adoptCandidate();
  }
}

onMounted(() => {
  window.addEventListener("paste", onPaste);
  window.addEventListener("keydown", onKeydown);
});

onBeforeUnmount(() => {
  window.removeEventListener("paste", onPaste);
  window.removeEventListener("keydown", onKeydown);
  if (tickTimer !== null) {
    window.clearInterval(tickTimer);
    tickTimer = null;
  }
});
</script>

<template>
  <div class="modal-backdrop is-lightbox" @click.self="emit('close')">
    <div class="modal-panel lightbox-shell" role="dialog" aria-modal="true" aria-label="配图审图与调整">
      <input ref="fileInput" type="file" hidden accept="image/jpeg,image/png" @change="onFileChange" />

      <!-- Top Header Bar -->
      <header class="lb-header">
        <div class="lb-title-group">
          <span class="slot-id">{{ label }}</span>
          <h2 ref="drawerHeadingRef" tabindex="-1">{{ card.isCover ? "公众号头图" : card.name || "正文配图" }}</h2>
          <span class="lb-status-badge" :class="`is-${statusMeta.tone}`">
            <span v-if="statusMeta.tone === 'generating'" class="ai-pulse-dot" />
            <AppIcon v-else-if="statusMeta.tone === 'adopted'" name="done" />
            {{ statusMeta.text }}
          </span>
        </div>

        <div class="lb-header-right">
          <span v-if="pendingCards.length > 0" class="lb-progress-pill is-pending">
            待确认 {{ pendingCards.length }} 张
          </span>
          <span v-else-if="allCards.length > 0" class="lb-progress-pill is-done">
            已采用 {{ adoptedCount }}/{{ allCards.length }}
          </span>
          <span class="lb-kbd-hint" title="键盘快捷键">← → 切图 · Esc 关闭</span>
          <button type="button" class="close" aria-label="关闭" @click="emit('close')">×</button>
        </div>
      </header>

      <!-- Main Two-Column Review Body -->
      <div class="lb-main">
        <!-- Left: Large Studio Image Stage -->
        <section class="lb-canvas" :class="{ 'is-zoomed': zoomed }">
          <!-- Floating Top Toolbar inside Canvas -->
          <div v-if="hasAnyImage || isRevising || isAiGenerating" class="lb-canvas-toolbar">
            <div class="lb-canvas-meta">
              <span v-if="compareMode" class="lb-canvas-tag is-new">左右并排对比</span>
              <span v-else-if="activeCandidate" class="lb-canvas-tag is-new">新生成预览 · 请核对文字与细节</span>
              <span v-else-if="card.imageUrl" class="lb-canvas-tag">当前已采用配图</span>
              <span v-if="activeCandidate?.width && activeCandidate?.height && !compareMode" class="lb-canvas-dim">
                {{ activeCandidate.width }} × {{ activeCandidate.height }}
              </span>
            </div>

            <div class="lb-canvas-tools">
              <button
                v-if="canSideBySideCompare"
                type="button"
                class="lb-tool-btn"
                :class="{ 'is-on': compareMode }"
                @click="toggleCompare"
              >
                {{ compareMode ? "退出对比" : "并排对比旧图" }}
              </button>
              <button
                v-if="hasAnyImage && !compareMode"
                type="button"
                class="lb-tool-btn"
                :class="{ 'is-on': zoomed }"
                @click="toggleZoom"
              >
                <AppIcon name="search" />
                {{ zoomed ? "适应窗口" : "放大查字" }}
              </button>
            </div>
          </div>

          <!-- Live Generation Progress Banner (Floating) -->
          <div v-if="isRevising || isAiGenerating" class="lb-live-progress">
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
                  ? "约 15～35 秒，完成后自动开始生图，可先切去审其他配图。"
                  : "约 25～75 秒，可先切去审其他配图，生成完自动刷新。"
              }}
            </small>
          </div>

          <!-- Stage View A: Side-by-side Old vs New Comparison -->
          <div v-if="compareMode && canSideBySideCompare && activeCandidate" class="lb-compare-grid">
            <figure class="lb-compare-pane">
              <figcaption class="lb-compare-label">当前旧图</figcaption>
              <div class="lb-compare-frame">
                <img :src="card.imageUrl!" alt="当前旧图" />
              </div>
            </figure>
            <figure class="lb-compare-pane is-new">
              <figcaption class="lb-compare-label is-new">新图待采用</figcaption>
              <div class="lb-compare-frame">
                <img :src="activeCandidate.url" alt="新生成配图" />
              </div>
            </figure>
          </div>

          <!-- Stage View B: Single Large Image (Click to Zoom) -->
          <div v-else-if="hasAnyImage" class="lb-viewport" :class="{ 'is-zoomed': zoomed }">
            <img
              :src="displayImageUrl"
              :alt="activeCandidate ? '新生成配图' : '当前配图'"
              class="lb-stage-img"
              :class="{ 'is-zoomed': zoomed }"
              :title="zoomed ? '点击还原适应窗口' : '点击放大核对细节'"
              @click="toggleZoom"
            />
          </div>

          <!-- Stage View C: Empty State -->
          <div v-else class="lb-empty-stage">
            <div class="lb-empty-card">
              <AppIcon name="img" />
              <h3>{{ card.isCover ? "尚未生成公众号头图" : "尚未生成这张配图" }}</h3>
              <p>{{ card.summary || "点击一键生成 AI 配图，或直接上传本地图片 / Ctrl+V 粘贴。" }}</p>
              <div class="lb-empty-actions">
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
                  class="outline"
                  :disabled="uploading"
                  @click="fileInput?.click()"
                >
                  <AppIcon name="up" />
                  {{ uploading ? "上传中…" : "上传本地图片" }}
                </button>
              </div>
            </div>
          </div>
        </section>

        <!-- Right: Seamless Two-Zone Sidebar (Top: AI Revise · Bottom: Commanding Adopt Stage) -->
        <aside class="lb-sidebar">
          <div class="lb-sidebar-top">
            <div class="seg-tabs lb-tabs" role="tablist">
              <button type="button" :class="{ on: drawerTab === 'visual' }" @click="drawerTab = 'visual'">
                审图与改图
              </button>
              <button type="button" :class="{ on: drawerTab === 'advanced' }" @click="drawerTab = 'advanced'">
                提示词与设置
              </button>
            </div>
          </div>

          <!-- TAB 1: Check & Adopt First, Collapsible AI Revision Below -->
          <div v-if="drawerTab === 'visual'" class="lb-sidebar-body lb-review-flow">
            <!-- Inline Errors (always visible at top when present) -->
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

            <!-- Primary Decision Stage (Top: Check & Adopt Immediately Without Scrolling) -->
            <div
              class="lb-decision-card"
              :class="{
                'is-pending': Boolean(activeCandidate),
                'is-stale': !activeCandidate && Boolean(card.imageUrl) && card.state === 'stale',
                'is-adopted': !activeCandidate && Boolean(card.imageUrl) && card.state !== 'stale',
              }"
            >
              <!-- State A: Pending Adopt -->
              <template v-if="activeCandidate">
                <div class="lb-decision-header">
                  <div class="lb-decision-badge">
                    <AppIcon name="done" />
                    <span>{{ card.imageUrl ? "新图待替换" : "新图已就绪" }}</span>
                  </div>
                  <h3 class="lb-decision-headline">
                    {{ card.imageUrl ? "核对新图后一键替换旧图" : "核对文字与构图，无误即可采用" }}
                  </h3>
                  <p class="lb-decision-desc">
                    {{
                      nextPendingCard
                        ? `采用后立即生效，并自动切到 ${cardShortLabel(nextPendingCard)}`
                        : "采用后立即同步到正文排版与手机预览"
                    }}
                  </p>
                </div>

                <button
                  ref="primaryActionBtnRef"
                  type="button"
                  class="primary lb-adopt-hero"
                  :disabled="saving"
                  @click="adoptCandidate"
                >
                  <AppIcon name="done" />
                  <span>{{ adoptButtonLabel }}</span>
                  <kbd v-if="!saving" class="lb-btn-kbd">Enter</kbd>
                </button>

                <div class="lb-secondary-grid">
                  <button
                    v-if="aiImageEnabled"
                    type="button"
                    class="outline lb-sub-btn"
                    :disabled="isBusy"
                    @click="triggerAiGenerate"
                  >
                    <AppIcon name="refresh" />
                    换一张
                  </button>
                  <button
                    v-if="canSideBySideCompare"
                    type="button"
                    class="outline lb-sub-btn"
                    @click="toggleCompare"
                  >
                    {{ compareMode ? "看单图" : "对比旧图" }}
                  </button>
                  <button
                    v-else
                    type="button"
                    class="outline lb-sub-btn"
                    :disabled="uploading"
                    @click="fileInput?.click()"
                  >
                    <AppIcon name="up" />
                    {{ uploading ? "上传中…" : "上传替换" }}
                  </button>
                </div>
              </template>

              <!-- State B: Already Adopted / Stale -->
              <template v-else-if="card.imageUrl">
                <div class="lb-decision-header">
                  <div class="lb-decision-badge" :class="{ 'is-warn': card.state === 'stale' }">
                    <AppIcon :name="card.state === 'stale' ? 'pending' : 'done'" />
                    <span>{{ card.state === "stale" ? "提示词已更新" : "当前已采用" }}</span>
                  </div>
                  <h3 class="lb-decision-headline">
                    {{ card.state === "stale" ? "当前仍在使用旧图" : "这张配图已生效" }}
                  </h3>
                  <p class="lb-decision-desc">
                    {{
                      card.state === "stale"
                        ? "可按新提示词重新绘制，或确认继续保留旧图"
                        : "满意可直接审下一张，想调整可在下方输入修改意见"
                    }}
                  </p>
                </div>

                <button
                  v-if="nextPendingCard"
                  ref="primaryActionBtnRef"
                  type="button"
                  class="primary lb-adopt-hero"
                  @click="emit('switchCard', nextPendingCard)"
                >
                  <span>去看下一张待审图（{{ cardShortLabel(nextPendingCard) }}）</span>
                  <AppIcon name="chevronRight" />
                </button>

                <div class="lb-secondary-grid">
                  <button
                    v-if="aiImageEnabled"
                    :ref="!nextPendingCard ? 'primaryActionBtnRef' : undefined"
                    type="button"
                    class="lb-sub-btn"
                    :class="card.state === 'stale' ? 'primary' : 'outline'"
                    :disabled="isBusy || !promptDraft.trim()"
                    @click="triggerAiGenerate"
                  >
                    <AppIcon name="refresh" />
                    {{ card.state === "stale" ? "按新词重绘" : "换一张" }}
                  </button>
                  <button
                    v-if="card.state === 'stale' && !isBusy"
                    type="button"
                    class="outline lb-sub-btn"
                    :disabled="saving"
                    @click="confirmStale"
                  >
                    保留旧图
                  </button>
                  <button
                    v-else
                    type="button"
                    class="outline lb-sub-btn"
                    :disabled="uploading"
                    @click="fileInput?.click()"
                  >
                    <AppIcon name="up" />
                    {{ uploading ? "上传中…" : "上传替换" }}
                  </button>
                </div>
              </template>

              <!-- State C: Empty -->
              <template v-else>
                <div class="lb-decision-header">
                  <div class="lb-decision-badge is-muted">
                    <AppIcon name="img" />
                    <span>待制作</span>
                  </div>
                  <h3 class="lb-decision-headline">尚未生成这张配图</h3>
                  <p class="lb-decision-desc">点击一键生成，或直接上传本地图片 / Ctrl+V 粘贴</p>
                </div>
                <button
                  v-if="aiImageEnabled"
                  ref="primaryActionBtnRef"
                  type="button"
                  class="primary lb-adopt-hero"
                  :disabled="isBusy || !promptDraft.trim()"
                  @click="triggerAiGenerate"
                >
                  <AppIcon name="ai" />
                  <span>{{ isAiGenerating ? "生成中…" : "AI 生成配图" }}</span>
                </button>
                <button
                  type="button"
                  class="outline lb-sub-btn"
                  style="width: 100%"
                  :disabled="uploading"
                  @click="fileInput?.click()"
                >
                  <AppIcon name="up" />
                  {{ uploading ? "上传中…" : "上传本地图片 / Ctrl+V 粘贴" }}
                </button>
              </template>
            </div>

            <!-- Collapsible AI Revision Section (Collapsed by Default When Reviewing Pending Candidate) -->
            <div v-if="aiEnabled && hasAnyImage" class="lb-revise-panel">
              <button
                type="button"
                class="lb-revise-toggle"
                :aria-expanded="reviseExpanded ? 'true' : 'false'"
                :aria-controls="`revise-panel-${card.id}`"
                @click="reviseExpanded = !reviseExpanded"
              >
                <AppIcon name="edit" />
                <span>不满意？修改图片</span>
                <span v-if="feedback.trim() && !reviseExpanded" class="lb-draft-dot">有草稿</span>
                <i class="spacer" />
                <AppIcon name="chevronDown" class="lb-revise-caret" :class="{ 'is-open': reviseExpanded }" />
              </button>

              <div v-if="reviseExpanded" :id="`revise-panel-${card.id}`" class="lb-revise-body">
                <label class="drawer-section-label" :for="`revise-input-${card.id}`">
                  告诉 AI 怎么改
                </label>
                <textarea
                  :id="`revise-input-${card.id}`"
                  v-model="feedback"
                  class="pop-textarea lb-revise-textarea"
                  :disabled="isRevising"
                  :placeholder="
                    card.isCover
                      ? '例如：换成科技蓝背景 / 加上小机器人互动 / 放大标题'
                      : '例如：修正某个错别字 / 减少图中文字 / 换成四格漫画'
                  "
                />
                <div class="lb-chip-row">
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
                  <button
                    v-if="!card.isCover"
                    type="button"
                    class="chip-btn"
                    :disabled="isRevising"
                    @click="feedback = '精简图中小字，只保留最核心的中文关键词并放大字号'"
                  >
                    字更少更大
                  </button>
                </div>
                <button
                  type="button"
                  class="lb-revise-submit"
                  :class="reviseIsPrimary ? 'primary' : 'outline'"
                  :disabled="isBusy || !feedback.trim()"
                  @click="triggerRevise"
                >
                  <span v-if="isRevising" class="ai-pulse-dot" />
                  <AppIcon v-else name="edit" />
                  {{ isRevising ? "调整中…" : aiImageEnabled ? "按意见改图并重生成" : "按意见更新提示词" }}
                </button>
              </div>
            </div>

            <!-- Context when empty or AI revision disabled -->
            <div v-else class="lb-context-fill">
              <span class="drawer-section-label">配图内容说明</span>
              <p>{{ card.summary || "生成后可直接在左侧核对文字细节，并在上方一键采用。" }}</p>
            </div>
          </div>

          <!-- TAB 2: Prompt, Manual Upload, References & Restore Original Text -->
          <template v-else>
            <div class="lb-sidebar-body">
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
            </div>

            <div v-if="activeCandidate" class="lb-advanced-adopt-bar">
              <button
                type="button"
                class="primary lb-adopt-hero"
                :disabled="saving"
                @click="adoptCandidate"
              >
                <AppIcon name="done" />
                <span>{{ adoptButtonLabel }}</span>
                <kbd v-if="!saving" class="lb-btn-kbd">Enter</kbd>
              </button>
            </div>
          </template>
        </aside>
      </div>

      <!-- Bottom Filmstrip Navigation -->
      <footer v-if="allCards.length > 1" class="lb-filmstrip-bar">
        <button
          type="button"
          class="icon-btn lb-strip-arrow"
          :disabled="!prevCard"
          :title="prevCard ? `上一张：${cardShortLabel(prevCard)}` : '已是第一张'"
          aria-label="上一张"
          @click="prevCard && emit('switchCard', prevCard)"
        >
          <AppIcon name="chevronLeft" />
        </button>

        <div ref="filmstripRef" class="lb-filmstrip-track" role="tablist" aria-label="配图切换列表">
          <button
            v-for="c in allCards"
            :key="c.id"
            type="button"
            class="lb-strip-item"
            :class="[`is-${cardStripState(c)}`, { 'is-active': c.id === card.id }]"
            :aria-selected="c.id === card.id"
            :title="`${cardShortLabel(c)} · ${c.isCover ? '公众号头图' : c.name || '正文配图'}`"
            @click="emit('switchCard', c)"
          >
            <div class="lb-strip-thumb">
              <img v-if="cardThumbUrl(c)" :src="cardThumbUrl(c)!" :alt="cardShortLabel(c)" />
              <AppIcon v-else :name="cardStripState(c) === 'generating' ? 'ai' : 'img'" />
            </div>
            <div class="lb-strip-info">
              <span class="lb-strip-label">{{ cardShortLabel(c) }}</span>
              <span class="lb-strip-state" :class="`is-${cardStripState(c)}`">
                <template v-if="cardStripState(c) === 'pending'">待核对</template>
                <template v-else-if="cardStripState(c) === 'generating'">生图中</template>
                <template v-else-if="cardStripState(c) === 'stale'">待核对变更</template>
                <template v-else-if="cardStripState(c) === 'adopted'">已采用</template>
                <template v-else-if="cardStripState(c) === 'failed'">失败</template>
                <template v-else>待制作</template>
              </span>
            </div>
          </button>
        </div>

        <button
          type="button"
          class="icon-btn lb-strip-arrow"
          :disabled="!nextCard"
          :title="nextCard ? `下一张：${cardShortLabel(nextCard)}` : '已是最后一张'"
          aria-label="下一张"
          @click="nextCard && emit('switchCard', nextCard)"
        >
          <AppIcon name="chevronRight" />
        </button>
      </footer>
    </div>
  </div>
</template>
