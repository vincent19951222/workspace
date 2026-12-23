<script setup lang="ts">
import { computed, inject, onBeforeUnmount, ref, watch } from "vue";
import AppIcon from "@/components/AppIcon.vue";
import type { WorkbenchEditorBus } from "@/components/FigureGroupNodeView.vue";
import { useCardSuggestStore } from "@/stores/cardSuggest";
import { useUiStore } from "@/stores/ui";
import type { CardItem, CardVariantItem, SplitImageLanguage } from "@/types/workbench";

const props = defineProps<{
  card: CardItem;
  language: SplitImageLanguage;
  articleId: string;
  locked?: boolean;
}>();

const bus = inject<WorkbenchEditorBus>("workbenchBus");
const ui = useUiStore();
const suggestStore = useCardSuggestStore();
const rootEl = ref<HTMLElement | null>(null);

const otherLang = computed<SplitImageLanguage>(() => (props.language === "zh" ? "en" : "zh"));
const langLabel = computed(() => (props.language === "zh" ? "中文图" : "英文图"));

watch(
  [rootEl, () => props.articleId, () => props.language, () => props.card.id],
  ([el], [prevEl, prevAid, prevLang, prevCid]) => {
    if (prevEl && prevAid && prevLang && prevCid) {
      bus?.registerJumpEl?.(prevAid, prevLang, "card", prevCid, null);
    }
    if (el && props.articleId && props.card.id) {
      bus?.registerJumpEl?.(props.articleId, props.language, "card", props.card.id, el);
    }
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  if (props.articleId && props.card.id) {
    bus?.registerJumpEl?.(props.articleId, props.language, "card", props.card.id, null);
  }
});

const variant = computed<CardVariantItem | null>(() => props.card.variants?.[props.language] || null);
const latestGen = computed(() => variant.value?.latestGeneration || null);
const suggestEntry = computed(() => suggestStore.getEntry(props.card.id, props.language));

const jobCardMeta = computed(() => {
  const js = bus?.jobStatus.value;
  if (!js || js.invalidated) return null;
  if (js.status !== "queued" && js.status !== "running" && js.status !== "partial_failed") return null;
  return js.cards?.[props.card.id] || null;
});

const isJobActive = computed(() => {
  const js = bus?.jobStatus.value;
  return Boolean(js && !js.invalidated && (js.status === "queued" || js.status === "running"));
});

const isPromptQueued = computed(() =>
  Boolean(isJobActive.value && jobCardMeta.value?.status === "pending" && !jobCardMeta.value?.startedAt),
);

const isPromptWriting = computed(() =>
  Boolean(isJobActive.value && jobCardMeta.value?.status === "pending" && jobCardMeta.value?.startedAt),
);

const isTrackPromptReady = computed(
  () =>
    props.card.splitPromptStatus?.status === "ready" ||
    Boolean(variant.value?.prompt?.trim() && !props.card.splitPromptStatus?.needsRepair),
);

const isPromptFailed = computed(
  () => jobCardMeta.value?.status === "failed" && !isTrackPromptReady.value,
);

const isSuggestRevising = computed(() => suggestEntry.value?.status === "revising");
const isSuggestError = computed(() => suggestEntry.value?.status === "error");

const isImageGenerating = computed(() => {
  const st = latestGen.value?.status;
  return st === "queued" || st === "running";
});

const hasPendingCandidate = computed(() => Boolean(latestGen.value?.isPendingAdopt && latestGen.value?.asset));
const isImageGenFailed = computed(() => latestGen.value?.status === "failed" || variant.value?.state === "failed");
const isStale = computed(() => variant.value?.state === "stale");

const isPromptBusy = computed(() => isPromptQueued.value || isPromptWriting.value);
const isGeneratingState = computed(() => isPromptBusy.value || isSuggestRevising.value || isImageGenerating.value);
const isErrorState = computed(() => isPromptFailed.value || isImageGenFailed.value || isSuggestError.value);

const isReady = computed(
  () =>
    !isGeneratingState.value &&
    !hasPendingCandidate.value &&
    !isErrorState.value &&
    !isStale.value &&
    variant.value?.state === "adopted" &&
    Boolean(variant.value?.imageUrl),
);

const previewThumb = computed<string | null>(() => {
  if (hasPendingCandidate.value && latestGen.value?.asset?.url) {
    return latestGen.value.asset.url;
  }
  return variant.value?.imageUrl || null;
});

const statusText = computed(() => {
  if (isPromptWriting.value) return "写提示词中";
  if (isPromptQueued.value) return "等待写提示词";
  if (isSuggestRevising.value) return "改图中";
  if (isImageGenerating.value) return "生图中";
  if (hasPendingCandidate.value) return "新图待采用";
  if (isPromptFailed.value) return "提示词失败";
  if (isSuggestError.value) return "改图失败";
  if (isImageGenFailed.value) return "生图失败";
  if (isStale.value) return "待核对变更";
  if (isReady.value) return "已采用";
  if (props.card.splitPromptStatus?.needsRepair) return "提示词待修复";
  return variant.value?.prompt?.trim() ? "待制作" : "待准备提示词";
});

const summaryText = computed(() => {
  if (isPromptWriting.value) return "正在撰写双单语构图与提示词…";
  if (isPromptQueued.value) return "等待后台工作线程撰写提示词…";
  if (isSuggestRevising.value) return `正在调整${langLabel.value}方案，完成后自动重绘…`;
  if (isImageGenerating.value) return `正在生成${langLabel.value}，完成后可核对采用…`;
  if (hasPendingCandidate.value) return `新${langLabel.value}已就绪，点击核对并采用。`;
  if (isPromptFailed.value) return jobCardMeta.value?.error || "分图提示词生成失败，点击重试。";
  if (isSuggestError.value) return suggestEntry.value?.error || "改图失败，点击查看或重试。";
  if (isImageGenFailed.value) return latestGen.value?.errorMessage || "生图失败，点击查看或重试。";
  if (isStale.value) return "提示词或共享设计已更新，请核对旧图或重新生图。";
  if (props.card.splitPromptStatus?.needsRepair) {
    return props.card.splitPromptStatus.reason || "共享设计已变更，请先修复分图提示词。";
  }
  if (variant.value?.prompt?.trim()) {
    return `${langLabel.value}提示词已就绪，可直接一键生图或上传。`;
  }
  return `尚未制作${langLabel.value}，可打开抽屉制作或上传。`;
});

const isFlashing = computed(() => {
  const f = bus?.flashingTarget?.value;
  return Boolean(f && f.kind === "card" && f.id === props.card.id && f.lang === props.language);
});

const isOpen = computed(
  () => bus?.activeCardId.value === props.card.id && bus?.activeCardLanguage?.value === props.language,
);

const canQuickGenerate = computed(
  () =>
    !props.locked &&
    ui.auth.aiImageConfigured &&
    Boolean(variant.value?.prompt?.trim()) &&
    !props.card.splitPromptStatus?.needsRepair &&
    !isGeneratingState.value,
);

function handleOpenDrawer() {
  if (props.locked || isPromptBusy.value) return;
  bus?.onOpenDraw(props.card, props.language);
}

function handleQuickGenerate(e: MouseEvent) {
  e.stopPropagation();
  if (!canQuickGenerate.value) return;
  bus?.onGenerateCardImage?.(props.card, props.language);
}

function handleJumpOther(e: MouseEvent) {
  e.stopPropagation();
  bus?.onJumpToTarget?.(otherLang.value, "card", props.card.id);
}
</script>

<template>
  <div
    ref="rootEl"
    :id="`card-slot-${language}-${card.id}`"
    :data-card-id="card.id"
    :data-card-lang="language"
    class="figure-card is-single-track"
    :class="{
      'is-generating': isGeneratingState,
      'is-ready': isReady,
      'is-pending-adopt': hasPendingCandidate,
      'is-fail': isErrorState,
      'is-stale': isStale,
      'is-pending': !isReady && !isGeneratingState && !hasPendingCandidate && !isErrorState && !isStale,
      'is-open': isOpen,
      flash: isFlashing,
    }"
    tabindex="0"
    role="button"
    :aria-label="`图 ${String(card.cardNumber).padStart(2, '0')} ${card.name || '正文配图'}（${langLabel}），${statusText}`"
    @click.stop="handleOpenDrawer"
    @keydown.enter.self.prevent="handleOpenDrawer"
    @keydown.space.self.prevent="handleOpenDrawer"
  >
    <div class="slot-artwork">
      <img v-if="previewThumb" :src="previewThumb" :alt="`${card.name || '正文配图'}（${langLabel}）`" />
      <AppIcon v-else :name="isGeneratingState ? 'ai' : 'img'" />
    </div>
    <div class="slot-body">
      <div class="slot-head">
        <span class="slot-id">图 {{ String(card.cardNumber).padStart(2, "0") }}</span>
        <span class="slot-lang-chip" :class="`is-${language}`">{{ language === "zh" ? "中文" : "EN" }}</span>
        <strong class="slot-title">{{ card.name || "正文配图" }}</strong>
        <span v-if="!isReady" class="slot-state">
          <span v-if="isGeneratingState" class="ai-pulse-dot" />
          <AppIcon v-else name="pending" />
          {{ statusText }}
        </span>
      </div>
      <p v-if="!isReady" class="slot-summary" :class="{ 'is-error-text': isErrorState || hasPendingCandidate || isStale }">
        {{ summaryText }}
      </p>
    </div>
    <div class="slot-actions">
      <button
        type="button"
        class="ghost slot-jump-btn"
        :aria-label="language === 'zh' ? `跳到图 ${String(card.cardNumber).padStart(2, '0')} 英文版` : `跳回图 ${String(card.cardNumber).padStart(2, '0')} 中文版`"
        :title="language === 'zh' ? '跳到下方英文图卡' : '跳回上方中文图卡'"
        @click="handleJumpOther"
      >
        {{ language === "zh" ? "EN↓" : "中文↑" }}
      </button>
      <template v-if="isReady">
        <span class="slot-done-mark" role="img" aria-label="已采用" title="已采用">
          <AppIcon name="done" />
        </span>
        <button class="ghost slot-adjust-btn" type="button" :disabled="locked" @click.stop="handleOpenDrawer">
          调整
        </button>
      </template>
      <button v-else-if="isPromptBusy" class="outline" type="button" disabled>
        <span class="ai-pulse-dot" />
        {{ isPromptWriting ? "写提示词中" : "等待写提示词" }}
      </button>
      <button
        v-else-if="isPromptFailed"
        class="error"
        type="button"
        :disabled="locked"
        @click.stop="bus?.onRetryCard?.(card.id)"
      >
        重试提示词
      </button>
      <button
        v-else-if="isSuggestRevising || isImageGenerating"
        class="outline"
        type="button"
        @click.stop="handleOpenDrawer"
      >
        <span class="ai-pulse-dot" />
        {{ isSuggestRevising ? "改图中…" : "生图中…" }}
      </button>
      <button
        v-else-if="hasPendingCandidate"
        class="primary"
        type="button"
        :disabled="locked"
        @click.stop="handleOpenDrawer"
      >
        查看新图
      </button>
      <button
        v-else-if="isErrorState || isStale"
        :class="isErrorState ? 'error' : 'outline'"
        type="button"
        :disabled="locked"
        @click.stop="handleOpenDrawer"
      >
        {{ isErrorState ? "查看重试" : "核对变更" }}
      </button>
      <button
        v-else
        class="primary"
        type="button"
        :disabled="locked"
        @click.stop="canQuickGenerate ? handleQuickGenerate($event) : handleOpenDrawer()"
      >
        <AppIcon v-if="canQuickGenerate" name="ai" />
        {{ canQuickGenerate ? `生成${langLabel}` : `配置${langLabel}` }}
      </button>
    </div>
  </div>
</template>
