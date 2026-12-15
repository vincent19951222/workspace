<script setup lang="ts">
import { computed, inject, type Ref } from "vue";
import { NodeViewWrapper, type NodeViewProps } from "@tiptap/vue-3";
import AppIcon from "@/components/AppIcon.vue";
import { useCardSuggestStore } from "@/stores/cardSuggest";
import { useUiStore } from "@/stores/ui";
import type { ArticleDetail, CardItem, JobStatusResponse } from "@/types/workbench";

export interface WorkbenchEditorBus {
  article: Ref<ArticleDetail | null>;
  jobStatus: Ref<JobStatusResponse | null>;
  activeCardId: Ref<string | null>;
  flashingCardId: Ref<string | null>;
  onOpenDraw: (card: CardItem) => void;
  onGenerateCardImage?: (card: CardItem) => void;
  onRetryCard?: (cardId: string) => void;
  onUploadOriginalImage: (nodeId: string, file: File) => void;
}

const props = defineProps<NodeViewProps>();
const bus = inject<WorkbenchEditorBus>("workbenchBus");
const ui = useUiStore();
const suggestStore = useCardSuggestStore();

const groupId = computed(() => String(props.node.attrs.groupId || ""));

const group = computed(() => bus?.article.value?.groups.find((g) => g.id === groupId.value) || null);

const groupCards = computed<CardItem[]>(() => {
  const art = bus?.article.value;
  if (!art || !group.value) return [];
  return group.value.cardIds
    .map((id) => art.cards.find((c) => c.id === id))
    .filter((c): c is CardItem => Boolean(c));
});

function isPromptGenerating(c: CardItem): boolean {
  const js = bus?.jobStatus.value;
  if (!js || js.invalidated) return false;
  if (js.status !== "queued" && js.status !== "running") return false;
  const meta = js.cards?.[c.id];
  if (meta) return meta.status !== "done" && meta.status !== "failed";
  return !c.prompt?.trim();
}

function isSuggestRevising(c: CardItem): boolean {
  return suggestStore.getEntry(c.id)?.status === "revising";
}

function isSuggestError(c: CardItem): boolean {
  return suggestStore.getEntry(c.id)?.status === "error";
}

function isImageGenerating(c: CardItem): boolean {
  const st = c.latestGeneration?.status;
  return st === "queued" || st === "running";
}

function hasPendingCandidate(c: CardItem): boolean {
  return Boolean(c.latestGeneration?.isPendingAdopt && c.latestGeneration?.asset);
}

function isImageGenFailed(c: CardItem): boolean {
  return c.latestGeneration?.status === "failed";
}

function previewThumb(c: CardItem): string | null {
  if (hasPendingCandidate(c) && c.latestGeneration?.asset?.url) {
    return c.latestGeneration.asset.url;
  }
  return c.imageUrl;
}

function statusText(c: CardItem): string {
  if (isPromptGenerating(c)) return "撰写中…";
  if (isSuggestRevising(c)) return "调整方案中…";
  if (isImageGenerating(c)) return "生图中…";
  if (hasPendingCandidate(c)) return "新图待采用";
  if (isSuggestError(c)) return "改图失败";
  if (isImageGenFailed(c)) return "生图失败";
  if (c.state === "failed") return "提示词失败";
  if (c.state === "adopted" && c.imageUrl) return "已采用";
  return "待制作";
}

function isReady(c: CardItem): boolean {
  return (
    !isPromptGenerating(c) &&
    !isSuggestRevising(c) &&
    !isImageGenerating(c) &&
    !hasPendingCandidate(c) &&
    !isSuggestError(c) &&
    !isImageGenFailed(c) &&
    c.state === "adopted" &&
    Boolean(c.imageUrl)
  );
}

function isErrorState(c: CardItem): boolean {
  return c.state === "failed" || isImageGenFailed(c) || isSuggestError(c);
}

function isGeneratingState(c: CardItem): boolean {
  return isPromptGenerating(c) || isSuggestRevising(c) || isImageGenerating(c);
}

function handleOpenDrawer(c: CardItem) {
  if (isPromptGenerating(c)) return;
  bus?.onOpenDraw(c);
}

function handleQuickGenerate(c: CardItem, e: MouseEvent) {
  e.stopPropagation();
  if (isPromptGenerating(c) || isSuggestRevising(c) || isImageGenerating(c)) return;
  bus?.onGenerateCardImage?.(c);
}
</script>

<template>
  <NodeViewWrapper class="tt-figure-group-wrapper" contenteditable="false">
    <div
      v-for="c in groupCards"
      :key="c.id"
      :id="`card-slot-${c.id}`"
      class="figure-card"
      :class="{
        'is-generating': isGeneratingState(c),
        'is-ready': isReady(c),
        'is-pending-adopt': hasPendingCandidate(c),
        'is-fail': isErrorState(c),
        'is-pending': !isReady(c) && !isGeneratingState(c) && !hasPendingCandidate(c) && !isErrorState(c),
        'is-open': bus?.activeCardId.value === c.id,
        flash: bus?.flashingCardId.value === c.id,
      }"
      tabindex="0"
      role="button"
      :aria-label="`图 ${String(c.cardNumber).padStart(2, '0')} ${c.name || '正文配图'}，${statusText(c)}`"
      @click.stop="handleOpenDrawer(c)"
      @keydown.enter.self.prevent="handleOpenDrawer(c)"
      @keydown.space.self.prevent="handleOpenDrawer(c)"
    >
      <div class="slot-artwork">
        <img v-if="previewThumb(c)" :src="previewThumb(c)!" :alt="c.name || '正文配图'" />
        <AppIcon v-else :name="isGeneratingState(c) ? 'ai' : 'img'" />
      </div>
      <div class="slot-body">
        <div class="slot-head">
          <span class="slot-id">图 {{ String(c.cardNumber).padStart(2, "0") }}</span>
          <strong class="slot-title">{{ c.name || "正文配图" }}</strong>
          <span v-if="!isReady(c)" class="slot-state">
            <span v-if="isGeneratingState(c)" class="ai-pulse-dot" />
            <AppIcon v-else name="pending" />
            {{ statusText(c) }}
          </span>
        </div>
        <p v-if="!isReady(c)" class="slot-summary" :class="{ 'is-error-text': isErrorState(c) || hasPendingCandidate(c) }">
          <template v-if="isPromptGenerating(c)">
            正在撰写生图提示词…
          </template>
          <template v-else-if="isSuggestRevising(c)">
            正在按意见调整方案，完成后自动重绘…
          </template>
          <template v-else-if="isImageGenerating(c)">
            正在生成配图，完成后可核对采用…
          </template>
          <template v-else-if="hasPendingCandidate(c)">
            新图已就绪，点击核对并采用。
          </template>
          <template v-else-if="isSuggestError(c)">
            {{ suggestStore.getEntry(c.id)?.error || "改图失败，点击查看或重试。" }}
          </template>
          <template v-else-if="isImageGenFailed(c)">
            {{ c.latestGeneration?.errorMessage || "生图失败，点击查看或重试。" }}
          </template>
          <template v-else-if="c.state === 'failed'">
            提示词生成失败，点击重试。
          </template>
          <template v-else>
            {{ c.prompt?.trim() ? "提示词已就绪，可直接一键生图或上传。" : "尚未生成图片，可打开抽屉制作或上传。" }}
          </template>
        </p>
      </div>
      <div class="slot-actions">
        <template v-if="isReady(c)">
          <span class="slot-done-mark" role="img" aria-label="已采用" title="已采用">
            <AppIcon name="done" />
          </span>
          <button
            class="ghost slot-adjust-btn"
            type="button"
            @click.stop="handleOpenDrawer(c)"
          >
            调整
          </button>
        </template>
        <button v-else-if="isPromptGenerating(c)" class="outline" type="button" disabled>
          撰写中…
        </button>
        <button
          v-else-if="isSuggestRevising(c) || isImageGenerating(c)"
          class="outline"
          type="button"
          @click.stop="handleOpenDrawer(c)"
        >
          <span class="ai-pulse-dot" />
          {{ isSuggestRevising(c) ? "改图中…" : "生图中…" }}
        </button>
        <button
          v-else-if="c.state === 'failed'"
          class="error"
          type="button"
          @click.stop="bus?.onRetryCard?.(c.id)"
        >
          重试
        </button>
        <button
          v-else-if="hasPendingCandidate(c)"
          class="primary"
          type="button"
          @click.stop="handleOpenDrawer(c)"
        >
          查看新图
        </button>
        <button
          v-else-if="isSuggestError(c) || isImageGenFailed(c)"
          class="error"
          type="button"
          @click.stop="handleOpenDrawer(c)"
        >
          查看重试
        </button>
        <button
          v-else
          class="primary"
          type="button"
          @click.stop="
            ui.auth.aiImageConfigured && c.prompt?.trim()
              ? handleQuickGenerate(c, $event)
              : handleOpenDrawer(c)
          "
        >
          <AppIcon v-if="ui.auth.aiImageConfigured && c.prompt?.trim()" name="ai" />
          {{ ui.auth.aiImageConfigured && c.prompt?.trim() ? "一键生图" : "上传配图" }}
        </button>
      </div>
    </div>
  </NodeViewWrapper>
</template>
