<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, provide, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { EditorContent, useEditor } from "@tiptap/vue-3";

import AgentProgressOverlay from "@/components/AgentProgressOverlay.vue";
import AppIcon from "@/components/AppIcon.vue";
import ConvertModal from "@/components/ConvertModal.vue";
import DiffCompareModal from "@/components/DiffCompareModal.vue";
import DrawDrawer from "@/components/DrawDrawer.vue";
import EnglishListEditor, { type ListSegmentInfo } from "@/components/EnglishListEditor.vue";
import EnglishOriginalImagePanel from "@/components/EnglishOriginalImagePanel.vue";
import EnglishTableEditor from "@/components/EnglishTableEditor.vue";
import PreflightModal from "@/components/PreflightModal.vue";
import RawInputModal from "@/components/RawInputModal.vue";
import RecoveryModal from "@/components/RecoveryModal.vue";
import SplitEnBlockEditor from "@/components/SplitEnBlockEditor.vue";
import SplitFigureCard from "@/components/SplitFigureCard.vue";
import type {
  FlashingTargetState,
  JumpBlockKind,
  WorkbenchEditorBus,
} from "@/components/FigureGroupNodeView.vue";
import { api, ApiError } from "@/api/client";
import {
  buildWorkbenchExtensions,
  closeMainHistoryGroup,
  deleteCurrentBilingualBlock,
  extractSelectedPairIds,
  insertBilingualHeadingAfter,
  normalizeDocBeforeSave,
  splitOrInsertBilingualPair,
  updateBilingualViewState,
  type EditorViewMode,
} from "@/editor/extensions";
import {
  replaceMainDocWithoutHistory,
  threeWayMergeArticle,
  updateBlockAttrsInMainEditor,
  type ArticleSnapshotForMerge,
} from "@/editor/splitBridge";
import { useCardSuggestStore } from "@/stores/cardSuggest";
import { useUiStore } from "@/stores/ui";
import { deriveArticleStage, type StageKey } from "@/utils/articleStage";
import type {
  ArticleDetail,
  ArticleDiffResponse,
  CardImageGeneration,
  CardItem,
  CardProgressState,
  ImageLanguage,
  JobStatusResponse,
  OriginalImageEnPolicy,
  OriginalImageSourceLanguage,
  PreviewResponse,
  ReadingLayout,
  SplitImageLanguage,
  TranslatedListBlock,
  TranslatedTableBlock,
} from "@/types/workbench";

const LAST_OPENED_ARTICLE_KEY = "hitWorkbenchLastArticleId";

const route = useRoute();
const router = useRouter();
const ui = useUiStore();
const suggestStore = useCardSuggestStore();

const article = ref<ArticleDetail | null>(null);
const previewData = ref<PreviewResponse | null>(null);
const jobStatus = ref<JobStatusResponse | null>(null);
const loading = ref(true);
const saveStatus = ref<"saved" | "saving" | "conflict" | "error">("saved");
const conflictMessage = ref("");
const mobileTab = ref<"edit" | "preview">("edit");
const previewExpanded = ref(false);
const previewLoading = ref(false);
const previewError = ref("");
const moreOpen = ref(false);
const cardNavOpen = ref(false);
const startingAi = ref(false);
const batchGenerating = ref(false);

const titleInput = ref("");
const titleEnInput = ref("");
const authorInput = ref("");
const editorViewMode = ref<EditorViewMode>("zh");
const expandedPairIds = ref<Set<string>>(new Set());
const editorScrollRef = ref<HTMLElement | null>(null);
const phoneViewportRef = ref<HTMLElement | null>(null);
const titleInputRef = ref<HTMLTextAreaElement | null>(null);
const titleEnInputRef = ref<HTMLTextAreaElement | null>(null);
const authorInputRef = ref<HTMLInputElement | null>(null);
let loadedArticleId = "";
let previewRequestSeq = 0;
let savedEditorScrollTop = 0;
let savedPhoneScrollTop = 0;

function readArticleViewMode(articleId: string): EditorViewMode {
  try {
    const raw = window.sessionStorage.getItem(`hitWorkbenchViewMode:${articleId}`);
    if (raw === "bilingual" || raw === "zh") return raw;
  } catch {
    // ignore storage restriction
  }
  return "zh";
}

function saveArticleViewMode(articleId: string, mode: EditorViewMode) {
  try {
    window.sessionStorage.setItem(`hitWorkbenchViewMode:${articleId}`, mode);
  } catch {
    // ignore storage restriction
  }
}

function syncTitleHeights() {
  for (const el of [titleInputRef.value, titleEnInputRef.value]) {
    if (!el) continue;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight}px`;
  }
}

function handleTitleInput() {
  syncTitleHeights();
  markLocalDirtyAndScheduleSave();
}

function handleAuthorInput() {
  markLocalDirtyAndScheduleSave();
}

function togglePreviewExpanded(next?: boolean) {
  const target = typeof next === "boolean" ? next : !previewExpanded.value;
  if (target === previewExpanded.value) return;
  if (target) {
    savedEditorScrollTop = editorScrollRef.value?.scrollTop ?? 0;
    savedPhoneScrollTop = phoneViewportRef.value?.scrollTop ?? 0;
  } else {
    savedPhoneScrollTop = phoneViewportRef.value?.scrollTop ?? 0;
  }
  previewExpanded.value = target;
  void nextTick(() => {
    if (phoneViewportRef.value) {
      phoneViewportRef.value.scrollTop = savedPhoneScrollTop;
    }
    if (!target && editorScrollRef.value) {
      editorScrollRef.value.scrollTop = savedEditorScrollTop;
    }
  });
}

function focusAuthorInput() {
  if (showAgentOverlay.value) return;
  if (previewExpanded.value) {
    togglePreviewExpanded(false);
  }
  mobileTab.value = "edit";
  nextTick(() => {
    const el = authorInputRef.value;
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.focus();
    el.select();
  });
}

async function openPreflight() {
  if (!article.value) return;
  const ok = await flushAllPendingBeforeAction("打开送稿检查前");
  if (!ok) return;
  showPreflight.value = true;
}

function focusAfterZhTitle() {
  if (isLegacyPaired.value && editorViewMode.value === "bilingual" && titleEnInputRef.value) {
    titleEnInputRef.value.focus();
    return;
  }
  editor.value?.commands.focus("start");
}

function focusEditorFromTitle() {
  editor.value?.commands.focus("start");
}

function collectDocPairIds(doc: Record<string, unknown> | null | undefined): Set<string> {
  const ids = new Set<string>();
  const nodes = ((doc as { content?: Record<string, unknown>[] } | null | undefined)?.content) || [];
  for (const n of nodes) {
    if (n.type === "bilingualPair") {
      const pid = String((n.attrs as Record<string, unknown> | undefined)?.pairId || "");
      if (pid) ids.add(pid);
    }
  }
  return ids;
}

function pruneExpandedPairIds(doc: Record<string, unknown> | null | undefined) {
  if (expandedPairIds.value.size === 0) return;
  const valid = collectDocPairIds(doc);
  let changed = false;
  const next = new Set<string>();
  for (const id of expandedPairIds.value) {
    if (valid.has(id)) {
      next.add(id);
    } else {
      changed = true;
    }
  }
  if (changed) {
    expandedPairIds.value = next;
  }
}

function syncViewPluginState(options?: { moveSelectionToPairZh?: string; ensureVisibleSelection?: boolean }) {
  if (!editor.value) return;
  const splitMode = isSplitLayout.value;
  updateBilingualViewState(
    editor.value,
    {
      mode: splitMode ? "zh" : editorViewMode.value,
      splitForceHideEn: splitMode,
      expandedPairIds: splitMode ? new Set() : expandedPairIds.value,
      isTranslating: isAiTranslating.value,
    },
    options,
  );
}

function togglePairEn(pairId: string) {
  if (!isLegacyPaired.value) return;
  const next = new Set(expandedPairIds.value);
  const wasExpanded = next.has(pairId);
  if (wasExpanded) {
    next.delete(pairId);
  } else {
    next.add(pairId);
  }
  expandedPairIds.value = next;
  syncViewPluginState(wasExpanded ? { moveSelectionToPairZh: pairId } : undefined);
}

function findScrollAnchor(container: HTMLElement): { el: HTMLElement; offsetTop: number } | null {
  const containerRect = container.getBoundingClientRect();
  if (editor.value && editor.value.isFocused) {
    const { from } = editor.value.state.selection;
    const domAt = editor.value.view.domAtPos(from);
    const baseEl = domAt.node instanceof HTMLElement ? domAt.node : domAt.node.parentElement;
    const activeBlock = baseEl?.closest(".tt-bilingual-pair, .tt-bilingual-heading") as HTMLElement | null;
    if (activeBlock) {
      const rect = activeBlock.getBoundingClientRect();
      if (rect.bottom > containerRect.top && rect.top < containerRect.bottom) {
        return { el: activeBlock, offsetTop: rect.top - containerRect.top };
      }
    }
  }
  const candidates = container.querySelectorAll<HTMLElement>(
    ".tt-bilingual-pair, .tt-bilingual-heading, .figure-card",
  );
  for (const el of candidates) {
    const rect = el.getBoundingClientRect();
    if (rect.bottom > containerRect.top + 8) {
      return { el, offsetTop: rect.top - containerRect.top };
    }
  }
  return null;
}

function switchEditorViewMode(nextMode: EditorViewMode) {
  if (!isLegacyPaired.value) return;
  if (editorViewMode.value === nextMode) return;
  const container = editorScrollRef.value;
  const atDocumentTop = !container || container.scrollTop <= 16;
  const anchor = container && !atDocumentTop ? findScrollAnchor(container) : null;

  editorViewMode.value = nextMode;
  if (article.value?.id) {
    saveArticleViewMode(article.value.id, nextMode);
  }

  if (nextMode === "zh" && document.activeElement === titleEnInputRef.value) {
    titleInputRef.value?.focus();
  }

  syncViewPluginState({ ensureVisibleSelection: nextMode === "zh" });

  nextTick(() => {
    syncTitleHeights();
    if (container && anchor && anchor.el.isConnected) {
      const containerRect = container.getBoundingClientRect();
      const newOffsetTop = anchor.el.getBoundingClientRect().top - containerRect.top;
      const delta = newOffsetTop - anchor.offsetTop;
      if (Math.abs(delta) > 1) {
        container.scrollTop += delta;
      }
    }
  });
}

function onViewModeKeydown(e: KeyboardEvent) {
  if (!isLegacyPaired.value) return;
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
  e.preventDefault();
  const nextMode: EditorViewMode = editorViewMode.value === "zh" ? "bilingual" : "zh";
  switchEditorViewMode(nextMode);
  const group = e.currentTarget as HTMLElement | null;
  nextTick(() => {
    const targetBtn = group?.querySelector<HTMLButtonElement>('button[aria-checked="true"]');
    targetBtn?.focus();
  });
}

// Drawer / Modals & Split-Editor State
const flashingCardId = ref<string | null>(null);
const flashingTarget = ref<FlashingTargetState | null>(null);
const drawCardId = ref<string | null>(null);
const drawImageLanguage = ref<ImageLanguage>("bilingual");
const returnToPreflight = ref(false);
const showRecovery = ref(false);
const showPreflight = ref(false);
let pointerLockedStage: StageKey | null = null;
const showDiffModal = ref(false);
const showRawInputModal = ref(false);
const showDoneSummary = ref(false);
const doneDiffStats = ref<ArticleDiffResponse["stats"] | null>(null);
const overlayDismissedJobId = ref<string | null>(null);
const appliedLayoutByJob = ref<Record<string, number>>({});
const unlockToastedJobId = ref<string | null>(null);
const jobPollFailed = ref(false);
const refreshingJobStatus = ref(false);
const articleRefreshFailed = ref(false);
const layoutSyncFailed = ref(false);
const syncingLayoutArticle = ref(false);
const completedSyncFailed = ref(false);
const stage2CardsExpanded = ref(false);
const stage2StepsExpanded = ref(false);
const pacingPanelExpanded = ref(false);
const convertDialog = ref<{ pairIds: string[]; previewLines: { zh: string; en: string }[] } | null>(null);
const convertBusy = ref(false);

// Split-editor reactive projection, IME/draft guards & serial save queue
const docVersion = ref(0);
const activeEnBlockId = ref<string | null>(null);
const enSubComposing = ref(false);
const enSubSelTick = ref(0);
const enSubRefs = new Map<string, InstanceType<typeof SplitEnBlockEditor>>();
const dirtyBlockDrafts = ref<Set<string>>(new Set());
const pendingMergedRemote = ref<{ articleId: string; saved: ArticleDetail } | null>(null);
const jumpRegistry = new Map<string, HTMLElement>();
let flashTimer: number | undefined;

let localChangeSeq = 0;
let savedChangeSeq = 0;
let activeSavePromise: Promise<boolean> | null = null;
let lastSyncedSnapshot: ArticleSnapshotForMerge | null = null;

let saveTimer: number | undefined;
let jobPollTimer: number | undefined;
let jobPollErrorCount = 0;
let pollRequestSeq = 0;
let loadRequestSeq = 0;
let imageGenPollTimer: number | undefined;
let applyingRemoteDoc = false;

const coverCard = computed<CardItem | null>(
  () => article.value?.cards.find((c) => c.isCover) || null,
);

const bodyCards = computed<CardItem[]>(() => {
  if (!article.value) return [];
  const activeGroupIds = new Set(article.value.groups.filter((g) => !g.restored).map((g) => g.id));
  return article.value.cards.filter((c) => !c.isCover && (!c.groupId || activeGroupIds.has(c.groupId)));
});

const isLegacyPaired = computed(() => article.value?.readingLayout === "paired");
const isSplitLayout = computed(() => article.value?.readingLayout === "zh_then_en");
const readingLayout = computed<ReadingLayout>(() => article.value?.readingLayout || "zh_then_en");

const bodyReadyCount = computed(() => {
  if (readingLayout.value === "zh_then_en") {
    let ready = 0;
    for (const c of bodyCards.value) {
      if (c.variants?.zh?.state === "adopted" && c.variants.zh.imageUrl) ready += 1;
      if (c.variants?.en?.state === "adopted" && c.variants.en.imageUrl) ready += 1;
    }
    return ready;
  }
  return bodyCards.value.filter((c) => c.state === "adopted" && Boolean(c.imageUrl)).length;
});

const bodyTotalSlots = computed(() =>
  readingLayout.value === "zh_then_en" ? bodyCards.value.length * 2 : bodyCards.value.length,
);

const totalVisualSlots = computed(() => (coverCard.value ? 1 : 0) + bodyTotalSlots.value);

const coverReadyCount = computed(() =>
  coverCard.value && coverCard.value.state === "adopted" && coverCard.value.imageUrl ? 1 : 0,
);

const allActiveCards = computed<CardItem[]>(() =>
  coverCard.value ? [coverCard.value, ...bodyCards.value] : bodyCards.value,
);

const cardNavGeneratingCount = computed(
  () =>
    allActiveCards.value.filter((c) => {
      const st = cardProgressState(c);
      return st === "generating" || st === "prompt-queued" || st === "prompt-writing";
    }).length,
);

const cardNavPendingAdoptCount = computed(
  () => allActiveCards.value.filter((c) => cardProgressState(c) === "pending-adopt").length,
);

const cardNavFailedCount = computed(
  () => allActiveCards.value.filter((c) => cardProgressState(c) === "failed").length,
);

const cardNavStaleCount = computed(
  () => allActiveCards.value.filter((c) => cardProgressState(c) === "stale").length,
);

const splitMissingBreakdown = computed(() => {
  if (readingLayout.value !== "zh_then_en") {
    return { cover: 0, zh: 0, en: 0 };
  }
  let cover = 0;
  if (
    coverCard.value &&
    coverReadyCount.value === 0 &&
    !isCoverGeneratingAny.value &&
    !coverHasPendingCandidate.value &&
    !isCoverErrorState.value &&
    coverCard.value.state !== "stale"
  ) {
    cover = 1;
  }
  let zh = 0;
  let en = 0;
  for (const c of bodyCards.value) {
    const pSt = cardProgressState(c);
    if (pSt === "prompt-queued" || pSt === "prompt-writing") continue;
    for (const lang of ["zh", "en"] as const) {
      const v = c.variants?.[lang];
      const gen = v?.latestGeneration;
      const sug = suggestStore.getEntry(c.id, lang);
      const isAdopted = v?.state === "adopted" && Boolean(v.imageUrl);
      const isGenerating = gen?.status === "queued" || gen?.status === "running" || sug?.status === "revising";
      const isPendingAdopt = Boolean(gen?.isPendingAdopt && gen?.asset);
      const isFailed =
        gen?.status === "failed" ||
        sug?.status === "error" ||
        v?.state === "failed" ||
        (pSt === "failed" && !v?.prompt?.trim());
      const isStale = v?.state === "stale";
      if (!isAdopted && !isGenerating && !isPendingAdopt && !isFailed && !isStale) {
        if (lang === "zh") zh += 1;
        else en += 1;
      }
    }
  }
  return { cover, zh, en };
});

const cardNavMissingCount = computed(() => {
  if (readingLayout.value === "zh_then_en") {
    const b = splitMissingBreakdown.value;
    return b.cover + b.zh + b.en;
  }
  return allActiveCards.value.filter((c) => cardProgressState(c) === "pending").length;
});

const stageStatusTooltip = computed(() => {
  const base = workbenchStage.value.statusTooltip;
  if (readingLayout.value !== "zh_then_en" || workbenchStage.value.key !== "missing") {
    return base;
  }
  const b = splitMissingBreakdown.value;
  const parts: string[] = [];
  if (b.cover > 0) parts.push(`封面 ${b.cover}`);
  if (b.zh > 0) parts.push(`中文图 ${b.zh}`);
  if (b.en > 0) parts.push(`英文图 ${b.en}`);
  return parts.length ? `${base}（${parts.join(" · ")}）` : base;
});

const missingOriginalCount = computed(() => {
  const nodes = (article.value?.document as { content?: Record<string, unknown>[] } | undefined)?.content || [];
  let count = 0;
  for (const n of nodes) {
    if (n.type === "originalImage") {
      const attrs = (n.attrs || {}) as Record<string, unknown>;
      if (!attrs.assetId || attrs.missing === true) {
        count += 1;
      } else if (readingLayout.value === "zh_then_en") {
        const policy = String(attrs.enPolicy || "pending");
        const resolved =
          (policy === "en_screenshot" && Boolean(attrs.enAssetId)) ||
          policy === "neutral_reuse" ||
          (policy === "en_steps" && Boolean(String(attrs.enSteps || "").trim()));
        if (!resolved) count += 1;
      }
    }
  }
  return count;
});

const cardNavTone = computed<"generating" | "failed" | "pending-adopt" | "stale" | "adopted" | "idle">(() => {
  if (cardNavGeneratingCount.value > 0) return "generating";
  if (cardNavFailedCount.value > 0) return "failed";
  if (cardNavPendingAdoptCount.value > 0) return "pending-adopt";
  if (cardNavStaleCount.value > 0) return "stale";
  if (totalVisualSlots.value > 0 && coverReadyCount.value + bodyReadyCount.value === totalVisualSlots.value) {
    return "adopted";
  }
  return "idle";
});

const activeImageGenCount = computed(() => {
  let count = 0;
  for (const c of allActiveCards.value) {
    const st = c.latestGeneration?.status;
    if (st === "queued" || st === "running") count += 1;
    if (!c.isCover) {
      for (const lang of ["zh", "en"] as const) {
        const vst = c.variants?.[lang]?.latestGeneration?.status;
        if (vst === "queued" || vst === "running") count += 1;
      }
    }
  }
  return count;
});

const eligibleBatchGenCount = computed(
  () =>
    allActiveCards.value.filter((c) => {
      if (!c.prompt?.trim()) return false;
      const jmeta = jobStatus.value && !jobStatus.value.invalidated ? jobStatus.value.cards?.[c.id] : undefined;
      if (jmeta && jmeta.status !== "done") return false;
      if (c.state === "adopted" && c.imageUrl) return false;
      const g = c.latestGeneration;
      if (g && (g.status === "queued" || g.status === "running" || g.isPendingAdopt)) return false;
      return true;
    }).length,
);

const isCoverImageGenerating = computed(() => {
  const st = coverCard.value?.latestGeneration?.status;
  return st === "queued" || st === "running";
});

const coverHasPendingCandidate = computed(() =>
  Boolean(coverCard.value?.latestGeneration?.isPendingAdopt && coverCard.value?.latestGeneration?.asset),
);

const coverImageGenFailed = computed(
  () => coverCard.value?.latestGeneration?.status === "failed",
);

const coverSuggestEntry = computed(() => (coverCard.value ? suggestStore.getEntry(coverCard.value.id) : undefined));
const isCoverSuggesting = computed(() => coverSuggestEntry.value?.status === "revising");
const isCoverSuggestError = computed(() => coverSuggestEntry.value?.status === "error");

const isCoverGeneratingAny = computed(
  () => isCoverGenerating.value || isCoverImageGenerating.value || isCoverSuggesting.value,
);

const isCoverErrorState = computed(
  () => coverCard.value?.state === "failed" || coverImageGenFailed.value || isCoverSuggestError.value,
);

const isCoverReadyClean = computed(
  () =>
    coverReadyCount.value === 1 &&
    !isCoverGeneratingAny.value &&
    !coverHasPendingCandidate.value &&
    !isCoverErrorState.value,
);

const coverPromptState = computed<"prompt-queued" | "prompt-writing" | null>(() => {
  if (!isAiRunning.value || !coverCard.value || showAgentOverlay.value) return null;
  const meta = jobStatus.value?.cards?.[coverCard.value.id];
  if (!meta || meta.status !== "pending") return null;
  return meta.startedAt ? "prompt-writing" : "prompt-queued";
});

const coverStatusText = computed(() => {
  if (coverPromptState.value === "prompt-writing") return "写提示词中";
  if (coverPromptState.value === "prompt-queued") return "等待写提示词";
  if (isCoverSuggesting.value) return "改图中";
  if (isCoverImageGenerating.value) return "生图中";
  if (coverHasPendingCandidate.value) return "新图待采用";
  if (isCoverSuggestError.value) return "改图失败";
  if (coverImageGenFailed.value) return "生图失败";
  if (coverCard.value?.state === "failed") return "提示词失败";
  if (coverReadyCount.value === 1) return "已采用";
  return "待制作";
});

const coverPreviewThumb = computed<string | null>(() => {
  if (coverHasPendingCandidate.value && coverCard.value?.latestGeneration?.asset?.url) {
    return coverCard.value.latestGeneration.asset.url;
  }
  return coverCard.value?.imageUrl || null;
});

const drawCard = computed<CardItem | null>(
  () => article.value?.cards.find((c) => c.id === drawCardId.value) || null,
);

const drawGroup = computed(() => {
  const c = drawCard.value;
  if (!c || !c.groupId || !article.value) return null;
  return article.value.groups.find((g) => g.id === c.groupId) || null;
});

const isAiRunning = computed(
  () =>
    Boolean(jobStatus.value) &&
    !jobStatus.value!.invalidated &&
    (jobStatus.value!.status === "queued" || jobStatus.value!.status === "running"),
);

const hasAiLayout = computed(() => {
  if (isAiRunning.value) return true;
  if (bodyCards.value.length > 0) return true;
  const nodes = (article.value?.document as { content?: Record<string, unknown>[] } | undefined)?.content || [];
  return nodes.some((n) => {
    if (n.type !== "bilingualPair" && n.type !== "bilingualHeading") return false;
    return Boolean((n.attrs as Record<string, unknown> | undefined)?.enReady);
  });
});

const isAiTranslating = computed(() => isAiRunning.value && jobStatus.value?.stage === "translate");
const isAiPlanning = computed(() => isAiRunning.value && jobStatus.value?.stage === "plan");

function isLayoutUnlockedForJob(js: JobStatusResponse | null): boolean {
  if (!js || !article.value) return false;
  const routeArticleId = String(route.params.id || "");
  if (js.invalidated || js.articleId !== article.value.id || routeArticleId !== article.value.id) {
    return false;
  }
  if (saveStatus.value === "conflict") return false;
  const appliedRev = appliedLayoutByJob.value[js.id];
  if (js.planDone !== undefined || js.layoutRevision !== undefined) {
    if (!js.planDone) return false;
    const targetRev = js.layoutRevision ?? 0;
    return appliedRev !== undefined && appliedRev >= targetRev;
  }
  // 兼容旧任务 JSON（缺少 planDone / layoutRevision 字段）
  return (js.stage === "cards" || js.stage === "done") && appliedRev !== undefined;
}

const showAgentOverlay = computed(() => {
  const js = jobStatus.value;
  if (!js || js.invalidated || js.status === "cancelled") return false;
  if (overlayDismissedJobId.value === js.id) return false;
  if (js.status === "completed") {
    return !isLayoutUnlockedForJob(js);
  }
  return !isLayoutUnlockedForJob(js);
});

const isLayoutLocked = computed(() => {
  const js = jobStatus.value;
  if (!js || js.invalidated || js.status === "cancelled") return false;
  if (js.status !== "queued" && js.status !== "running") return false;
  return !isLayoutUnlockedForJob(js);
});

const workbenchStage = computed(() => {
  const lp = article.value?.latestPush || null;
  const activeJs = jobStatus.value && !jobStatus.value.invalidated ? jobStatus.value : null;
  return deriveArticleStage({
    hasLayout: hasAiLayout.value,
    coverReady: coverReadyCount.value,
    bodyReady: bodyReadyCount.value,
    bodyTotal: bodyTotalSlots.value,
    pendingAdoptCount: cardNavPendingAdoptCount.value,
    generatingCount: cardNavGeneratingCount.value,
    failedCount: cardNavFailedCount.value,
    staleCount: cardNavStaleCount.value,
    missingCardCount: cardNavMissingCount.value,
    missingOriginalCount: missingOriginalCount.value,
    activeJobStatus: activeJs?.status ?? null,
    activeJobStage: activeJs?.stage ?? null,
    activeJobLocked: isLayoutLocked.value,
    latestPushStatus: lp?.status ?? null,
    lastVerifiedPushAt: lp?.status === "verified" ? lp.updatedAt : null,
    aiConfigured: Boolean(ui.auth.aiConfigured),
  });
});

function lockStagePointerDown() {
  pointerLockedStage = workbenchStage.value.key;
}

function clearStagePointerLock() {
  pointerLockedStage = null;
}

function findCardByPriority(states: CardProgressState[]): CardItem | null {
  for (const st of states) {
    const found = allActiveCards.value.find((c) => cardProgressState(c) === st);
    if (found) return found;
  }
  return null;
}

function handleStagePrimaryAction() {
  if (!article.value) return;
  const stageKey = pointerLockedStage ?? workbenchStage.value.key;
  pointerLockedStage = null;

  if (stageKey === "wechat_check" || stageKey === "ready") {
    void openPreflight();
    return;
  }
  if (stageKey === "layout_locked") {
    overlayDismissedJobId.value = null;
    return;
  }
  if (stageKey === "review") {
    const target = findCardByPriority(["pending-adopt"]);
    if (target) {
      openDrawerForCard(target);
      return;
    }
  }
  if (stageKey === "failed") {
    const target = findCardByPriority(["failed"]);
    if (target) {
      openDrawerForCard(target);
      return;
    }
  }
  if (stageKey === "stale") {
    const target = findCardByPriority(["stale"]);
    if (target) {
      openDrawerForCard(target);
      return;
    }
  }
  if (stageKey === "generating") {
    const target = findCardByPriority(["generating"]);
    if (target) {
      openDrawerForCard(target);
      return;
    }
  }
  if (stageKey === "layout_stage2") {
    stage2CardsExpanded.value = true;
    editorScrollRef.value?.scrollTo({ top: 0, behavior: "smooth" });
    return;
  }
  if (stageKey === "raw") {
    if (ui.auth.aiConfigured) {
      void startAiAutoLayout();
      return;
    }
    const target = findCardByPriority(["pending"]) || coverCard.value;
    if (target) {
      openDrawerForCard(target);
      return;
    }
  }
  if (stageKey === "missing") {
    const target = findCardByPriority(["pending", "stale", "failed"]);
    if (target) {
      openDrawerForCard(target);
      return;
    }
    void openPreflight();
    return;
  }
  void openPreflight();
}

function handleCloseDrawDrawer() {
  drawCardId.value = null;
  if (returnToPreflight.value) {
    returnToPreflight.value = false;
    showPreflight.value = true;
  }
}

function handleRestoredInDrawer(a: ArticleDetail) {
  drawCardId.value = null;
  applyArticleState(a, true);
  if (returnToPreflight.value) {
    returnToPreflight.value = false;
    showPreflight.value = true;
  }
}

function handlePreflightOpenDraw(card: CardItem, imageLanguage?: ImageLanguage) {
  returnToPreflight.value = true;
  showPreflight.value = false;
  drawImageLanguage.value =
    card.isCover || readingLayout.value !== "zh_then_en" ? "bilingual" : imageLanguage || "zh";
  drawCardId.value = card.id;
}

function locateOriginalImageNode(nodeId: string, issueKind?: string) {
  showPreflight.value = false;
  if (isSplitLayout.value) {
    if (issueKind === "table_en") {
      jumpToTarget("en", "table", nodeId);
      return;
    }
    if (issueKind === "list_en") {
      jumpToTarget("en", "list", nodeId);
      return;
    }
    if (issueKind === "original_image_en" || issueKind === "original_image_caption_en") {
      jumpToTarget("en", "orig", nodeId);
      return;
    }
    if (issueKind === "original_image") {
      jumpToTarget("zh", "orig", nodeId);
      return;
    }
  }
  if (previewExpanded.value) {
    togglePreviewExpanded(false);
  }
  mobileTab.value = "edit";
  void nextTick(() => {
    const el =
      document.getElementById(`en-orig-${nodeId}`) ||
      document.getElementById(`en-table-${nodeId}`) ||
      document.getElementById(`en-list-${nodeId}`) ||
      document.getElementById(`orig-img-${nodeId}`) ||
      document.getElementById(`node-${nodeId}`);
    if (el) {
      el.scrollIntoView({ behavior: scrollBehaviorPref(), block: "center" });
    }
  });
}

function handlePreflightFocusEditor(target: "title" | "titleEn" | "body", nodeId?: string) {
  showPreflight.value = false;
  if (previewExpanded.value) {
    togglePreviewExpanded(false);
  }
  mobileTab.value = "edit";
  void nextTick(() => {
    if (target === "title") {
      titleInputRef.value?.scrollIntoView({ behavior: scrollBehaviorPref(), block: "center" });
      titleInputRef.value?.focus();
    } else if (target === "titleEn") {
      titleEnInputRef.value?.scrollIntoView({ behavior: scrollBehaviorPref(), block: "center" });
      titleEnInputRef.value?.focus();
    } else if (isSplitLayout.value && nodeId) {
      const blk = splitEnBlocks.value.find((b) => (b.kind === "pair" || b.kind === "heading") && b.id === nodeId);
      if (blk && (blk.kind === "pair" || blk.kind === "heading")) {
        jumpToTarget("en", blk.kind, nodeId, { activateEn: true });
        return;
      }
      const enDiv = document.getElementById("split-en-section");
      enDiv?.scrollIntoView({ behavior: scrollBehaviorPref(), block: "start" });
    } else {
      editor.value?.commands.focus("start");
    }
  });
}

const jobDisplayElapsedMs = computed(() => {
  const js = jobStatus.value;
  if (!js) return 0;
  try {
    const rawClick = window.sessionStorage.getItem(`hitLayoutClickTs:${js.id}`);
    if (rawClick && (js.status === "queued" || js.status === "running")) {
      const clickTs = Number(rawClick);
      if (Number.isFinite(clickTs) && clickTs > 0) {
        return Math.max(js.elapsedMs || 0, Date.now() - clickTs);
      }
    }
  } catch {
    // ignore storage restriction
  }
  return js.elapsedMs || 0;
});

const isCoverGenerating = computed(() => {
  if (!isAiRunning.value || !coverCard.value) return false;
  if (showAgentOverlay.value) return false;
  const meta = jobStatus.value?.cards?.[coverCard.value.id];
  return Boolean(meta && meta.status === "pending");
});

const orderedStage2Cards = computed(() => {
  const art = article.value;
  const js = jobStatus.value;
  if (!art || !js) return [];
  const docNodes = ((art.document as { content?: Record<string, unknown>[] } | undefined)?.content) || [];
  const orderedIds: string[] = [];
  if (art.coverCardId) orderedIds.push(art.coverCardId);
  const groupById = new Map(art.groups.filter((g) => !g.restored).map((g) => [g.id, g]));
  for (const node of docNodes) {
    if (node.type === "figureGroupSlot") {
      const gid = String((node.attrs as Record<string, unknown> | undefined)?.groupId || "");
      const grp = groupById.get(gid);
      if (grp) {
        for (const cid of grp.cardIds) {
          if (!orderedIds.includes(cid)) orderedIds.push(cid);
        }
      }
    }
  }
  for (const cid of Object.keys(js.cards || {})) {
    const meta = js.cards[cid];
    if (meta && meta.status !== "removed" && !orderedIds.includes(cid)) {
      orderedIds.push(cid);
    }
  }
  const cardById = new Map(art.cards.map((c) => [c.id, c]));
  const hasNewStepModel = Array.isArray(js.steps) && js.steps.length > 0;
  return orderedIds
    .map((cid) => {
      const card = cardById.get(cid);
      const meta = js.cards?.[cid];
      if (!card && !meta) return null;
      if (meta?.status === "removed") return null;
      const isCover = card ? card.isCover : Boolean(meta?.isCover);
      const status = meta?.status || (card?.prompt?.trim() ? "done" : "pending");
      let displayState: "ready" | "running" | "queued" | "failed" | "legacy_pending" = "queued";
      if (status === "done") displayState = "ready";
      else if (status === "failed") displayState = "failed";
      else if (meta?.startedAt) displayState = "running";
      else if (!hasNewStepModel) displayState = "legacy_pending";
      return {
        cardId: cid,
        card: card || null,
        isCover,
        label: card ? cardLabel(card) : isCover ? "封面" : "配图",
        name: card?.name || meta?.name || (isCover ? "公众号封面" : "正文配图"),
        cardType: card?.cardType || String(meta?.cardType || "info"),
        ratio: card?.ratio || "",
        displayState,
        error: meta?.error || "",
      };
    })
    .filter((item): item is NonNullable<typeof item> => item !== null);
});

const stage1CompletedSteps = computed(() => {
  const steps = jobStatus.value?.steps || article.value?.latestLayoutSummary?.steps || [];
  const labelMap: Record<string, string> = {
    import: "解析原稿",
    translate: "正文整理与翻译",
    plan: "内容分析与布局规划",
    check: "检查配图节奏",
    review: "条件复审",
    layout: "同步正文与图位",
  };
  return steps
    .filter((s) => s.id in labelMap && (s.state === "done" || s.state === "skipped"))
    .map((s) => ({
      ...s,
      title: labelMap[s.id] || s.id,
      durationLabel:
        s.durationMs == null ? "" : s.durationMs < 1000 ? "<1 秒" : `${Math.round(s.durationMs / 1000)} 秒`,
    }));
});

const visiblePacingIssues = computed(() => {
  if (jobStatus.value && !jobStatus.value.invalidated && (jobStatus.value.pacingIssues?.length || 0) > 0) {
    return {
      items: jobStatus.value.pacingIssues || [],
      isHistorical:
        article.value != null &&
        jobStatus.value.layoutRevision != null &&
        article.value.revision > jobStatus.value.layoutRevision,
    };
  }
  const summary = article.value?.latestLayoutSummary;
  if (summary && summary.pacingIssues?.length) {
    return {
      items: summary.pacingIssues,
      isHistorical:
        article.value != null &&
        summary.layoutRevision != null &&
        article.value.revision > summary.layoutRevision,
    };
  }
  return { items: [], isHistorical: false };
});

function formatCardTypeZh(cardType: string): string {
  const map: Record<string, string> = {
    cover: "封面",
    info: "信息图",
    compare: "对照图",
    flow: "流程图",
    checklist: "清单卡",
    scene: "场景图",
    comic: "四格漫画",
  };
  return map[cardType] || cardType;
}

function formatRatioZh(ratio: string, isCover: boolean, cardType: string): string {
  if (isCover || cardType === "cover") return "2.35:1 封面";
  if (cardType === "comic" || ratio === "1024x2320") return "四格竖排";
  if (ratio === "3:2") return "横版";
  if (ratio === "1:1") return "方形";
  if (ratio === "2:3") return "竖版";
  return ratio;
}

function locatePacingIssue(issue: { anchorId: string; groupId: string | null }) {
  if (!article.value) return;
  if (issue.groupId) {
    const grp = article.value.groups.find((g) => g.id === issue.groupId && !g.restored);
    if (grp && grp.cardIds[0]) {
      locateInEditor(grp.cardIds[0], false);
      return;
    }
  }
  if (issue.anchorId) {
    const el = document.querySelector(`[data-pair-id="${issue.anchorId}"]`) as HTMLElement | null;
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }
}

const proseNotes = computed(() => {
  const doc = (article.value?.document as { content?: Record<string, unknown>[] } | undefined)?.content || [];
  const grouped = new Map<
    string,
    {
      id: string;
      nodeIds: string[];
      level: string;
      msg: string;
      details?: string[];
      before?: string;
      suggestedZh?: string;
      suggestedEn?: string;
    }
  >();
  const preexistingNodeIds: string[] = [];
  const preexistingDetails: string[] = [];
  const preexistingLabels: string[] = [];
  const seenPreexistingDetail = new Set<string>();
  const seenPreexistingLabel = new Set<string>();

  for (const node of doc) {
    const attrs = (node.attrs || {}) as Record<string, unknown>;
    const note = attrs.proseNote as Record<string, unknown> | null | undefined;
    if (note && !note.dismissed) {
      const nodeId = String(attrs.pairId || attrs.id || "");
      const level = String(note.level || "warn");
      const msg = String(note.msg || "");
      const before = note.before ? String(note.before) : undefined;
      const suggestedZh = note.suggestedZh ? String(note.suggestedZh) : undefined;
      const suggestedEn = note.suggestedEn ? String(note.suggestedEn) : undefined;

      // 全文所有「中文文风检查（原稿提醒）」严格合并为唯一一条，避免按段落或分节重复堆叠
      if (
        level === "warn" &&
        msg.startsWith("中文文风检查（原稿提醒）") &&
        !before &&
        !suggestedZh &&
        !suggestedEn
      ) {
        if (nodeId && !preexistingNodeIds.includes(nodeId)) {
          preexistingNodeIds.push(nodeId);
        }
        const body = msg.replace(/^中文文风检查（原稿提醒）[：:]\s*/, "").trim();
        if (body && !seenPreexistingDetail.has(body)) {
          seenPreexistingDetail.add(body);
          preexistingDetails.push(body);
          const ruleMatch = body.match(/^([^共（(：:，,。]{2,12})/);
          if (ruleMatch && !seenPreexistingLabel.has(ruleMatch[1])) {
            seenPreexistingLabel.add(ruleMatch[1]);
            preexistingLabels.push(ruleMatch[1]);
          }
        }
        continue;
      }

      const dedupKey = `${level}\u0000${msg}\u0000${before || ""}\u0000${suggestedZh || ""}\u0000${suggestedEn || ""}`;
      const existing = grouped.get(dedupKey);
      if (existing) {
        if (nodeId && !existing.nodeIds.includes(nodeId)) {
          existing.nodeIds.push(nodeId);
        }
      } else {
        grouped.set(dedupKey, {
          id: nodeId || dedupKey,
          nodeIds: nodeId ? [nodeId] : [],
          level,
          msg,
          before,
          suggestedZh,
          suggestedEn,
        });
      }
    }
  }

  const list = Array.from(grouped.values());
  if (preexistingNodeIds.length > 0) {
    const summaryMsg =
      preexistingDetails.length === 1
        ? `中文文风检查（原稿提醒）：${preexistingDetails[0]}`
        : preexistingLabels.length > 0
          ? `中文文风检查（原稿提醒）：原稿包含 ${preexistingLabels.join("、")} 等表达（不影响发布，可按需微调）。`
          : "中文文风检查（原稿提醒）：原稿存在可优化表达（不影响发布，可按需微调）。";
    list.unshift({
      id: "__preexisting_prose_summary__",
      nodeIds: preexistingNodeIds,
      level: "warn",
      msg: summaryMsg,
      details: preexistingDetails.length > 1 ? preexistingDetails : undefined,
    });
  }
  return list;
});

function stopJobPolling() {
  window.clearTimeout(jobPollTimer);
  jobPollTimer = undefined;
}

function extractSlotGroupIds(doc: Record<string, unknown> | null | undefined): string {
  const nodes = ((doc as { content?: Record<string, unknown>[] } | null | undefined)?.content) || [];
  return nodes
    .filter((n) => n.type === "figureGroupSlot")
    .map((n) => String((n.attrs as Record<string, unknown> | undefined)?.groupId || ""))
    .join(",");
}

function syncRemoteArticleInPoll(
  latest: ArticleDetail,
  opts: {
    jobId?: string;
    planDone?: boolean;
    layoutRevision?: number | null;
    isLegacyJob?: boolean;
  } = {},
): "applied" | "deferred" | "failed" {
  try {
    if (!article.value || latest.id !== article.value.id) {
      applyArticleState(latest, true);
      if (opts.jobId && opts.planDone) {
        const targetRev = opts.layoutRevision ?? latest.revision;
        if (latest.revision >= targetRev) {
          appliedLayoutByJob.value = { ...appliedLayoutByJob.value, [opts.jobId]: latest.revision };
        }
      }
      return "applied";
    }

    const jobId = opts.jobId;
    const targetRev = opts.layoutRevision ?? 0;
    const alreadyLatched =
      Boolean(jobId) &&
      appliedLayoutByJob.value[jobId!] !== undefined &&
      appliedLayoutByJob.value[jobId!] >= targetRev;

    // 布局已解锁并锁存后，逐卡更新与完成通知绝不无条件 setContent，保护光标、撤销栈、输入法与抽屉状态
    if (alreadyLatched) {
      article.value = {
        ...article.value,
        cards: latest.cards,
        groups: latest.groups,
        snapshotCount: latest.snapshotCount,
        latestLayoutSummary: latest.latestLayoutSummary ?? article.value.latestLayoutSummary,
        updatedAt: latest.updatedAt,
      };
      refreshPreview();
      return "applied";
    }

    const editorDoc = editor.value ? (editor.value.getJSON() as Record<string, unknown>) : null;
    const slotsOutOfSync =
      editorDoc !== null && extractSlotGroupIds(editorDoc) !== extractSlotGroupIds(latest.document);
    const needsLayoutCommit = Boolean(opts.planDone || opts.isLegacyJob);
    const hasReachedTargetRev = !opts.layoutRevision || latest.revision >= opts.layoutRevision;

    if (needsLayoutCommit) {
      if (!hasReachedTargetRev) {
        return "deferred";
      }
      if (isAnyEditorBusyOrComposing() || saveStatus.value !== "saved" || localChangeSeq > savedChangeSeq) {
        // 输入法组词、活动块草稿、脏文档或保存中绝不当作同步成功
        return "deferred";
      }
      applyArticleState(latest, true);
      const afterDoc = editor.value ? (editor.value.getJSON() as Record<string, unknown>) : latest.document;
      if (extractSlotGroupIds(afterDoc) !== extractSlotGroupIds(latest.document)) {
        return "failed";
      }
      if (jobId) {
        appliedLayoutByJob.value = { ...appliedLayoutByJob.value, [jobId]: latest.revision };
      }
      return "applied";
    }

    // 第一阶段整理翻译期间的只读同步
    if (
      saveStatus.value === "saved" &&
      localChangeSeq <= savedChangeSeq &&
      !isAnyEditorBusyOrComposing() &&
      (slotsOutOfSync || latest.revision > article.value.revision)
    ) {
      applyArticleState(latest, true);
      return "applied";
    }
    article.value = {
      ...article.value,
      cards: latest.cards,
      groups: latest.groups,
      snapshotCount: latest.snapshotCount,
      updatedAt: latest.updatedAt,
    };
    refreshPreview();
    return saveStatus.value === "saved" ? "applied" : "deferred";
  } catch {
    return "failed";
  }
}

async function pollJob(jobId: string, skipInitialArticleFetch = false) {
  stopJobPolling();
  const reqSeq = ++pollRequestSeq;
  const boundArticleId = article.value?.id || String(route.params.id || "");
  if (!boundArticleId) return;

  let st: JobStatusResponse;
  try {
    st = await api.getJob(jobId);
    if (reqSeq !== pollRequestSeq || String(route.params.id || "") !== boundArticleId) {
      return;
    }
    if (st.articleId !== boundArticleId) {
      return;
    }
    jobPollErrorCount = 0;
    jobPollFailed.value = false;
    jobStatus.value = st;
  } catch {
    if (reqSeq !== pollRequestSeq || String(route.params.id || "") !== boundArticleId) {
      return;
    }
    jobPollErrorCount += 1;
    if (jobPollErrorCount < 6 && article.value?.id === boundArticleId) {
      jobPollTimer = window.setTimeout(() => pollJob(jobId), 2500);
    } else {
      jobPollFailed.value = true;
      ui.showToast("暂时取不到进度，请点击「刷新状态」重新查询原任务");
    }
    return;
  }

  const isLegacyJob = st.planDone === undefined && (st.stage === "cards" || st.stage === "done");
  const layoutCommitted = Boolean(st.planDone) || isLegacyJob;
  const alreadyUnlocked = isLayoutUnlockedForJob(st);
  const mustFetch = !skipInitialArticleFetch || layoutCommitted || st.status === "completed" || st.status === "partial_failed";
  let syncOutcome: "applied" | "deferred" | "failed" = alreadyUnlocked ? "applied" : "deferred";

  if (article.value && mustFetch) {
    try {
      const latest = await api.getArticle(boundArticleId);
      if (reqSeq !== pollRequestSeq || String(route.params.id || "") !== boundArticleId) {
        return;
      }
      syncOutcome = syncRemoteArticleInPoll(latest, {
        jobId: st.id,
        planDone: Boolean(st.planDone),
        layoutRevision: st.layoutRevision,
        isLegacyJob,
      });
      articleRefreshFailed.value = syncOutcome === "failed";
      if (layoutCommitted && !isLayoutUnlockedForJob(st)) {
        layoutSyncFailed.value = syncOutcome === "failed";
      } else {
        layoutSyncFailed.value = false;
      }
      if (st.status === "completed") {
        completedSyncFailed.value = !isLayoutUnlockedForJob(st) || syncOutcome === "failed";
      }
    } catch {
      if (reqSeq !== pollRequestSeq || String(route.params.id || "") !== boundArticleId) {
        return;
      }
      syncOutcome = "failed";
      articleRefreshFailed.value = true;
      if (layoutCommitted && !isLayoutUnlockedForJob(st)) {
        layoutSyncFailed.value = true;
      }
      if (st.status === "completed") {
        completedSyncFailed.value = true;
      }
    }
  }

  if (st.status === "queued" || st.status === "running") {
    jobPollTimer = window.setTimeout(() => pollJob(jobId), 1500);
  } else if (st.status === "completed") {
    if (isLayoutUnlockedForJob(st) && syncOutcome !== "failed") {
      completedSyncFailed.value = false;
      showDoneSummary.value = true;
      if (article.value) {
        api
          .getDiff(article.value.id)
          .then((d) => {
            if (article.value?.id === boundArticleId) {
              doneDiffStats.value = d.stats;
            }
          })
          .catch(() => {});
      }
      ui.showToast(`正文和 ${st.promptsTotal} 张卡的提示词已就绪`);
    } else {
      showDoneSummary.value = false;
      completedSyncFailed.value = true;
      ui.showToast("排版已完成，正文尚未同步，请点击「重新同步正文」获取最新内容");
    }
  }
}

async function resyncLayoutArticle() {
  if (!article.value || syncingLayoutArticle.value) return;
  const boundId = article.value.id;
  syncingLayoutArticle.value = true;
  try {
    const latest = await api.getArticle(boundId);
    if (article.value?.id !== boundId) return;
    const js = jobStatus.value;
    const outcome = syncRemoteArticleInPoll(latest, {
      jobId: js?.id,
      planDone: Boolean(js?.planDone),
      layoutRevision: js?.layoutRevision,
      isLegacyJob: Boolean(js && js.planDone === undefined && (js.stage === "cards" || js.stage === "done")),
    });
    if (outcome === "applied") {
      articleRefreshFailed.value = false;
      layoutSyncFailed.value = false;
      completedSyncFailed.value = false;
      if (js?.status === "completed" && isLayoutUnlockedForJob(js)) {
        showDoneSummary.value = true;
      }
      ui.showToast("已同步最新正文与配图位置");
    } else if (outcome === "deferred") {
      ui.showToast("检测到未保存的编辑或输入法组词，暂未覆盖正文，请完成保存后再同步");
    } else {
      layoutSyncFailed.value = true;
      ui.showToast("同步正文失败，请稍后重试");
    }
  } catch (e) {
    layoutSyncFailed.value = true;
    ui.showToast(e instanceof ApiError ? e.message : "同步正文失败，请稍后重试");
  } finally {
    syncingLayoutArticle.value = false;
  }
}

async function refreshJobStatus() {
  if (!jobStatus.value || refreshingJobStatus.value) return;
  refreshingJobStatus.value = true;
  jobPollErrorCount = 0;
  try {
    await pollJob(jobStatus.value.id);
  } finally {
    refreshingJobStatus.value = false;
  }
}

async function startAiAutoLayout() {
  if (!article.value || startingAi.value || isAiRunning.value) return;
  const savedOk = await flushAllPendingBeforeAction("启动 AI 排版前");
  if (!savedOk) return;
  startingAi.value = true;
  const clickStartMs = Date.now();
  showDoneSummary.value = false;
  doneDiffStats.value = null;
  overlayDismissedJobId.value = null;
  unlockToastedJobId.value = null;
  jobPollFailed.value = false;
  articleRefreshFailed.value = false;
  layoutSyncFailed.value = false;
  completedSyncFailed.value = false;
  try {
    const st = await api.startAutoLayout(article.value.id);
    try {
      window.sessionStorage.setItem(`hitLayoutClickTs:${st.id}`, String(clickStartMs));
    } catch {
      // ignore storage restriction
    }
    jobStatus.value = st;
    ui.showToast("已提交自动排版任务，正文与配图位置就绪后立即解锁编辑");
    pollJob(st.id);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "启动 AI 排版失败");
  } finally {
    startingAi.value = false;
  }
}

async function rerunAiLayoutFromRaw() {
  if (!article.value || isAiRunning.value || startingAi.value) return;
  moreOpen.value = false;
  const ok = window.confirm(
    "将先自动保存当前版本到恢复点，再回到首次导入原稿重新执行中英排版与配图规划（当前配图槽位会重置，可随时在「恢复稿件」找回）。确定继续吗？",
  );
  if (!ok) return;
  const savedOk = await flushAllPendingBeforeAction("恢复原稿并重排前");
  if (!savedOk) return;
  startingAi.value = true;
  try {
    const restored = await api.restoreArticle(article.value.id, article.value.revision, "raw_input");
    drawCardId.value = null;
    applyArticleState(restored, true);
    await startAiAutoLayout();
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "恢复原稿并重排失败");
    startingAi.value = false;
  }
}

async function retryJobUnit(targetType?: "chunk" | "card", targetId?: string) {
  if (!jobStatus.value) return;
  overlayDismissedJobId.value = null;
  jobPollFailed.value = false;
  articleRefreshFailed.value = false;
  completedSyncFailed.value = false;
  try {
    const st = await api.retryJob(jobStatus.value.id, targetType, targetId);
    jobStatus.value = st;
    ui.showToast("已重新提交失败单元重试");
    pollJob(st.id);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "重试失败");
  }
}

async function dismissProseNote(nodeIds: string[]) {
  if (!article.value || !editor.value) return;
  const idSet = new Set(nodeIds);
  const doc = normalizeDocBeforeSave(editor.value.getJSON() as Record<string, unknown>) as {
    content?: Record<string, unknown>[];
  };
  for (const node of doc.content || []) {
    const attrs = (node.attrs || {}) as Record<string, unknown>;
    const curId = String(attrs.pairId || attrs.id || "");
    if (idSet.has(curId) && attrs.proseNote) {
      (attrs.proseNote as Record<string, unknown>).dismissed = true;
    }
  }
  try {
    const updated = await api.updateArticle(article.value.id, {
      revision: article.value.revision,
      document: doc,
    });
    applyArticleState(updated, true);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "关闭提示失败");
  }
}

const editor = useEditor({
  extensions: buildWorkbenchExtensions({
    initialMode: "zh",
    initialSplitForceHideEn: false,
    isRemoteSync: () => applyingRemoteDoc,
    onTogglePairEn: (pairId) => togglePairEn(pairId),
    onJumpToEnBlock: (blockId, blockType) =>
      jumpToTarget("en", blockType === "bilingualHeading" ? "heading" : "pair", blockId),
    onGuardBlocked: (msg) => ui.showToast(msg),
  }),
  content: { type: "doc", content: [] },
  onFocus: () => {
    if (activeEnBlockId.value) {
      closeMainHistoryGroup(editor.value);
      activeEnBlockId.value = null;
    }
  },
  onTransaction: ({ transaction }) => {
    if (transaction.getMeta("splitWithEnNotice")) {
      ui.showToast("已拆段：原英文保留在首段，请在下方英文区核对并补充新段译文");
    }
    if (transaction.docChanged) {
      docVersion.value += 1;
    }
  },
  onUpdate: () => {
    if (applyingRemoteDoc || showAgentOverlay.value) return;
    markLocalDirtyAndScheduleSave();
  },
});

async function refreshPreview() {
  if (!article.value) return;
  const boundId = article.value.id;
  const seq = ++previewRequestSeq;
  const prevScrollTop = phoneViewportRef.value?.scrollTop ?? 0;
  previewLoading.value = true;
  previewError.value = "";
  try {
    const data = await api.getPreview(boundId);
    if (seq !== previewRequestSeq || article.value?.id !== boundId) return;
    previewData.value = data;
    void nextTick(() => {
      if (phoneViewportRef.value && prevScrollTop > 0) {
        phoneViewportRef.value.scrollTop = prevScrollTop;
      }
    });
  } catch (e) {
    if (seq !== previewRequestSeq || article.value?.id !== boundId) return;
    previewError.value = e instanceof ApiError ? e.message : "预览刷新失败，请稍后重试";
  } finally {
    if (seq === previewRequestSeq) {
      previewLoading.value = false;
    }
  }
}

function captureBaselineSnapshot(art: ArticleDetail, docOverride?: Record<string, unknown>): ArticleSnapshotForMerge {
  return {
    title: art.title,
    titleEn: art.titleEn,
    author: art.author,
    document: JSON.parse(JSON.stringify(docOverride ?? art.document)) as Record<string, unknown>,
  };
}

function applyArticleState(next: ArticleDetail, syncEditorContent = true) {
  article.value = next;
  titleInput.value = next.title;
  titleEnInput.value = next.titleEn;
  authorInput.value = next.author;
  conflictMessage.value = "";
  pendingMergedRemote.value = null;
  savedChangeSeq = localChangeSeq;
  saveStatus.value = "saved";
  lastSyncedSnapshot = captureBaselineSnapshot(next);
  pruneExpandedPairIds(next.document);
  if (syncEditorContent && editor.value) {
    applyingRemoteDoc = true;
    replaceMainDocWithoutHistory(editor.value, next.document);
    applyingRemoteDoc = false;
    docVersion.value += 1;
    syncViewPluginState();
  }
  nextTick(() => syncTitleHeights());
  refreshPreview();
}

async function loadArticle() {
  const id = String(route.params.id || "");
  if (!id) return;
  if (loadedArticleId && loadedArticleId !== id && article.value && article.value.id === loadedArticleId) {
    await flushAllPendingBeforeAction("切换稿件前", true);
  }
  const seq = ++loadRequestSeq;
  pollRequestSeq += 1;
  if (loadedArticleId !== id) {
    loadedArticleId = id;
    activeEnBlockId.value = null;
    enSubComposing.value = false;
    dirtyBlockDrafts.value = new Set();
    pendingMergedRemote.value = null;
    expandedPairIds.value = new Set();
    editorViewMode.value = "zh";
    appliedLayoutByJob.value = {};
    unlockToastedJobId.value = null;
    stage2CardsExpanded.value = false;
    stage2StepsExpanded.value = false;
    pacingPanelExpanded.value = false;
    previewExpanded.value = false;
    previewData.value = null;
    previewError.value = "";
    localChangeSeq = 0;
    savedChangeSeq = 0;
    lastSyncedSnapshot = null;
  }
  stopJobPolling();
  stopImageGenPolling();
  jobPollErrorCount = 0;
  jobPollFailed.value = false;
  articleRefreshFailed.value = false;
  layoutSyncFailed.value = false;
  completedSyncFailed.value = false;
  showDoneSummary.value = false;
  doneDiffStats.value = null;
  overlayDismissedJobId.value = null;
  loading.value = true;
  try {
    const data = await api.getArticle(id);
    if (seq !== loadRequestSeq || String(route.params.id || "") !== id) return;
    // 仅历史 paired 稿读取会话编辑视图偏好；zh_then_en 强制锁定上半区中文、下半区英文
    editorViewMode.value = data.readingLayout === "paired" ? readArticleViewMode(id) : "zh";
    try {
      window.localStorage.setItem(LAST_OPENED_ARTICLE_KEY, data.id);
    } catch {
      // ignore storage restriction
    }

    // 首次打开带有 activeJob 时先确定任务状态与可编辑性，避免先露出可编辑旧稿再锁回去
    const activeJobId = data.activeJob ? String((data.activeJob as Record<string, unknown>).id || "") : "";
    let initialJob: JobStatusResponse | null = null;
    if (activeJobId) {
      try {
        initialJob = await api.getJob(activeJobId);
        if (seq !== loadRequestSeq || String(route.params.id || "") !== id) return;
      } catch {
        initialJob = null;
      }
    }

    jobStatus.value = initialJob;
    applyArticleState(data, true);
    if (initialJob && !initialJob.invalidated) {
      const isLegacy = initialJob.planDone === undefined && (initialJob.stage === "cards" || initialJob.stage === "done");
      if ((initialJob.planDone && data.revision >= (initialJob.layoutRevision ?? 0)) || isLegacy) {
        appliedLayoutByJob.value = { ...appliedLayoutByJob.value, [initialJob.id]: data.revision };
        unlockToastedJobId.value = initialJob.id;
      }
    }

    loading.value = false;
    await nextTick();
    if (seq !== loadRequestSeq || String(route.params.id || "") !== id) return;
    if (editor.value && article.value) {
      applyingRemoteDoc = true;
      replaceMainDocWithoutHistory(editor.value, article.value.document);
      applyingRemoteDoc = false;
      docVersion.value += 1;
      syncViewPluginState();
    }
    syncTitleHeights();
    if (activeJobId) {
      if (initialJob && (initialJob.status === "queued" || initialJob.status === "running")) {
        jobPollTimer = window.setTimeout(() => pollJob(activeJobId), 1500);
      } else if (!initialJob) {
        await pollJob(activeJobId, true);
      }
    } else {
      jobStatus.value = null;
    }
    ensureImageGenPolling();

    // 消费来自首页的一次性直达意图（如 ?action=review），并立即清理 query 防止刷新重复弹窗
    const routeAction = typeof route.query.action === "string" ? route.query.action : "";
    if (routeAction) {
      const cleanQuery = { ...route.query };
      delete cleanQuery.action;
      void router.replace({ path: route.path, query: cleanQuery });
      if (!showAgentOverlay.value) {
        if (routeAction === "review") {
          const target = findCardByPriority(["pending-adopt"]);
          if (target) openDrawerForCard(target);
        } else if (routeAction === "fix-card") {
          const target = findCardByPriority(["failed", "stale", "pending"]);
          if (target) openDrawerForCard(target);
        } else if (routeAction === "preflight") {
          void openPreflight();
        }
      }
    }
  } catch (e) {
    if (seq !== loadRequestSeq) return;
    loading.value = false;
    ui.showToast(e instanceof ApiError ? e.message : "加载稿件失败");
    router.push("/");
  }
}

function stopImageGenPolling() {
  if (imageGenPollTimer !== undefined) {
    window.clearTimeout(imageGenPollTimer);
    imageGenPollTimer = undefined;
  }
}

function cardLabel(card: CardItem): string {
  return card.isCover ? "封面" : `图 ${String(card.cardNumber).padStart(2, "0")}`;
}

function cardProgressState(c: CardItem): CardProgressState {
  const activeJs =
    jobStatus.value &&
    !jobStatus.value.invalidated &&
    (jobStatus.value.status === "queued" || jobStatus.value.status === "running")
      ? jobStatus.value
      : null;
  const jobCardMeta =
    jobStatus.value && !jobStatus.value.invalidated ? jobStatus.value.cards?.[c.id] || null : null;

  // Stage 3 写提示词独立状态（与真实生图严格区分，任务结束/失效后绝不残留）
  if (activeJs && jobCardMeta?.status === "pending") {
    return jobCardMeta.startedAt ? "prompt-writing" : "prompt-queued";
  }

  if (!c.isCover && readingLayout.value === "zh_then_en") {
    const isSplitPromptReady =
      c.splitPromptStatus?.status === "ready" ||
      Boolean(
        c.variants?.zh?.prompt?.trim() &&
          c.variants?.en?.prompt?.trim() &&
          !c.splitPromptStatus?.needsRepair,
      );
    const langs = (["zh", "en"] as const).map((l) => {
      const v = c.variants?.[l];
      const vg = v?.latestGeneration;
      const sg = suggestStore.getEntry(c.id, l);
      if (sg?.status === "revising" || vg?.status === "queued" || vg?.status === "running") return "generating" as const;
      if (vg?.isPendingAdopt && vg?.asset) return "pending-adopt" as const;
      if (v?.state === "failed" || vg?.status === "failed" || sg?.status === "error") return "failed" as const;
      if (v?.state === "stale") return "stale" as const;
      if (v?.state === "adopted" && v?.imageUrl) return "adopted" as const;
      return "pending" as const;
    });
    if (langs.includes("generating")) return "generating";
    if (langs.includes("pending-adopt")) return "pending-adopt";
    if (langs.includes("failed") || (jobCardMeta?.status === "failed" && !isSplitPromptReady)) return "failed";
    if (langs.includes("stale")) return "stale";
    if (langs.every((s) => s === "adopted")) return "adopted";
    return "pending";
  }
  const g = c.latestGeneration;
  const s = suggestStore.getEntry(c.id);
  const hasJobPromptFailed = jobCardMeta?.status === "failed" && !c.prompt?.trim();
  if (s?.status === "revising" || g?.status === "queued" || g?.status === "running") return "generating";
  if (g?.isPendingAdopt && g?.asset) return "pending-adopt";
  if (c.state === "failed" || g?.status === "failed" || s?.status === "error" || hasJobPromptFailed) return "failed";
  if (c.state === "stale") return "stale";
  if (c.state === "adopted" && c.imageUrl) return "adopted";
  return "pending";
}

function cardProgressLabel(c: CardItem): string {
  const st = cardProgressState(c);
  if (st === "prompt-writing") return "写提示词中";
  if (st === "prompt-queued") return "等待写提示词";
  if (!c.isCover && readingLayout.value === "zh_then_en") {
    if (suggestStore.getEntry(c.id, "zh")?.status === "revising" || suggestStore.getEntry(c.id, "en")?.status === "revising") {
      return "改图中";
    }
  } else if (suggestStore.getEntry(c.id)?.status === "revising") {
    return "改图中";
  }
  if (st === "generating") return "生图中";
  if (st === "pending-adopt") return "待核对";
  if (st === "stale") return "待核对变更";
  if (st === "adopted") return "已采用";
  if (st === "failed") return "失败";
  return "待制作";
}

function jumpToCard(c: CardItem) {
  cardNavOpen.value = false;
  const targetLang: ImageLanguage = !c.isCover && readingLayout.value === "zh_then_en" ? "zh" : "bilingual";
  locateInEditor(c.id, false, targetLang);
  locateInPreview(c.id, targetLang);
  drawImageLanguage.value = targetLang;
  drawCardId.value = c.id;
}

function patchCardGenerations(items: CardImageGeneration[]) {
  if (!article.value || !items.length) return;
  const byKey = new Map(items.map((it) => [`${it.cardId}:${it.imageLanguage || "bilingual"}`, it]));
  let changed = false;
  let previewNeedsRefresh = false;
  const nextCards = article.value.cards.map((c) => {
    let updatedCard = c;
    const biIncoming = byKey.get(`${c.id}:bilingual`);
    if (biIncoming) {
      const prev = c.latestGeneration;
      const prevStatus = prev?.status;
      if (
        prevStatus !== biIncoming.status ||
        prev?.assetId !== biIncoming.assetId ||
        prev?.isPendingAdopt !== biIncoming.isPendingAdopt
      ) {
        previewNeedsRefresh = true;
      }
      if (prevStatus === "queued" || prevStatus === "running") {
        if (biIncoming.status === "completed") {
          ui.showToast(`${cardLabel(c)} AI 生图完成，可在预览或槽位核对采用`);
        } else if (biIncoming.status === "failed") {
          ui.showToast(`${cardLabel(c)} AI 生图失败，可重试或改用手动上传`);
        }
      }
      changed = true;
      updatedCard = { ...updatedCard, latestGeneration: biIncoming };
    }
    if (!c.isCover && updatedCard.variants) {
      const nextVariants = { ...updatedCard.variants };
      let variantChanged = false;
      for (const lang of ["zh", "en"] as const) {
        const inc = byKey.get(`${c.id}:${lang}`);
        const curVar = nextVariants[lang];
        if (!inc || !curVar) continue;
        const prev = curVar.latestGeneration;
        const prevStatus = prev?.status;
        if (
          prevStatus !== inc.status ||
          prev?.assetId !== inc.assetId ||
          prev?.isPendingAdopt !== inc.isPendingAdopt
        ) {
          previewNeedsRefresh = true;
        }
        if (prevStatus === "queued" || prevStatus === "running") {
          const langTag = lang === "zh" ? "中文版" : "英文版";
          if (inc.status === "completed") {
            ui.showToast(`${cardLabel(c)}（${langTag}）AI 生图完成，可核对采用`);
          } else if (inc.status === "failed") {
            ui.showToast(`${cardLabel(c)}（${langTag}）AI 生图失败，可重试或上传`);
          }
        }
        nextVariants[lang] = { ...curVar, latestGeneration: inc };
        variantChanged = true;
        changed = true;
      }
      if (variantChanged) {
        updatedCard = { ...updatedCard, variants: nextVariants };
      }
    }
    return updatedCard;
  });
  if (changed) {
    article.value = { ...article.value, cards: nextCards };
  }
  if (previewNeedsRefresh) {
    refreshPreview();
  }
}

async function pollImageGenerations() {
  stopImageGenPolling();
  if (!article.value) return;
  const articleId = article.value.id;
  try {
    const res = await api.listArticleImageGenerations(articleId);
    if (article.value?.id !== articleId) return;
    patchCardGenerations(res.items);
  } catch {
    // keep polling gracefully on transient error
  }
  if (activeImageGenCount.value > 0) {
    imageGenPollTimer = window.setTimeout(pollImageGenerations, 1800);
  }
}

function ensureImageGenPolling() {
  if (activeImageGenCount.value > 0 && imageGenPollTimer === undefined) {
    imageGenPollTimer = window.setTimeout(pollImageGenerations, 1500);
  }
}

async function triggerCardImageGen(card: CardItem, promptOverride?: string, imageLanguage?: ImageLanguage) {
  if (!ui.auth.aiImageConfigured) {
    ui.showToast("服务端尚未配置 AI 生图模型，请使用手动上传");
    return;
  }
  const targetLang: ImageLanguage =
    card.isCover || readingLayout.value !== "zh_then_en" ? "bilingual" : imageLanguage || "zh";
  const basePrompt =
    targetLang === "zh"
      ? card.variants?.zh?.prompt || ""
      : targetLang === "en"
        ? card.variants?.en?.prompt || ""
        : card.prompt || "";
  const effectivePrompt = (promptOverride ?? basePrompt).trim();
  const jmeta = jobStatus.value && !jobStatus.value.invalidated ? jobStatus.value.cards?.[card.id] : undefined;
  if (!effectivePrompt || (targetLang === "bilingual" && jmeta && jmeta.status !== "done")) {
    ui.showToast("该卡提示词尚未就绪，暂不能发起生图");
    return;
  }
  try {
    const gen = await api.generateCardImage(card.id, promptOverride, targetLang);
    patchCardGenerations([gen]);
    ui.showToast(`已启动「${cardLabel(card)}」AI 生图，请稍候…`);
    ensureImageGenPolling();

    // 消费来自首页的一次性直达意图（如 ?action=review），并立即清理 query 防止刷新重复弹窗
    const routeAction = typeof route.query.action === "string" ? route.query.action : "";
    if (routeAction) {
      const cleanQuery = { ...route.query };
      delete cleanQuery.action;
      void router.replace({ path: route.path, query: cleanQuery });
      if (!showAgentOverlay.value) {
        if (routeAction === "review") {
          const target = findCardByPriority(["pending-adopt"]);
          if (target) openDrawerForCard(target);
        } else if (routeAction === "fix-card") {
          const target = findCardByPriority(["failed", "stale", "pending"]);
          if (target) openDrawerForCard(target);
        } else if (routeAction === "preflight") {
          void openPreflight();
        }
      }
    }
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "启动 AI 生图失败");
  }
}

async function triggerBatchImageGen() {
  if (!article.value || batchGenerating.value) return;
  batchGenerating.value = true;
  try {
    const res = await api.generateArticleImages(article.value.id);
    patchCardGenerations(res.items);
    if (res.startedCount > 0) {
      ui.showToast(`已启动 ${res.startedCount} 张待配图的 AI 自动生图，完成后会逐张点亮`);
      ensureImageGenPolling();
    } else {
      ui.showToast("当前没有需要新启动的待配图卡片");
    }
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "批量生图启动失败");
  } finally {
    batchGenerating.value = false;
  }
}

// ---------------------------------------------------------------------------
// M2 分区双图准备、分轨批量生图与表格/列表英文补译
// ---------------------------------------------------------------------------

const preparingSplitPrompts = ref(false);
const batchGeneratingSplitLang = ref<SplitImageLanguage | null>(null);
const pendingSplitBatchOp = ref<Record<SplitImageLanguage, { signature: string; operationId: string } | null>>({
  zh: null,
  en: null,
});

const bodyActiveCards = computed(() => allActiveCards.value.filter((c) => !c.isCover));

function cardHasValidManifest(c: CardItem): boolean {
  if (c.splitPromptStatus) {
    return c.splitPromptStatus.status === "ready";
  }
  const fm = c.factManifest as Record<string, unknown> | undefined;
  const bp = fm?.blueprint as Record<string, unknown> | undefined;
  return Boolean(bp && Array.isArray(bp.facts) && bp.facts.length > 0);
}

function getSplitBatchEligibleCards(lang: SplitImageLanguage): CardItem[] {
  return bodyActiveCards.value.filter((c) => {
    if (!cardHasValidManifest(c)) return false;
    const v = c.variants?.[lang];
    if (!v || !String(v.prompt || "").trim()) return false;
    const sharedPv = c.sharedPlanVersion || 1;
    if ((v.sharedPlanVersion || 0) !== sharedPv) return false;
    if (v.state === "adopted" && v.assetId) return false;
    const g = v.latestGeneration;
    if (g && (g.status === "queued" || g.status === "running" || g.isPendingAdopt)) return false;
    return true;
  });
}

const eligibleSplitZhCards = computed(() => getSplitBatchEligibleCards("zh"));
const eligibleSplitEnCards = computed(() => getSplitBatchEligibleCards("en"));

// 由服务端权威 splitPromptStatus 驱动待修复列表（仅缺变体/缺有效提示词/共享蓝图过期；局部改图 stale 不重做两轨）
const splitRepairableCards = computed(() =>
  bodyActiveCards.value.filter((c) => {
    if (c.splitPromptStatus) {
      return c.splitPromptStatus.needsRepair;
    }
    if (!cardHasValidManifest(c)) return true;
    const sharedPv = c.sharedPlanVersion || 1;
    const zhOk = Boolean(c.variants?.zh?.prompt?.trim() && (c.variants.zh.sharedPlanVersion || 0) === sharedPv);
    const enOk = Boolean(c.variants?.en?.prompt?.trim() && (c.variants.en.sharedPlanVersion || 0) === sharedPv);
    return !(zhOk && enOk);
  }),
);

const splitManualConflictCards = computed(() =>
  bodyActiveCards.value.filter((c) => Boolean(c.splitPromptStatus?.manualConflict)),
);

function genSplitOperationId(lang: SplitImageLanguage): string {
  const rnd =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().replaceAll("-", "").slice(0, 12)
      : `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
  return `batch-${lang}-${rnd}`;
}

async function triggerRepairSplitPrompts() {
  if (!article.value || preparingSplitPrompts.value || isAiRunning.value) return;
  const targetCards = splitRepairableCards.value;
  if (!targetCards.length) {
    ui.showToast("当前所有正文卡的分图提示词均已就绪");
    return;
  }
  if (!ui.auth.aiConfigured) {
    ui.showToast("请先在后台管理中配置文本 AI 模型后再修复分图提示词");
    return;
  }
  const savedOk = await flushAllPendingBeforeAction("修复分图提示词前");
  if (!savedOk || !article.value) return;
  preparingSplitPrompts.value = true;
  try {
    const res = await api.prepareSplitPrompts(
      article.value.id,
      article.value.revision,
      targetCards.map((c) => c.id),
    );
    const refreshed = await api.getArticle(article.value.id);
    applyArticleState(refreshed, false);
    // 清理对应卡片在旧 partial_failed jobStatus.cards 中残留的失败 meta，避免修复后仍显示旧失败徽标
    if (jobStatus.value && jobStatus.value.articleId === refreshed.id && jobStatus.value.cards) {
      const nextJobCards = { ...jobStatus.value.cards };
      let jobCardsChanged = false;
      for (const it of res.items) {
        if ((it.status === "prepared" || it.status === "unchanged") && nextJobCards[it.cardId]?.status === "failed") {
          nextJobCards[it.cardId] = { ...nextJobCards[it.cardId], status: "done", error: "" };
          jobCardsChanged = true;
        }
      }
      if (jobCardsChanged) {
        const activeEntries = Object.values(nextJobCards).filter((m) => m.status !== "removed");
        const nextPromptsDone = activeEntries.filter((m) => m.status === "done").length;
        jobStatus.value = {
          ...jobStatus.value,
          cards: nextJobCards,
          promptsDone: nextPromptsDone,
        };
      }
    }
    const preparedCount = res.items.filter((it) => it.status === "prepared").length;
    const unchangedCount = res.items.filter((it) => it.status === "unchanged").length;
    if (preparedCount > 0) {
      ui.showToast(`已修复 ${preparedCount} 张卡的中英分图提示词（0 次付费生图）`);
    } else {
      ui.showToast(`全部 ${unchangedCount} 张卡片的分图提示词均已就绪`);
    }
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "修复分图提示词失败");
  } finally {
    preparingSplitPrompts.value = false;
  }
}

async function triggerSplitBatchGenerate(lang: SplitImageLanguage) {
  if (!article.value || batchGeneratingSplitLang.value) return;
  if (!ui.auth.aiImageConfigured) {
    ui.showToast("请先在后台管理中配置 AI 生图模型后再发起批量生图");
    return;
  }
  const targets = lang === "zh" ? eligibleSplitZhCards.value : eligibleSplitEnCards.value;
  if (!targets.length) {
    return;
  }
  const langLabel = lang === "zh" ? "中文图 (ZH)" : "英文图 (EN)";
  const numsText = targets.map((c) => `图 ${String(c.cardNumber).padStart(2, "0")}`).join("、");
  const confirmed = window.confirm(
    `确认发起「批量生成${langLabel}」吗？\n\n本次预计调用付费生图：${targets.length} 张\n目标卡片：${numsText}\n\n（已采用、在途及待核对候选卡片会自动跳过，生成结果需人工核对后采用）`,
  );
  if (!confirmed) return;

  const savedOk = await flushAllPendingBeforeAction(`发起批量生成${langLabel}前`);
  if (!savedOk || !article.value) return;
  batchGeneratingSplitLang.value = lang;
  const cardIds = targets.map((c) => c.id);
  const signature = `${article.value.id}:${article.value.revision}:${lang}:${cardIds.join(",")}`;
  const existingPending = pendingSplitBatchOp.value[lang];
  const opId =
    existingPending && existingPending.signature === signature
      ? existingPending.operationId
      : genSplitOperationId(lang);
  pendingSplitBatchOp.value[lang] = { signature, operationId: opId };
  try {
    const res = await api.batchGenerateImages(article.value.id, {
      revision: article.value.revision,
      operationId: opId,
      imageLanguage: lang,
      cardIds,
    });
    pendingSplitBatchOp.value[lang] = null;
    const gens = await api.listArticleImageGenerations(article.value.id);
    patchCardGenerations(gens.items);
    if (res.queued.length > 0) {
      ui.showToast(
        `已启动 ${res.queued.length} 张${langLabel}生图任务${res.skipped.length ? `（自动跳过 ${res.skipped.length} 张）` : ""}`,
      );
      ensureImageGenPolling();
    } else {
      ui.showToast(`本次无可新入队的${langLabel}任务（跳过 ${res.skipped.length} 张）`);
    }
  } catch (e) {
    if (e instanceof ApiError && e.status >= 400 && e.status < 500) {
      pendingSplitBatchOp.value[lang] = null;
    }
    ui.showToast(e instanceof ApiError ? e.message : `批量生成${langLabel}失败`);
  } finally {
    batchGeneratingSplitLang.value = null;
  }
}

// ---------------------------------------------------------------------------
// 方式 A：下半区英文投影、子视图桥接、跨区互跳与串行保存队列
// ---------------------------------------------------------------------------

type SplitEnBlock =
  | {
      kind: "heading";
      key: string;
      id: string;
      level: number;
      enNodeJson: Record<string, unknown>;
      enContentSig: string;
    }
  | {
      kind: "pair";
      key: string;
      id: string;
      tag: string;
      enNodeJson: Record<string, unknown>;
      enContentSig: string;
    }
  | {
      kind: "group";
      key: string;
      id: string;
      groupId: string;
      cards: CardItem[];
      afterEn: string;
    }
  | {
      kind: "table";
      key: string;
      id: string;
      headers: string[];
      rows: string[][];
      headersEn: string[] | null;
      rowsEn: string[][] | null;
      enSourceHash: string | null;
      enNeedsReview: boolean;
    }
  | {
      kind: "list";
      key: string;
      id: string;
      listType: "bulletList" | "orderedList";
      start: number;
      zhMatrix: ListSegmentInfo[][];
      enItems: string[][] | string[] | null;
      enSourceHash: string | null;
      enNeedsReview: boolean;
      complexReason: string;
    }
  | {
      kind: "orig";
      key: string;
      id: string;
      assetId: string | null;
      enAssetId: string | null;
      enPolicy: OriginalImageEnPolicy;
      enSteps: string;
      captionZh: string;
      captionEn: string;
      sourceLanguage: OriginalImageSourceLanguage;
    }
  | {
      kind: "code";
      key: string;
      id: string;
      language: string;
      codeText: string;
    }
  | {
      kind: "hr";
      key: string;
      id: string;
    };

function inspectListNodeForSplit(node: Record<string, unknown>): {
  zhMatrix: ListSegmentInfo[][];
  complexReason: string;
} {
  const items = (node.content as Record<string, unknown>[]) || [];
  let complexReason = "";
  const zhMatrix: ListSegmentInfo[][] = [];
  for (const li of items) {
    const blocks = (li.content as Record<string, unknown>[]) || [];
    const paraBlocks = blocks.filter((b) => b.type === "paragraph");
    const hasNested = blocks.some((b) => b.type === "bulletList" || b.type === "orderedList" || b.type !== "paragraph");
    if (hasNested) {
      complexReason = "包含嵌套子列表或非段落块";
    } else if (paraBlocks.length !== 1) {
      complexReason = "包含多段落列表项";
    }
    const row: ListSegmentInfo[] = [];
    for (const p of paraBlocks) {
      for (const inl of (p.content as Record<string, unknown>[]) || []) {
        if (inl.type === "text") {
          const marks = (inl.marks as Array<{ type: string; attrs?: Record<string, unknown> }>) || [];
          const linkMark = marks.find((m) => m.type === "link");
          const codeMark = marks.find((m) => m.type === "code");
          row.push({
            text: String(inl.text || ""),
            isBold: marks.some((m) => m.type === "bold"),
            isItalic: marks.some((m) => m.type === "italic"),
            isUnderline: marks.some((m) => m.type === "underline"),
            isHighlight: marks.some((m) => m.type === "highlight"),
            isLink: Boolean(linkMark),
            href: linkMark ? String(linkMark.attrs?.href || "") : undefined,
            isCode: Boolean(codeMark),
          });
        }
      }
    }
    zhMatrix.push(row.length ? row : [{ text: "" }]);
  }
  return { zhMatrix, complexReason };
}

const splitEnBlocks = computed<SplitEnBlock[]>(() => {
  void docVersion.value;
  if (!isSplitLayout.value || !article.value) return [];
  const docJson = editor.value
    ? (editor.value.getJSON() as { content?: Record<string, unknown>[] })
    : (article.value.document as { content?: Record<string, unknown>[] });
  const nodes = docJson?.content || [];
  const groupById = new Map(article.value.groups.filter((g) => !g.restored).map((g) => [g.id, g]));
  const cardById = new Map(article.value.cards.map((c) => [c.id, c]));

  const out: SplitEnBlock[] = [];
  let hrSeq = 0;
  for (const node of nodes) {
    const ntype = String(node.type || "");
    const attrs = (node.attrs || {}) as Record<string, unknown>;
    if (ntype === "bilingualHeading") {
      const id = String(attrs.id || "");
      const ch = (node.content as Record<string, unknown>[]) || [];
      const enNode = ch.find((c) => c.type === "enHeading") || { type: "enHeading", content: [] };
      out.push({
        kind: "heading",
        key: `h:${id}`,
        id,
        level: Number(attrs.level || 2),
        enNodeJson: enNode,
        enContentSig: JSON.stringify(enNode.content ?? []),
      });
    } else if (ntype === "bilingualPair") {
      const id = String(attrs.pairId || "");
      const ch = (node.content as Record<string, unknown>[]) || [];
      const enNode = ch.find((c) => c.type === "enParagraph") || { type: "enParagraph", content: [] };
      out.push({
        kind: "pair",
        key: `p:${id}`,
        id,
        tag: String(attrs.tag || "p"),
        enNodeJson: enNode,
        enContentSig: JSON.stringify(enNode.content ?? []),
      });
    } else if (ntype === "figureGroupSlot") {
      const gid = String(attrs.groupId || "");
      const grp = groupById.get(gid);
      if (grp) {
        const cards = grp.cardIds
          .map((cid) => cardById.get(cid))
          .filter((c): c is CardItem => Boolean(c));
        out.push({
          kind: "group",
          key: `g:${gid}`,
          id: gid,
          groupId: gid,
          cards,
          afterEn: grp.afterEn || "",
        });
      }
    } else if (ntype === "protectedTable") {
      const id = String(attrs.id || "");
      out.push({
        kind: "table",
        key: `t:${id}`,
        id,
        headers: ((attrs.headers as string[]) || []).map((x) => String(x ?? "")),
        rows: ((attrs.rows as string[][]) || []).map((r) => (Array.isArray(r) ? r.map((c) => String(c ?? "")) : [])),
        headersEn: Array.isArray(attrs.headersEn) ? (attrs.headersEn as unknown[]).map((x) => String(x ?? "")) : null,
        rowsEn: Array.isArray(attrs.rowsEn)
          ? (attrs.rowsEn as unknown[][]).map((r) => (Array.isArray(r) ? r.map((x) => String(x ?? "")) : []))
          : null,
        enSourceHash: typeof attrs.enSourceHash === "string" ? attrs.enSourceHash : null,
        enNeedsReview: Boolean(attrs.enNeedsReview),
      });
    } else if (ntype === "bulletList" || ntype === "orderedList") {
      const id = String(attrs.id || "");
      const { zhMatrix, complexReason } = inspectListNodeForSplit(node);
      out.push({
        kind: "list",
        key: `l:${id}`,
        id,
        listType: ntype,
        start: ntype === "orderedList" ? Number(attrs.start || 1) : 1,
        zhMatrix,
        enItems: (attrs.enItems as string[][] | string[] | null | undefined) ?? null,
        enSourceHash: typeof attrs.enSourceHash === "string" ? attrs.enSourceHash : null,
        enNeedsReview: Boolean(attrs.enNeedsReview),
        complexReason,
      });
    } else if (ntype === "originalImage") {
      const id = String(attrs.id || "");
      const rawPolicy = String(attrs.enPolicy || "pending");
      const enPolicy: OriginalImageEnPolicy =
        rawPolicy === "en_screenshot" || rawPolicy === "neutral_reuse" || rawPolicy === "en_steps"
          ? rawPolicy
          : "pending";
      const rawSrcLang = String(attrs.sourceLanguage || "unknown");
      const sourceLanguage: OriginalImageSourceLanguage =
        rawSrcLang === "neutral" || rawSrcLang === "zh_ui" ? rawSrcLang : "unknown";
      out.push({
        kind: "orig",
        key: `o:${id}`,
        id,
        assetId: (attrs.assetId as string | null) || null,
        enAssetId: (attrs.enAssetId as string | null) || null,
        enPolicy,
        enSteps: String(attrs.enSteps || ""),
        captionZh: String(attrs.captionZh || attrs.alt || ""),
        captionEn: String(attrs.captionEn || ""),
        sourceLanguage,
      });
    } else if (ntype === "protectedCodeBlock") {
      const id = String(attrs.id || "");
      const ch = (node.content as Record<string, unknown>[]) || [];
      const codeText = ch.map((c) => String(c.text || "")).join("");
      out.push({
        kind: "code",
        key: `c:${id}`,
        id,
        language: String(attrs.language || ""),
        codeText,
      });
    } else if (ntype === "horizontalRule") {
      hrSeq += 1;
      out.push({ kind: "hr", key: `hr:${hrSeq}`, id: `hr_${hrSeq}` });
    }
  }
  return out;
});

const editableEnBlockIds = computed(() =>
  splitEnBlocks.value.filter((b) => b.kind === "heading" || b.kind === "pair").map((b) => b.id),
);

function setEnSubRef(blockId: string, inst: unknown) {
  if (inst) {
    enSubRefs.set(blockId, inst as InstanceType<typeof SplitEnBlockEditor>);
  } else {
    enSubRefs.delete(blockId);
  }
}

function activateEnBlock(blockId: string) {
  if (showAgentOverlay.value) return;
  if (activeEnBlockId.value !== blockId) {
    if (activeEnBlockId.value) {
      enSubRefs.get(activeEnBlockId.value)?.commitAndFlush();
    }
    closeMainHistoryGroup(editor.value);
    activeEnBlockId.value = blockId;
  }
}

function deactivateEnBlock(blockId: string) {
  if (activeEnBlockId.value === blockId) {
    closeMainHistoryGroup(editor.value);
    activeEnBlockId.value = null;
  }
}

function moveEnBlockFocus(currentId: string, delta: 1 | -1) {
  const ids = editableEnBlockIds.value;
  const idx = ids.indexOf(currentId);
  if (idx < 0) return;
  const nextId = ids[idx + delta];
  if (nextId) {
    activateEnBlock(nextId);
  }
}

function isInlineMarkActive(markName: "bold" | "highlight" | "underline" | "code"): boolean {
  void enSubSelTick.value;
  if (isSplitLayout.value && activeEnBlockId.value) {
    const sub = enSubRefs.get(activeEnBlockId.value);
    if (sub) return sub.isSubMarkActive(markName);
  }
  return Boolean(editor.value?.isActive(markName));
}

function toggleInlineMark(markName: "bold" | "highlight" | "underline" | "code") {
  if (showAgentOverlay.value) return;
  if (isSplitLayout.value && activeEnBlockId.value) {
    const sub = enSubRefs.get(activeEnBlockId.value);
    if (sub) {
      sub.toggleSubMark(markName);
      return;
    }
  }
  if (!editor.value) return;
  const chain = editor.value.chain().focus();
  if (markName === "bold") chain.toggleBold().run();
  else if (markName === "highlight") chain.toggleHighlight().run();
  else if (markName === "underline") chain.toggleUnderline().run();
  else if (markName === "code") chain.toggleCode().run();
}

function triggerUndo() {
  if (showAgentOverlay.value || !editor.value) return;
  if (activeEnBlockId.value) {
    enSubRefs.get(activeEnBlockId.value)?.commitAndFlush();
  }
  editor.value.commands.undo();
}

function triggerDeleteWholePair() {
  if (showAgentOverlay.value || !editor.value || activeEnBlockId.value) return;
  const res = deleteCurrentBilingualBlock(editor.value);
  if (!res.deleted) {
    ui.showToast("请将光标放在可删除的中文正文段落或章节标题内（至少保留一段正文）");
    return;
  }
  ui.showToast(
    res.hadEn
      ? `已整对删除该${res.label}（含对应英文），可按 Ctrl+Z 撤销`
      : `已删除该${res.label}，可按 Ctrl+Z 撤销`,
  );
}

function scrollBehaviorPref(): ScrollBehavior {
  try {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return "auto";
  } catch {
    // ignore matchMedia restriction
  }
  return "smooth";
}

function registerJumpEl(
  articleId: string,
  lang: SplitImageLanguage,
  kind: JumpBlockKind,
  id: string,
  el: HTMLElement | null,
) {
  const key = `${articleId}:${lang}:${kind}:${id}`;
  if (el) {
    jumpRegistry.set(key, el);
  } else {
    jumpRegistry.delete(key);
  }
}

function resolveJumpElement(lang: SplitImageLanguage, kind: JumpBlockKind, id: string): HTMLElement | null {
  const aid = article.value?.id || "";
  const regKey = `${aid}:${lang}:${kind}:${id}`;
  const registered = jumpRegistry.get(regKey);
  if (registered && registered.isConnected) return registered;

  if (lang === "zh") {
    if (kind === "pair") {
      return document.querySelector(`.ProseMirror [data-pair-id="${id}"]`) as HTMLElement | null;
    }
    if (kind === "heading") {
      return document.querySelector(`.ProseMirror [data-heading-id="${id}"]`) as HTMLElement | null;
    }
    if (kind === "card") {
      return document.getElementById(`card-slot-zh-${id}`) || document.getElementById(`card-slot-${id}`);
    }
    if (kind === "table") return document.getElementById(`node-${id}`);
    if (kind === "orig") return document.getElementById(`orig-img-${id}`);
    if (kind === "list" && editor.value) {
      let listOrdinal = -1;
      let cur = 0;
      editor.value.state.doc.forEach((child) => {
        if (child.type.name === "bulletList" || child.type.name === "orderedList") {
          if (String(child.attrs.id || "") === id) listOrdinal = cur;
          cur += 1;
        }
      });
      if (listOrdinal >= 0) {
        const lists = document.querySelectorAll<HTMLElement>(".ProseMirror > ul, .ProseMirror > ol");
        return lists[listOrdinal] || null;
      }
    }
  } else {
    if (kind === "pair" || kind === "heading") return document.getElementById(`en-block-${id}`);
    if (kind === "card") return document.getElementById(`card-slot-en-${id}`);
    if (kind === "table") return document.getElementById(`en-table-${id}`);
    if (kind === "list") return document.getElementById(`en-list-${id}`);
    if (kind === "orig") return document.getElementById(`en-orig-${id}`);
  }
  return null;
}

function jumpToTarget(
  lang: SplitImageLanguage,
  kind: JumpBlockKind,
  id: string,
  opts?: { activateEn?: boolean; focusTarget?: boolean },
) {
  if (previewExpanded.value) {
    togglePreviewExpanded(false);
  }
  mobileTab.value = "edit";
  void nextTick(() => {
    const el = resolveJumpElement(lang, kind, id);
    if (!el) return;
    el.scrollIntoView({ behavior: scrollBehaviorPref(), block: "center" });
    flashingTarget.value = { lang, kind, id };
    if (kind === "card" && !isSplitLayout.value) flashingCardId.value = id;
    window.clearTimeout(flashTimer);
    flashTimer = window.setTimeout(() => {
      flashingTarget.value = null;
      if (flashingCardId.value === id) flashingCardId.value = null;
    }, 1400);
    if (opts?.activateEn && lang === "en" && (kind === "pair" || kind === "heading")) {
      activateEnBlock(id);
    } else if (opts?.focusTarget) {
      const focusable = el.matches("[tabindex], button, input, textarea")
        ? el
        : el.querySelector<HTMLElement>("[tabindex], button, input, textarea");
      focusable?.focus({ preventScroll: true });
    }
  });
}

function handleBlockDraftStateChange(draftKey: string, dirty: boolean) {
  const next = new Set(dirtyBlockDrafts.value);
  if (dirty) next.add(draftKey);
  else next.delete(draftKey);
  dirtyBlockDrafts.value = next;
}

function isAnyEditorBusyOrComposing(): boolean {
  return Boolean(editor.value?.view.composing || enSubComposing.value || dirtyBlockDrafts.value.size > 0);
}

async function handleTranslateTableBlock(nodeId: string): Promise<TranslatedTableBlock | null> {
  if (!article.value) return null;
  const ok = await flushAllPendingBeforeAction("AI 补译表格前");
  if (!ok || !article.value) return null;
  try {
    const res = await api.translateBlocks(article.value.id, article.value.revision, [nodeId]);
    return res.blocks.find((b): b is TranslatedTableBlock => b.id === nodeId && b.type === "protectedTable") || null;
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "表格 AI 补译失败");
    return null;
  }
}

async function handleSaveTableTranslation(
  nodeId: string,
  payload: { headersEn: string[]; rowsEn: string[][]; enSourceHash?: string },
): Promise<boolean> {
  if (!article.value || !editor.value) return false;
  const attrsPatch: Record<string, unknown> = {
    headersEn: payload.headersEn,
    rowsEn: payload.rowsEn,
    enNeedsReview: false,
  };
  const deleteAttrs: string[] = [];
  if (payload.enSourceHash) attrsPatch.enSourceHash = payload.enSourceHash;
  else deleteAttrs.push("enSourceHash");

  // 局部更新主文档节点 attrs，避免整篇 setContent 重置
  const applied = updateBlockAttrsInMainEditor(editor.value, {
    nodeId,
    nodeTypes: ["protectedTable"],
    attrsPatch,
    deleteAttrs,
  });
  if (!applied) {
    ui.showToast("未找到目标表格节点，请刷新后重试");
    return false;
  }
  const saved = await flushSave();
  if (saved) {
    ui.showToast("表格英文译文已保存确认");
  }
  return saved;
}

async function handleTranslateListBlock(nodeId: string): Promise<TranslatedListBlock | null> {
  if (!article.value) return null;
  const ok = await flushAllPendingBeforeAction("AI 补译列表前");
  if (!ok || !article.value) return null;
  try {
    const res = await api.translateBlocks(article.value.id, article.value.revision, [nodeId]);
    return res.blocks.find((b): b is TranslatedListBlock => b.id === nodeId && b.type !== "protectedTable") || null;
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "列表 AI 补译失败");
    return null;
  }
}

async function handleSaveListTranslation(
  nodeId: string,
  payload: { enItems: string[][]; enSourceHash?: string },
): Promise<boolean> {
  if (!article.value || !editor.value) return false;
  const attrsPatch: Record<string, unknown> = {
    enItems: payload.enItems,
    enNeedsReview: false,
  };
  const deleteAttrs: string[] = [];
  if (payload.enSourceHash) attrsPatch.enSourceHash = payload.enSourceHash;
  else deleteAttrs.push("enSourceHash");

  const applied = updateBlockAttrsInMainEditor(editor.value, {
    nodeId,
    nodeTypes: ["bulletList", "orderedList"],
    attrsPatch,
    deleteAttrs,
  });
  if (!applied) {
    ui.showToast("未找到目标列表节点，请刷新后重试");
    return false;
  }
  const saved = await flushSave();
  if (saved) {
    ui.showToast("列表英文译文已保存确认");
  }
  return saved;
}

function markLocalDirtyAndScheduleSave() {
  localChangeSeq += 1;
  window.clearTimeout(saveTimer);
  saveStatus.value = "saving";
  saveTimer = window.setTimeout(() => {
    void flushSave();
  }, 650);
}

async function executeSingleSavePass(): Promise<boolean> {
  if (!article.value || !editor.value) return true;
  const boundArticleId = article.value.id;
  const sentSeq = localChangeSeq;
  const baseline = lastSyncedSnapshot || captureBaselineSnapshot(article.value);
  const normalizedDoc = normalizeDocBeforeSave(editor.value.getJSON() as Record<string, unknown>);
  const sentTitle = titleInput.value;
  const sentTitleEn = titleEnInput.value;
  const sentAuthor = authorInput.value;

  try {
    const updated = await api.updateArticle(boundArticleId, {
      revision: article.value.revision,
      title: sentTitle,
      titleEn: sentTitleEn,
      author: sentAuthor,
      document: normalizedDoc,
    });
    if (!article.value || article.value.id !== boundArticleId) return true;

    // 仅更新 revision、服务端元数据与已确认基线；不重置编辑器光标，若请求期间有新输入则绝不误标 saved
    const latestFromServerDoc = updated.document as Record<string, unknown>;
    article.value = {
      ...updated,
      document: localChangeSeq > sentSeq ? normalizedDoc : latestFromServerDoc,
    };
    lastSyncedSnapshot = captureBaselineSnapshot(updated, latestFromServerDoc);
    savedChangeSeq = Math.max(savedChangeSeq, sentSeq);
    conflictMessage.value = "";
    if (localChangeSeq <= savedChangeSeq) {
      saveStatus.value = "saved";
      // 若服务端规范化更新了表格/列表 enSourceHash 或 enNeedsReview，轻量同步到本地节点 attrs
      syncServerBlockAttrsIfChanged(latestFromServerDoc);
    }
    refreshPreview();
    return true;
  } catch (e) {
    if (!article.value || article.value.id !== boundArticleId) return false;
    if (e instanceof ApiError && e.status === 409) {
      // 按基线 / 本地 / 远端三方合并，仅单侧无冲突变更可自动合并，冲突时保留本地不盲重试
      try {
        const latest = await api.getArticle(boundArticleId);
        if (!article.value || article.value.id !== boundArticleId) return false;
        const mergeRes = threeWayMergeArticle(
          baseline,
          { title: sentTitle, titleEn: sentTitleEn, author: sentAuthor, document: normalizedDoc },
          captureBaselineSnapshot(latest),
        );
        if (mergeRes.ok && mergeRes.merged) {
          const mergedNormDoc = normalizeDocBeforeSave(mergeRes.merged.document);
          const savedMerged = await api.updateArticle(boundArticleId, {
            revision: latest.revision,
            title: mergeRes.merged.title,
            titleEn: mergeRes.merged.titleEn,
            author: mergeRes.merged.author,
            document: mergedNormDoc,
          });
          if (!article.value || article.value.id !== boundArticleId) return true;
          savedChangeSeq = Math.max(savedChangeSeq, sentSeq);
          conflictMessage.value = "";

          // P2-3: 若远端有文档差异但当前正处于组词/草稿编辑中，先暂存待回写结果，绝不提前前移基线或盲置 saved
          const canApplyMergedNow =
            localChangeSeq <= savedChangeSeq &&
            (!mergeRes.remoteChangedDoc || (Boolean(editor.value) && !isAnyEditorBusyOrComposing()));

          if (canApplyMergedNow) {
            article.value = { ...savedMerged, document: savedMerged.document };
            lastSyncedSnapshot = captureBaselineSnapshot(savedMerged);
            pendingMergedRemote.value = null;
            titleInput.value = savedMerged.title;
            titleEnInput.value = savedMerged.titleEn;
            authorInput.value = savedMerged.author;
            if (mergeRes.remoteChangedDoc && editor.value) {
              applyingRemoteDoc = true;
              replaceMainDocWithoutHistory(editor.value, savedMerged.document);
              applyingRemoteDoc = false;
              docVersion.value += 1;
              syncViewPluginState();
            }
            saveStatus.value = "saved";
            refreshPreview();
          } else {
            article.value = { ...article.value, revision: savedMerged.revision, updatedAt: savedMerged.updatedAt };
            if (mergeRes.remoteChangedDoc) {
              pendingMergedRemote.value = { articleId: boundArticleId, saved: savedMerged };
            }
            saveStatus.value = "saving";
          }
          return true;
        }
        saveStatus.value = "conflict";
        conflictMessage.value = mergeRes.reason || e.message;
        ui.showToast(`检测到版本冲突（${conflictMessage.value}），已保留本地未保存内容`);
        return false;
      } catch {
        saveStatus.value = "conflict";
        conflictMessage.value = e.message;
        ui.showToast("检测到版本冲突，已保留本地未保存内容");
        return false;
      }
    }
    saveStatus.value = "error";
    ui.showToast(e instanceof ApiError ? e.message : "保存失败");
    return false;
  }
}

function syncServerBlockAttrsIfChanged(serverDoc: Record<string, unknown>) {
  if (!editor.value || applyingRemoteDoc) return;
  const serverNodes = (serverDoc.content as Record<string, unknown>[]) || [];
  const serverByKey = new Map<string, Record<string, unknown>>();
  for (const n of serverNodes) {
    if (n.type === "protectedTable" || n.type === "bulletList" || n.type === "orderedList") {
      const id = String((n.attrs as Record<string, unknown> | undefined)?.id || "");
      if (id) serverByKey.set(`${n.type}:${id}`, n);
    }
  }
  applyingRemoteDoc = true;
  try {
    editor.value.state.doc.forEach((child, pos) => {
      if (child.type.name === "protectedTable" || child.type.name === "bulletList" || child.type.name === "orderedList") {
        const id = String(child.attrs.id || "");
        const srv = serverByKey.get(`${child.type.name}:${id}`);
        if (!srv) return;
        const sa = (srv.attrs || {}) as Record<string, unknown>;
        if (child.attrs.enSourceHash !== sa.enSourceHash || child.attrs.enNeedsReview !== sa.enNeedsReview) {
          editor.value?.view.dispatch(
            editor.value.state.tr
              .setNodeMarkup(pos, undefined, {
                ...child.attrs,
                enSourceHash: sa.enSourceHash ?? null,
                enNeedsReview: Boolean(sa.enNeedsReview),
              })
              .setMeta("allowHiddenEnMutation", true)
              .setMeta("addToHistory", false),
          );
        }
      }
    });
  } finally {
    applyingRemoteDoc = false;
  }
}

async function flushSave(): Promise<boolean> {
  window.clearTimeout(saveTimer);
  if (activeSavePromise) {
    const prevOk = await activeSavePromise;
    if (!prevOk) return false;
    if (localChangeSeq <= savedChangeSeq) return true;
  }
  if (!article.value || !editor.value) return true;
  if (localChangeSeq <= savedChangeSeq && saveStatus.value === "saved") return true;

  saveStatus.value = "saving";
  const runner = (async () => {
    let ok = true;
    while (localChangeSeq > savedChangeSeq) {
      ok = await executeSingleSavePass();
      if (!ok) break;
    }
    return ok;
  })();
  activeSavePromise = runner;
  try {
    return await runner;
  } finally {
    if (activeSavePromise === runner) {
      activeSavePromise = null;
    }
  }
}

async function flushAllPendingBeforeAction(actionLabel: string, silentDraftWarn = false): Promise<boolean> {
  if (activeEnBlockId.value) {
    enSubRefs.get(activeEnBlockId.value)?.commitAndFlush();
  }
  if (dirtyBlockDrafts.value.size > 0 && !silentDraftWarn) {
    const proceed = window.confirm(
      `下方英文区还有 ${dirtyBlockDrafts.value.size} 处表格/列表/原图草稿未点击「确认保存」，${actionLabel}是否继续（未确认草稿可能不会包含在本次操作中）？`,
    );
    if (!proceed) return false;
  }
  if (localChangeSeq > savedChangeSeq || saveStatus.value === "saving") {
    const ok = await flushSave();
    if (!ok) {
      ui.showToast(`${actionLabel}保存未成功，已保留本地内容并中止后续写入`);
      return false;
    }
  }
  if (saveStatus.value === "conflict") {
    ui.showToast("当前稿件存在未解决的版本冲突，请先处理后再继续");
    return false;
  }
  return true;
}

async function handleReviseCard(card: CardItem, feedback: string, imageLanguage?: ImageLanguage) {
  if (!article.value) return;
  const savedOk = await flushAllPendingBeforeAction("改图前");
  if (!savedOk || !article.value) return;
  const targetLang: ImageLanguage =
    card.isCover || readingLayout.value !== "zh_then_en" ? "bilingual" : imageLanguage || "zh";
  const activeVar = targetLang === "zh" ? card.variants?.zh : targetLang === "en" ? card.variants?.en : undefined;
  const langTag = targetLang === "zh" ? "（中文版）" : targetLang === "en" ? "（英文版）" : "";
  await suggestStore.reviseAndGenerate({
    articleId: article.value.id,
    cardId: card.id,
    imageLanguage: targetLang,
    sharedPlanVersion: targetLang === "bilingual" ? undefined : card.sharedPlanVersion || 1,
    planVersion: targetLang === "bilingual" ? undefined : activeVar?.planVersion || 1,
    label: `${cardLabel(card)}${langTag}`,
    feedback,
    getRevision: () => article.value?.revision ?? 0,
    onArticleUpdated: (updated) => applyArticleState(updated, false),
    onTriggerGenerate: (nextCard, prompt, imgLang) => triggerCardImageGen(nextCard, prompt, imgLang),
  });
}

async function openDrawerForCard(card: CardItem, imageLanguage?: ImageLanguage) {
  if (localChangeSeq > savedChangeSeq || saveStatus.value === "saving") {
    const ok = await flushSave();
    if (!ok) return;
  }
  const targetLang: ImageLanguage =
    card.isCover || readingLayout.value !== "zh_then_en" ? "bilingual" : imageLanguage || "zh";
  drawImageLanguage.value = targetLang;
  drawCardId.value = card.id;
  locateInPreview(card.id, targetLang);
}

function locateInPreview(cardId: string, imageLanguage?: ImageLanguage) {
  const langSel =
    imageLanguage === "zh" || imageLanguage === "en"
      ? `[data-preview-card-id="${cardId}"][data-preview-image-language="${imageLanguage}"]`
      : "";
  const el =
    (langSel ? document.querySelector(langSel) : null) ||
    document.querySelector(`[data-preview-card-id="${cardId}"]`);
  if (el) {
    el.scrollIntoView({ behavior: scrollBehaviorPref(), block: "center" });
  }
}

function locateInEditor(cardId: string, openDrawer = true, imageLanguage?: ImageLanguage) {
  const card = article.value?.cards.find((c) => c.id === cardId);
  const targetLang: ImageLanguage =
    !card || card.isCover || readingLayout.value !== "zh_then_en" ? "bilingual" : imageLanguage || "zh";
  if (isSplitLayout.value && card && !card.isCover) {
    const splitLang: SplitImageLanguage = targetLang === "en" ? "en" : "zh";
    jumpToTarget(splitLang, "card", cardId);
    if (openDrawer) {
      drawImageLanguage.value = splitLang;
      drawCardId.value = card.id;
    }
    return;
  }
  if (previewExpanded.value) {
    togglePreviewExpanded(false);
  }
  mobileTab.value = "edit";
  void nextTick(() => {
    const el = document.getElementById(`card-slot-${cardId}`);
    if (el) {
      el.scrollIntoView({ behavior: scrollBehaviorPref(), block: "center" });
      flashingCardId.value = cardId;
      window.setTimeout(() => {
        if (flashingCardId.value === cardId) flashingCardId.value = null;
      }, 1400);
      if (openDrawer && card) {
        drawImageLanguage.value = targetLang;
        drawCardId.value = card.id;
      }
    }
  });
}

function onPreviewClick(e: MouseEvent) {
  const target = (e.target as HTMLElement | null)?.closest("[data-preview-card-id]") as HTMLElement | null;
  if (!target) return;
  const cid = target.dataset.previewCardId;
  const rawLang = target.dataset.previewImageLanguage;
  const imgLang: ImageLanguage | undefined =
    rawLang === "zh" || rawLang === "en" || rawLang === "bilingual" ? rawLang : undefined;
  if (cid) locateInEditor(cid, true, imgLang);
}

function triggerConvert() {
  if (!editor.value || activeEnBlockId.value) return;
  const res = extractSelectedPairIds(editor.value);
  if (!res.ok) {
    ui.showToast(res.error || "请先选中正文段落");
    return;
  }
  const isTranslating =
    jobStatus.value &&
    (jobStatus.value.status === "queued" || jobStatus.value.status === "running") &&
    jobStatus.value.stage === "translate";
  if (isTranslating && res.hasPendingEn) {
    ui.showToast("译文正在生成中，请待本段就绪后再转为配图");
    return;
  }
  convertDialog.value = { pairIds: res.pairIds, previewLines: res.previewLines };
}

async function confirmConvert(payload: { cardType: string; note: string }) {
  if (!article.value || !convertDialog.value) return;
  const savedOk = await flushAllPendingBeforeAction("转为配图前");
  if (!savedOk || !article.value) return;
  convertBusy.value = true;
  try {
    const res = await api.createGroup(article.value.id, {
      revision: article.value.revision,
      pairIds: convertDialog.value.pairIds,
      cardType: payload.cardType,
      note: payload.note,
    });
    convertDialog.value = null;
    applyArticleState(res.article, true);
    ui.showToast("已将所选段落组转为配图槽位");
    const firstCardId = res.cardIds[0];
    if (firstCardId) {
      window.setTimeout(() => locateInEditor(firstCardId, true, isSplitLayout.value ? "zh" : "bilingual"), 120);
    }
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "转为配图失败");
  } finally {
    convertBusy.value = false;
  }
}

async function handleManualSnapshot() {
  if (!article.value) return;
  moreOpen.value = false;
  const savedOk = await flushAllPendingBeforeAction("记录恢复点前");
  if (!savedOk || !article.value) return;
  try {
    const res = await api.createSnapshot(article.value.id, article.value.revision, "手动记录恢复点");
    article.value.snapshotCount = res.snapshotCount;
    ui.showToast("已记录恢复点（每篇最多保留 5 个）");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "记录恢复点失败");
  }
}

function mergeOriginalImageNodeFromServer(nodeId: string, updated: ArticleDetail) {
  const srvNodes = ((updated.document as { content?: Record<string, unknown>[] } | undefined)?.content) || [];
  const srvNode = srvNodes.find(
    (n) => n.type === "originalImage" && String((n.attrs as Record<string, unknown> | undefined)?.id || "") === nodeId,
  );
  if (editor.value && srvNode) {
    applyingRemoteDoc = true;
    try {
      updateBlockAttrsInMainEditor(editor.value, {
        nodeId,
        nodeTypes: ["originalImage"],
        attrsPatch: (srvNode.attrs || {}) as Record<string, unknown>,
        addToHistory: false,
      });
      docVersion.value += 1;
    } finally {
      applyingRemoteDoc = false;
    }
  }
  article.value = {
    ...updated,
    document: editor.value ? normalizeDocBeforeSave(editor.value.getJSON() as Record<string, unknown>) : updated.document,
  };
  lastSyncedSnapshot = captureBaselineSnapshot(updated, article.value.document);
  refreshPreview();
}

async function handleUploadOriginalImage(nodeId: string, file: File, imageLanguage: ImageLanguage = "zh") {
  if (!article.value) return;
  const savedOk = await flushAllPendingBeforeAction("上传原图前");
  if (!savedOk || !article.value) return;
  try {
    const res = await api.uploadOriginalImage(article.value.id, nodeId, article.value.revision, file, imageLanguage);
    mergeOriginalImageNodeFromServer(nodeId, res.article);
    ui.showToast(imageLanguage === "en" ? "英文界面截图已上传" : "原稿图片已补传");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "补传图片失败");
  }
}

async function handleUpdateOriginalImagePolicy(
  nodeId: string,
  payload: {
    enPolicy: OriginalImageEnPolicy;
    enSteps?: string;
    captionEn?: string;
    sourceLanguage?: OriginalImageSourceLanguage;
    confirmNeutral?: boolean;
    file?: File;
  },
): Promise<boolean> {
  if (!article.value) return false;
  const savedOk = await flushAllPendingBeforeAction("保存原图英文策略前", true);
  if (!savedOk || !article.value) return false;
  try {
    await api.resolveOriginalImageEn(article.value.id, {
      revision: article.value.revision,
      nodeId,
      ...payload,
    });
    const refreshed = await api.getArticle(article.value.id);
    mergeOriginalImageNodeFromServer(nodeId, refreshed);
    ui.showToast("英文区原图处理方式已保存");
    return true;
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "保存原图英文策略失败");
    return false;
  }
}

const noteStyles = [
  { tag: "elder", label: "师傅手记" },
  { tag: "robot", label: "机器人问" },
] as const;

function toggleParagraphStyle(tag: "blockquote" | "elder" | "robot") {
  if (!editor.value || activeEnBlockId.value) return;
  const { from } = editor.value.state.selection;
  const $pos = editor.value.state.doc.resolve(from);
  const idx = $pos.index(0);
  const node = editor.value.state.doc.maybeChild(idx);
  if (!node || !$pos.depth || node.type.name !== "bilingualPair") {
    ui.showToast("请把光标放到要调整的正文段落中");
    return;
  }
  const posBefore = $pos.before(1);
  const nextTag = node.attrs.tag === tag ? "p" : tag;
  editor.value.view.dispatch(
    editor.value.state.tr
      .setNodeMarkup(posBefore, undefined, { ...node.attrs, tag: nextTag, userEdited: true })
      .setMeta("allowHiddenEnMutation", true),
  );
  markLocalDirtyAndScheduleSave();
}

const bus: WorkbenchEditorBus = {
  article,
  jobStatus,
  activeCardId: drawCardId,
  activeCardLanguage: drawImageLanguage,
  flashingCardId,
  flashingTarget,
  isLocked: showAgentOverlay,
  onOpenDraw: (card, imageLanguage) => openDrawerForCard(card, imageLanguage),
  onGenerateCardImage: (card, imageLanguage) => {
    void triggerCardImageGen(card, undefined, imageLanguage);
  },
  onRetryCard: (cardId) => {
    retryJobUnit("card", cardId);
  },
  onUploadOriginalImage: handleUploadOriginalImage,
  onUpdateOriginalImagePolicy: handleUpdateOriginalImagePolicy,
  onTranslateTableBlock: handleTranslateTableBlock,
  onSaveTableTranslation: handleSaveTableTranslation,
  onTranslateListBlock: handleTranslateListBlock,
  onSaveListTranslation: handleSaveListTranslation,
  registerJumpEl,
  onJumpToTarget: (lang, kind, id) => jumpToTarget(lang, kind, id),
  onBlockDraftStateChange: handleBlockDraftStateChange,
};
provide("workbenchBus", bus);

function onGlobalClick() {
  if (moreOpen.value) moreOpen.value = false;
  if (cardNavOpen.value) cardNavOpen.value = false;
}

function onGlobalKeydown(e: KeyboardEvent) {
  if (e.key === "Escape") {
    if (cardNavOpen.value) {
      cardNavOpen.value = false;
      return;
    }
    if (moreOpen.value) {
      moreOpen.value = false;
      return;
    }
    if (
      previewExpanded.value &&
      !drawCardId.value &&
      !showPreflight.value &&
      !showRecovery.value &&
      !showDiffModal.value &&
      !showRawInputModal.value &&
      !convertDialog.value
    ) {
      togglePreviewExpanded(false);
    }
  }
}

onMounted(() => {
  loadArticle();
  window.addEventListener("click", onGlobalClick);
  window.addEventListener("keydown", onGlobalKeydown);
  window.addEventListener("resize", syncTitleHeights);
});

onBeforeUnmount(() => {
  pollRequestSeq += 1;
  loadRequestSeq += 1;
  window.clearTimeout(saveTimer);
  window.clearTimeout(flashTimer);
  stopJobPolling();
  stopImageGenPolling();
  editor.value?.view?.dom?.removeEventListener("compositionend", onMainEditorCompositionEnd);
  window.removeEventListener("click", onGlobalClick);
  window.removeEventListener("keydown", onGlobalKeydown);
  window.removeEventListener("resize", syncTitleHeights);
});

function tryFlushPendingMergedRemote() {
  const pending = pendingMergedRemote.value;
  if (!pending || !article.value || !editor.value) return;
  if (pending.articleId !== article.value.id) {
    pendingMergedRemote.value = null;
    return;
  }
  if (isAnyEditorBusyOrComposing()) return;
  if (localChangeSeq > savedChangeSeq) {
    // 延迟期间又有新输入：清除旧待同步并交给串行保存队列按最新 revision 与未前移基线再合一次
    pendingMergedRemote.value = null;
    void flushSave();
    return;
  }
  pendingMergedRemote.value = null;
  const saved = pending.saved;
  article.value = { ...saved, document: saved.document };
  lastSyncedSnapshot = captureBaselineSnapshot(saved);
  titleInput.value = saved.title;
  titleEnInput.value = saved.titleEn;
  authorInput.value = saved.author;
  applyingRemoteDoc = true;
  replaceMainDocWithoutHistory(editor.value, saved.document);
  applyingRemoteDoc = false;
  docVersion.value += 1;
  syncViewPluginState();
  saveStatus.value = "saved";
  refreshPreview();
}

const onMainEditorCompositionEnd = () => {
  window.setTimeout(() => tryFlushPendingMergedRemote(), 0);
};

watch(
  [enSubComposing, () => dirtyBlockDrafts.value.size, pendingMergedRemote],
  () => {
    if (pendingMergedRemote.value) {
      tryFlushPendingMergedRemote();
    }
  },
);

watch(editor, (ed, prevEd) => {
  prevEd?.view?.dom?.removeEventListener("compositionend", onMainEditorCompositionEnd);
  if (ed && article.value) {
    applyingRemoteDoc = true;
    replaceMainDocWithoutHistory(ed, article.value.document);
    applyingRemoteDoc = false;
    docVersion.value += 1;
    syncViewPluginState();
  }
  if (ed) {
    ed.view.dom.addEventListener("compositionend", onMainEditorCompositionEnd);
  }
});

watch(isAiTranslating, () => {
  syncViewPluginState();
});

watch(
  [showAgentOverlay, editor],
  ([locked, ed], [prevLocked]) => {
    if (ed) {
      ed.setEditable(!locked);
    }
    if (locked) {
      drawCardId.value = null;
      cardNavOpen.value = false;
    } else if (
      prevLocked &&
      jobStatus.value &&
      isLayoutUnlockedForJob(jobStatus.value) &&
      unlockToastedJobId.value !== jobStatus.value.id &&
      jobStatus.value.status !== "completed"
    ) {
      unlockToastedJobId.value = jobStatus.value.id;
      ui.showToast("正文已可编辑，配图提示词将在后台逐张完成");
    }
  },
  { immediate: true },
);

watch(
  () => route.params.id,
  () => loadArticle(),
);
</script>

<template>
  <div>
    <header class="app-header">
      <button
        type="button"
        class="icon-btn"
        title="返回稿件列表"
        aria-label="返回稿件列表"
        @click="router.push('/')"
      >
        <AppIcon name="back" />
      </button>
      <img class="logo-mark" src="/assets/logo-ip-128.png" width="24" height="24" alt="HIT 扫地僧" />
      <strong
        style="
          max-width: 280px;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
          font-size: 14.5px;
        "
      >
        {{ titleInput || "加载中..." }}
      </strong>
      <i style="flex: 1" />
      <span
        v-if="article"
        class="header-stage-pill hide-sm"
        :class="`is-${workbenchStage.tone}`"
        :title="stageStatusTooltip"
      >
        <span v-if="workbenchStage.tone === 'running'" class="ai-pulse-dot" />
        <span v-else class="header-stage-dot" />
        <span>{{ workbenchStage.statusText }}</span>
      </span>
      <small
        class="hide-sm"
        style="font-size: 12px; white-space: nowrap"
        :style="{
          color:
            saveStatus === 'conflict' || saveStatus === 'error' ? 'var(--err)' : 'var(--muted)',
        }"
      >
        {{
          saveStatus === "saving"
            ? "保存中…"
            : saveStatus === "conflict"
              ? "版本冲突"
              : saveStatus === "error"
                ? "保存失败"
                : "已保存"
        }}
      </small>

      <div class="more-wrap" @click.stop>
        <button
          type="button"
          class="icon-btn"
          title="更多（查看原文、对照原稿、恢复、导出、模型信息）"
          aria-label="更多"
          @click="cardNavOpen = false; moreOpen = !moreOpen"
        >
          <AppIcon name="dots" />
        </button>
        <Transition name="pop-menu">
          <div v-if="moreOpen && article" class="dropdown-menu" role="menu">
            <div
              v-if="ui.auth.aiConfigured && ui.auth.aiTextModel"
              class="dropdown-meta-row"
              :title="`当前文本模型：${ui.auth.aiTextProfileLabel || ''} · ${ui.auth.aiTextModel}（可在后台管理中切换）`"
            >
              <AppIcon name="ai" />
              <span>模型：{{ ui.auth.aiTextModel }}</span>
            </div>
            <button type="button" @click="moreOpen = false; showRawInputModal = true">
              <AppIcon name="file" />
              查看原文
            </button>
            <button type="button" @click="moreOpen = false; showDiffModal = true">
              <AppIcon name="draft" />
              对照首次导入原稿
            </button>
            <button type="button" @click="moreOpen = false; showRecovery = true">
              <AppIcon name="time" />
              恢复稿件（v{{ article.revision }} · {{ article.snapshotCount }} 恢复点）
            </button>
            <button type="button" @click="handleManualSnapshot">
              <AppIcon name="draft" />
              手动记录恢复点
            </button>
            <button
              v-if="ui.auth.aiConfigured && hasAiLayout && !isAiRunning"
              type="button"
              @click="rerunAiLayoutFromRaw"
            >
              <AppIcon name="ai" />
              基于原稿重新 AI 排版…
            </button>
            <a
              class="ref-chip"
              :href="`/api/articles/${article.id}/export?format=clean_md`"
              download
            >
              <AppIcon name="download" />
              正文 Markdown
            </a>
            <a
              class="ref-chip"
              :href="`/api/articles/${article.id}/export?format=work_md`"
              download
            >
              <AppIcon name="download" />
              工作稿 Markdown
            </a>
            <a
              class="ref-chip"
              :href="`/api/articles/${article.id}/export?format=zip`"
              download
            >
              <AppIcon name="download" />
              完整稿件包 (.zip)
            </a>
          </div>
        </Transition>
      </div>

      <button
        type="button"
        class="icon-btn"
        :title="ui.theme === 'dark' ? '切换浅色模式' : '切换深色模式'"
        :aria-label="ui.theme === 'dark' ? '切换浅色模式' : '切换深色模式'"
        @click="ui.toggleTheme()"
      >
        <AppIcon :name="ui.theme === 'dark' ? 'sun' : 'moon'" />
      </button>

      <!-- 主流程操作条：一键 AI 排版 → 生成中文图 (N) → 生成英文图 (N) → 推微信草稿 -->
      <template v-if="isSplitLayout">
        <button
          v-if="ui.auth.aiConfigured && !hasAiLayout"
          type="button"
          class="outline"
          :disabled="startingAi || isAiRunning"
          @click="startAiAutoLayout"
        >
          <AppIcon name="ai" />
          一键 AI 排版
        </button>
        <template v-if="bodyActiveCards.length > 0">
          <button
            type="button"
            class="outline"
            :disabled="batchGeneratingSplitLang !== null || (ui.auth.aiImageConfigured && eligibleSplitZhCards.length === 0)"
            :title="!ui.auth.aiImageConfigured ? '请先在后台管理配置 AI 生图模型' : '按中文单语提示词批量生成待制作中文图'"
            @click="triggerSplitBatchGenerate('zh')"
          >
            <AppIcon name="img" />
            {{
              batchGeneratingSplitLang === "zh"
                ? "提交中…"
                : `生成中文图 (${eligibleSplitZhCards.length})`
            }}
          </button>
          <button
            type="button"
            class="outline"
            :disabled="batchGeneratingSplitLang !== null || (ui.auth.aiImageConfigured && eligibleSplitEnCards.length === 0)"
            :title="!ui.auth.aiImageConfigured ? '请先在后台管理配置 AI 生图模型' : '按英文单语提示词批量生成待制作英文图'"
            @click="triggerSplitBatchGenerate('en')"
          >
            <AppIcon name="img" />
            {{
              batchGeneratingSplitLang === "en"
                ? "提交中…"
                : `生成英文图 (${eligibleSplitEnCards.length})`
            }}
          </button>
        </template>
      </template>

      <button
        type="button"
        class="primary"
        :disabled="!article"
        @click="openPreflight"
      >
        <AppIcon name="send" />
        {{ isSplitLayout ? "推微信草稿" : "送入微信草稿箱" }}
      </button>
    </header>

    <div class="workspace-switch">
      <button
        type="button"
        :class="{ 'is-active': mobileTab === 'edit' }"
        :aria-pressed="mobileTab === 'edit' ? 'true' : 'false'"
        @click="mobileTab = 'edit'"
      >
        文章编辑
      </button>
      <button
        type="button"
        :class="{ 'is-active': mobileTab === 'preview' }"
        :aria-pressed="mobileTab === 'preview' ? 'true' : 'false'"
        @click="mobileTab = 'preview'"
      >
        手机预览
      </button>
    </div>

    <div v-if="loading" style="padding: 48px; text-align: center; color: var(--muted)">
      正在载入稿件与配图状态...
    </div>

    <div
      v-else-if="article"
      class="workspace"
      :class="{ 'is-preview': mobileTab === 'preview', 'is-preview-expanded': previewExpanded }"
    >
      <!-- Left: Tiptap Bilingual Editor -->
      <section class="pane-left">
        <div class="editor-stage">
          <div class="editor-tools" :aria-disabled="showAgentOverlay ? 'true' : undefined">
          <div class="editor-tools-left">
          <button
            type="button"
            class="tool-icon"
            title="粗体"
            aria-label="粗体"
            :class="{ active: isInlineMarkActive('bold') }"
            :disabled="showAgentOverlay"
            @mousedown.prevent
            @click="toggleInlineMark('bold')"
          >
            <AppIcon name="bold" />
          </button>
          <button
            type="button"
            class="tool-icon"
            title="高亮"
            aria-label="高亮"
            :class="{ active: isInlineMarkActive('highlight') }"
            :disabled="showAgentOverlay"
            @mousedown.prevent
            @click="toggleInlineMark('highlight')"
          >
            <AppIcon name="highlight" />
          </button>
          <button
            type="button"
            class="tool-icon"
            title="下划线"
            aria-label="下划线"
            :class="{ active: isInlineMarkActive('underline') }"
            :disabled="showAgentOverlay"
            @mousedown.prevent
            @click="toggleInlineMark('underline')"
          >
            <AppIcon name="underline" />
          </button>
          <button
            type="button"
            class="tool-icon"
            title="行内代码"
            aria-label="行内代码"
            :class="{ active: isInlineMarkActive('code') }"
            :disabled="showAgentOverlay"
            @mousedown.prevent
            @click="toggleInlineMark('code')"
          >
            <AppIcon name="code" />
          </button>
          <span class="divider tool-sep" />
          <button
            type="button"
            class="tool-icon"
            title="引用（仅中文区结构操作）"
            aria-label="引用"
            :disabled="showAgentOverlay || Boolean(activeEnBlockId)"
            @click="toggleParagraphStyle('blockquote')"
          >
            <AppIcon name="quote" />
          </button>
          <button
            v-for="item in noteStyles"
            :key="item.tag"
            type="button"
            :title="item.label + '，再次点击恢复正文'"
            :aria-pressed="!!editor?.isActive('bilingualPair', { tag: item.tag })"
            :class="{ active: editor?.isActive('bilingualPair', { tag: item.tag }) }"
            :disabled="showAgentOverlay || Boolean(activeEnBlockId)"
            @click="toggleParagraphStyle(item.tag)"
          >{{ item.label }}</button>
          <button
            type="button"
            class="tool-icon"
            title="撤销（统一回退主文档历史）"
            aria-label="撤销"
            :disabled="showAgentOverlay"
            @mousedown.prevent
            @click="triggerUndo"
          >
            <AppIcon name="undo" />
          </button>
          <button
            type="button"
            title="在光标处拆段或插入新段落"
            :disabled="showAgentOverlay || Boolean(activeEnBlockId)"
            @click="editor && splitOrInsertBilingualPair(editor)"
          >
            拆段
          </button>
          <button
            type="button"
            title="在当前块后插入章节小标题"
            :disabled="showAgentOverlay || Boolean(activeEnBlockId)"
            @click="editor && insertBilingualHeadingAfter(editor)"
          >
            + 标题
          </button>
          <button
            v-if="isSplitLayout"
            type="button"
            title="整对删除当前双语段落或小标题（可撤销）"
            :disabled="showAgentOverlay || Boolean(activeEnBlockId)"
            @click="triggerDeleteWholePair"
          >
            删整对
          </button>
          <span class="divider tool-sep" />
          <button
            type="button"
            class="link"
            :disabled="showAgentOverlay || Boolean(activeEnBlockId)"
            @click="triggerConvert"
          >
            <AppIcon name="img" />
            转为配图
          </button>
          </div>
          <div class="editor-tools-right">
            <div
              v-if="isLegacyPaired"
              class="view-mode-switch"
              role="radiogroup"
              aria-label="编辑区视图模式"
              title="仅影响编辑区，手机预览和发布内容保持不变"
              @keydown="onViewModeKeydown"
            >
              <button
                type="button"
                role="radio"
                :aria-checked="editorViewMode === 'zh' ? 'true' : 'false'"
                :tabindex="editorViewMode === 'zh' ? 0 : -1"
                @click="switchEditorViewMode('zh')"
              >
                中文
              </button>
              <button
                type="button"
                role="radio"
                :aria-checked="editorViewMode === 'bilingual' ? 'true' : 'false'"
                :tabindex="editorViewMode === 'bilingual' ? 0 : -1"
                @click="switchEditorViewMode('bilingual')"
              >
                双语
              </button>
            </div>
            <div v-if="allActiveCards.length" class="card-nav-wrap" @click.stop>
              <button
                type="button"
                class="card-nav-trigger"
                :class="{ active: cardNavOpen }"
                :aria-expanded="cardNavOpen ? 'true' : 'false'"
                aria-haspopup="true"
                title="展开或收起配图导航"
                @click="moreOpen = false; cardNavOpen = !cardNavOpen"
              >
                <span v-if="cardNavTone === 'generating'" class="ai-pulse-dot" />
                <span v-else-if="cardNavTone !== 'idle'" class="card-nav-dot" :class="`is-${cardNavTone}`" />
                <AppIcon v-else name="ip" />
                <span>配图</span>
                <span class="card-nav-count">{{ coverReadyCount + bodyReadyCount }}/{{ totalVisualSlots }}</span>
                <AppIcon name="chevronDown" class="card-nav-caret" :class="{ 'is-open': cardNavOpen }" />
              </button>

              <Transition name="pop-menu">
                <div v-if="cardNavOpen" class="card-nav-popover" role="region" aria-label="配图导航">
                  <div class="card-nav-popover-head">
                    <strong>配图导航</strong>
                    <small class="card-progress-count">
                      已采用 {{ coverReadyCount + bodyReadyCount }}/{{ totalVisualSlots }}
                      <template v-if="cardNavGeneratingCount > 0"> · 进行中 {{ cardNavGeneratingCount }}</template>
                      <template v-if="cardNavPendingAdoptCount > 0"> · 待核对 {{ cardNavPendingAdoptCount }}</template>
                      <template v-if="cardNavStaleCount > 0"> · 变更 {{ cardNavStaleCount }}</template>
                      <template v-if="cardNavFailedCount > 0"> · 失败 {{ cardNavFailedCount }}</template>
                    </small>
                  </div>
                  <div class="card-nav-popover-grid">
                    <button
                      v-for="c in allActiveCards"
                      :key="c.id"
                      type="button"
                      class="card-nav-pill"
                      :class="[
                        `is-${cardProgressState(c) === 'prompt-queued' || cardProgressState(c) === 'prompt-writing' ? 'generating' : cardProgressState(c)}`,
                        { 'is-active': drawCardId === c.id },
                      ]"
                      :title="`${cardLabel(c)} · ${cardProgressLabel(c)}`"
                      @click="jumpToCard(c)"
                    >
                      <span
                        v-if="
                          cardProgressState(c) === 'generating' ||
                          cardProgressState(c) === 'prompt-queued' ||
                          cardProgressState(c) === 'prompt-writing'
                        "
                        class="ai-pulse-dot"
                      />
                      <span v-else class="card-nav-dot" />
                      <span>{{ cardLabel(c) }}</span>
                      <small v-if="cardProgressState(c) !== 'adopted'">{{ cardProgressLabel(c) }}</small>
                    </button>
                  </div>
                </div>
              </Transition>
            </div>
            <button
              v-if="isLegacyPaired && ui.auth.aiImageConfigured && (eligibleBatchGenCount > 0 || activeImageGenCount > 0)"
              type="button"
              class="outline"
              :disabled="batchGenerating || eligibleBatchGenCount === 0"
              @click="triggerBatchImageGen"
            >
              <span v-if="activeImageGenCount > 0" class="ai-pulse-dot" />
              <AppIcon v-else name="img" />
              {{
                activeImageGenCount > 0
                  ? `生图中 (${activeImageGenCount})`
                  : `一键生图 (${eligibleBatchGenCount})`
              }}
            </button>
            <button
              v-if="isLegacyPaired && ui.auth.aiConfigured && !hasAiLayout"
              type="button"
              class="outline"
              :disabled="startingAi"
              @click="startAiAutoLayout"
            >
              <AppIcon name="ai" />
              一键 AI 排版
            </button>
          </div>
        </div>

        <div ref="editorScrollRef" class="editor-scroll">
          <div
            class="paper-inner"
            :class="{
              'is-mode-zh': isSplitLayout || editorViewMode === 'zh',
              'is-mode-bilingual': isLegacyPaired && editorViewMode === 'bilingual',
              'is-split-layout': isSplitLayout,
              'is-ai-translating': isAiTranslating,
              'is-ai-planning': isAiPlanning,
            }"
          >
            <!-- On-demand Split Prompt Repair Bar (zh_then_en only; shown only when repairable or manual conflict) -->
            <div
              v-if="isSplitLayout && (splitRepairableCards.length > 0 || splitManualConflictCards.length > 0)"
              class="ai-stage-card"
              style="margin-bottom: 14px"
            >
              <div class="ai-stage-top" style="flex-wrap: wrap; gap: 8px">
                <button
                  v-if="splitRepairableCards.length > 0"
                  type="button"
                  class="outline"
                  style="height: 28px; font-size: 12px"
                  :disabled="preparingSplitPrompts || isAiRunning || !ui.auth.aiConfigured"
                  :title="
                    isAiRunning
                      ? 'AI 排版进行中，请等待排版完成后再修复'
                      : !ui.auth.aiConfigured
                        ? '请先在后台管理中配置文本 AI 模型'
                        : splitRepairableCards.map((c) => `${cardLabel(c)}：${c.splitPromptStatus?.reason || '待修复'}`).join('；')
                  "
                  @click="triggerRepairSplitPrompts"
                >
                  <AppIcon name="ai" />
                  {{
                    preparingSplitPrompts
                      ? "修复分图提示词中…"
                      : `修复分图提示词 (${splitRepairableCards.length})`
                  }}
                </button>
                <span
                  v-if="splitManualConflictCards.length > 0"
                  class="orig-en-badge is-warn"
                  :title="splitManualConflictCards.map((c) => `${cardLabel(c)}：${c.splitPromptStatus?.reason || '含人工变体'}`).join('；')"
                >
                  {{ splitManualConflictCards.length }} 张卡含人工变体，请打开抽屉核对处理
                </span>
              </div>
            </div>

            <!-- Stage 2 Non-Blocking Progress & Expandable Per-Card Status Bar -->
            <div
              v-if="!showAgentOverlay && jobStatus && jobStatus.status !== 'completed' && !jobStatus.invalidated"
              class="ai-stage-card"
              :class="{ 'is-warn': jobStatus.status === 'partial_failed' || jobPollFailed }"
            >
              <div class="ai-stage-top">
                <span v-if="isAiRunning && !jobPollFailed" class="ai-pulse-dot" style="color: var(--green)" />
                <strong style="font-size: 13px; color: var(--ink)">
                  {{
                    jobPollFailed
                      ? "暂时取不到进度"
                      : jobStatus.status === "partial_failed"
                        ? "部分卡片提示词生成暂停（正文仍可编辑）"
                        : "✓ 正文已可编辑"
                  }}
                </strong>
                <span class="stage2-summary-meta">
                  配图提示词 {{ jobStatus.promptsDone }}/{{ jobStatus.promptsTotal }} 已就绪{{
                    coverCard ? "（含封面）" : ""
                  }}
                </span>
                <span
                  v-if="(jobStatus.diagnostics?.splitCount || 0) > 0"
                  class="stage2-split-pill"
                >
                  为保证双语可读性，新增 {{ jobStatus.diagnostics?.splitCount }} 张
                </span>
                <i class="spacer" />
                <button
                  type="button"
                  class="ghost"
                  @click="stage2CardsExpanded = !stage2CardsExpanded"
                >
                  {{ stage2CardsExpanded ? "收起详情" : "查看详情" }}
                </button>
                <button
                  v-if="stage1CompletedSteps.length"
                  type="button"
                  class="ghost"
                  @click="stage2StepsExpanded = !stage2StepsExpanded"
                >
                  {{ stage2StepsExpanded ? "收起步骤" : "查看已完成步骤" }}
                </button>
                <button
                  v-if="jobPollFailed || jobStatus.status === 'partial_failed'"
                  type="button"
                  :class="jobPollFailed ? 'primary' : 'ghost'"
                  :disabled="refreshingJobStatus"
                  @click="refreshJobStatus"
                >
                  {{ refreshingJobStatus ? "查询中…" : "刷新状态" }}
                </button>
                <button
                  v-if="jobStatus.status === 'partial_failed'"
                  type="button"
                  class="primary"
                  @click="retryJobUnit()"
                >
                  仅重试失败单元
                </button>
              </div>

              <div
                v-if="jobStatus.promptsTotal > 0"
                class="ai-progress-track"
                role="progressbar"
                :aria-valuenow="Math.round((jobStatus.promptsDone / jobStatus.promptsTotal) * 100)"
                aria-valuemin="0"
                aria-valuemax="100"
                aria-label="卡片提示词就绪进度"
              >
                <div
                  class="ai-progress-fill"
                  :style="{ width: `${Math.round((jobStatus.promptsDone / jobStatus.promptsTotal) * 100)}%` }"
                />
              </div>

              <small
                v-if="articleRefreshFailed && !jobPollFailed"
                style="color: var(--warn); display: block; margin-top: 6px; line-height: 1.45"
              >
                卡片状态同步暂有延迟，仍在持续查询后台任务。
              </small>

              <!-- Expandable Stage 1 Completed Steps Review -->
              <div v-if="stage2StepsExpanded && stage1CompletedSteps.length" class="stage2-subpanel">
                <div class="stage2-subpanel-title">第一阶段已完成步骤</div>
                <ul class="stage2-step-list">
                  <li v-for="st in stage1CompletedSteps" :key="st.id" class="stage2-step-row">
                    <span class="stage2-mark is-ready" aria-hidden="true">✓</span>
                    <strong>{{ st.title }}</strong>
                    <span class="stage2-step-res">{{ st.resultText || (st.state === "skipped" ? "已跳过" : "已完成") }}</span>
                    <span v-if="st.durationLabel" class="stage2-step-dur">{{ st.durationLabel }}</span>
                  </li>
                </ul>
              </div>

              <!-- Expandable Per-Card List (Ordered: Cover -> Doc Group Order -> Group CardIds) -->
              <div v-if="stage2CardsExpanded && orderedStage2Cards.length" class="stage2-subpanel">
                <ul class="stage2-card-list">
                  <li
                    v-for="item in orderedStage2Cards"
                    :key="item.cardId"
                    class="stage2-card-row"
                    :class="`is-${item.displayState}`"
                  >
                    <span class="stage2-mark" :class="`is-${item.displayState}`" aria-hidden="true">
                      <template v-if="item.displayState === 'ready'">✓</template>
                      <template v-else-if="item.displayState === 'failed'">!</template>
                      <span v-else-if="item.displayState === 'running'" class="ai-pulse-dot" />
                      <template v-else>○</template>
                    </span>
                    <span class="stage2-card-id">{{ item.label }}</span>
                    <span class="stage2-card-name">{{ item.name }}</span>
                    <span class="stage2-card-status">
                      <template v-if="item.displayState === 'ready'">
                        {{
                          item.isCover
                            ? "已就绪"
                            : `${formatRatioZh(item.ratio, item.isCover, item.cardType)} · ${formatCardTypeZh(item.cardType)} · 已就绪`
                        }}
                      </template>
                      <template v-else-if="item.displayState === 'running'">设计并生成提示词中</template>
                      <template v-else-if="item.displayState === 'legacy_pending'">待完成</template>
                      <template v-else-if="item.displayState === 'failed'">失败</template>
                      <template v-else>等待处理</template>
                    </span>
                    <button
                      v-if="item.displayState === 'ready' && item.card"
                      type="button"
                      class="ghost stage2-card-act"
                      @click="openDrawerForCard(item.card)"
                    >
                      查看方案
                    </button>
                    <button
                      v-else-if="item.displayState === 'failed'"
                      type="button"
                      class="error stage2-card-act"
                      @click="retryJobUnit('card', item.cardId)"
                    >
                      重试此卡
                    </button>
                    <p v-if="item.displayState === 'failed' && item.error" class="stage2-card-err">
                      {{ item.error }}
                    </p>
                  </li>
                </ul>
              </div>
            </div>

            <!-- Completed Job but Article Refresh Failed Bar -->
            <div v-if="completedSyncFailed && jobStatus?.status === 'completed'" class="ai-done-bar is-warn">
              <strong style="color: var(--warn)">排版已完成，正文尚未同步</strong>
              <span style="color: var(--ink-2)">
                后台排版已完成，当前页面尚未同步最新正文，请点击「重新同步正文」（不会覆盖未保存编辑）。
              </span>
              <i class="spacer" />
              <button type="button" class="primary" :disabled="syncingLayoutArticle" @click="resyncLayoutArticle">
                {{ syncingLayoutArticle ? "同步中…" : "重新同步正文" }}
              </button>
            </div>

            <!-- Non-intrusive Completion Summary Bar -->
            <div v-if="showDoneSummary && !completedSyncFailed && jobStatus?.status === 'completed'" class="ai-done-bar">
              <strong style="color: var(--green)">✓ 正文和 {{ jobStatus.promptsTotal }} 张卡的提示词已就绪</strong>
              <span v-if="doneDiffStats" style="color: var(--ink-2)">
                润色 {{ doneDiffStats.polishedCount }} 段 · 补译 {{ doneDiffStats.translatedCount }} 段 · 含 {{ doneDiffStats.hasCover ? "1 封面 + " : "" }}{{ doneDiffStats.bodyCardCount }} 张正文图提示词（图片需由你确认后生图）
              </span>
              <i class="spacer" />
              <button
                v-if="stage1CompletedSteps.length"
                type="button"
                class="ghost"
                @click="stage2StepsExpanded = !stage2StepsExpanded"
              >
                {{ stage2StepsExpanded ? "收起步骤" : "查看已完成步骤" }}
              </button>
              <button type="button" class="primary" @click="showDiffModal = true">
                对照原稿
              </button>
              <button type="button" class="ghost" aria-label="关闭完成条" @click="showDoneSummary = false">
                ×
              </button>
              <div v-if="stage2StepsExpanded && stage1CompletedSteps.length" class="stage2-subpanel" style="width: 100%">
                <ul class="stage2-step-list">
                  <li v-for="st in stage1CompletedSteps" :key="st.id" class="stage2-step-row">
                    <span class="stage2-mark is-ready" aria-hidden="true">✓</span>
                    <strong>{{ st.title }}</strong>
                    <span class="stage2-step-res">{{ st.resultText || (st.state === "skipped" ? "已跳过" : "已完成") }}</span>
                    <span v-if="st.durationLabel" class="stage2-step-dur">{{ st.durationLabel }}</span>
                  </li>
                </ul>
              </div>
            </div>

            <!-- Persistent Pacing Issues Panel (Separated from Import Warnings, Viewable After Dismissing Done Bar) -->
            <details
              v-if="visiblePacingIssues.items.length"
              :open="pacingPanelExpanded"
              class="pacing-issues-box"
              @toggle="pacingPanelExpanded = ($event.target as HTMLDetailsElement).open"
            >
              <summary class="pacing-issues-summary">
                <strong>
                  配图节奏建议（{{ visiblePacingIssues.items.length }} 条）
                </strong>
                <span v-if="visiblePacingIssues.isHistorical" class="pacing-hist-tag">排版时的建议</span>
              </summary>
              <ul class="pacing-issues-list">
                <li v-for="(pi, pIdx) in visiblePacingIssues.items" :key="`${pi.code}_${pIdx}`">
                  <span>{{ pi.message }}</span>
                  <button
                    v-if="!visiblePacingIssues.isHistorical && (pi.groupId || pi.anchorId)"
                    type="button"
                    class="link"
                    style="margin-left: 8px; font-size: 12px"
                    @click="locatePacingIssue(pi)"
                  >
                    定位
                  </button>
                </li>
              </ul>
            </details>

            <!-- Full-Document Soft Prose Warnings (Non-Blocking) -->
            <details
              v-if="jobStatus?.fullProseWarnings?.length"
              style="
                margin-bottom: 14px;
                padding: 10px 12px;
                border-radius: var(--r-sm);
                border: 1px solid var(--line-strong);
                background: var(--subtle);
                font-size: 12.5px;
              "
            >
              <summary style="cursor: pointer; font-weight: 600; color: var(--ink-2)">
                全文中文文风软提醒（{{ jobStatus.fullProseWarnings.length }} 条，仅供参考，不阻断发布）
              </summary>
              <ul style="margin: 6px 0 0 18px; padding: 0; color: var(--muted)">
                <li v-for="(fw, fwi) in jobStatus.fullProseWarnings" :key="fwi" style="margin-bottom: 4px">
                  {{ fw }}
                </li>
              </ul>
            </details>

            <!-- Prose Check & User-Edit Conflict Guard Notes -->
            <div v-if="proseNotes.length" style="margin-bottom: 14px; display: flex; flex-direction: column; gap: 8px">
              <div
                v-for="pn in proseNotes"
                :key="pn.id"
                style="
                  padding: 10px 12px;
                  border-radius: var(--r-sm);
                  font-size: 12.5px;
                  border: 1px solid var(--line-strong);
                  background: var(--subtle);
                "
              >
                <div class="row">
                  <strong
                    :style="{
                      color:
                        pn.level === 'error'
                          ? 'var(--err)'
                          : pn.level === 'fixed'
                            ? 'var(--green)'
                            : 'var(--warn)',
                    }"
                  >
                    {{ pn.msg }}
                  </strong>
                  <i class="spacer" />
                  <button type="button" class="ghost" @click="dismissProseNote(pn.nodeIds)">知道了</button>
                </div>
                <details v-if="pn.details && pn.details.length" style="margin-top: 6px; color: var(--muted)">
                  <summary style="cursor: pointer">查看明细（{{ pn.details.length }} 条）</summary>
                  <ul style="margin: 6px 0 0 18px; padding: 0">
                    <li v-for="(dt, dti) in pn.details" :key="dti" style="margin-bottom: 4px">{{ dt }}</li>
                  </ul>
                </details>
                <details v-if="pn.before" style="margin-top: 4px; color: var(--muted)">
                  <summary style="cursor: pointer">对照修正前</summary>
                  <p style="margin: 4px 0 0">{{ pn.before }}</p>
                </details>
                <details v-if="pn.suggestedZh || pn.suggestedEn" style="margin-top: 4px; color: var(--muted)">
                  <summary style="cursor: pointer">查看 AI 建议（未覆盖你的手动内容）</summary>
                  <p v-if="pn.suggestedZh" style="margin: 4px 0 2px">中文建议：{{ pn.suggestedZh }}</p>
                  <p v-if="pn.suggestedEn" style="margin: 2px 0 0">英文建议：{{ pn.suggestedEn }}</p>
                </details>
              </div>
            </div>

            <div v-if="conflictMessage" class="conflict-banner">
              <span>{{ conflictMessage }}</span>
              <i style="flex: 1" />
              <button type="button" class="outline" @click="loadArticle">刷新最新版本</button>
            </div>

            <div v-if="article.warnings.length" class="warnings-banner">
              <strong>导入核对提示：</strong>
              <ul style="margin: 6px 0 0 18px; padding: 0">
                <li v-for="(w, wi) in article.warnings" :key="wi">{{ w }}</li>
              </ul>
            </div>

            <!-- Article Title Group -->
            <div class="title-group">
              <textarea
                ref="titleInputRef"
                v-model="titleInput"
                class="title-input"
                rows="1"
                aria-label="中文标题"
                placeholder="输入文章中文标题..."
                :readonly="showAgentOverlay"
                @input="handleTitleInput"
                @keydown.enter.prevent="focusAfterZhTitle"
              />
              <textarea
                v-if="!isSplitLayout"
                ref="titleEnInputRef"
                v-model="titleEnInput"
                class="title-en-input"
                rows="1"
                aria-label="英文副标题"
                placeholder="英文副标题（选填）..."
                :readonly="showAgentOverlay"
                @input="handleTitleInput"
                @keydown.enter.prevent="focusEditorFromTitle"
              />
              <div class="author-row">
                <label class="author-label" for="article-author-input">作者</label>
                <input
                  id="article-author-input"
                  ref="authorInputRef"
                  v-model="authorInput"
                  type="text"
                  class="author-input"
                  aria-label="公众号作者"
                  placeholder="填写作者（对应公众号后台作者）"
                  :readonly="showAgentOverlay"
                  @input="handleAuthorInput"
                  @keydown.enter.prevent="focusEditorFromTitle"
                />
              </div>
            </div>

            <!-- Independent Cover Row (Below Title Group, Unified Visual Rules) -->
            <div
              v-if="coverCard"
              :id="`card-slot-${coverCard.id}`"
              class="figure-card is-cover-row"
              :class="{
                'is-ready': isCoverReadyClean,
                'is-generating': isCoverGeneratingAny,
                'is-pending-adopt': coverHasPendingCandidate,
                'is-fail': isCoverErrorState,
                'is-pending': !isCoverReadyClean && !isCoverGeneratingAny && !coverHasPendingCandidate && !isCoverErrorState,
                'is-open': drawCardId === coverCard.id,
                flash: flashingCardId === coverCard.id,
              }"
              tabindex="0"
              role="button"
              :aria-label="`公众号封面，${coverStatusText}`"
              @click.stop="!isCoverGenerating && openDrawerForCard(coverCard)"
              @keydown.enter.self.prevent="!isCoverGenerating && openDrawerForCard(coverCard)"
              @keydown.space.self.prevent="!isCoverGenerating && openDrawerForCard(coverCard)"
            >
              <div class="slot-artwork">
                <img v-if="coverPreviewThumb" :src="coverPreviewThumb" alt="公众号封面" />
                <AppIcon v-else :name="isCoverGeneratingAny ? 'ai' : 'img'" />
              </div>
              <div class="slot-body">
                <div class="slot-head">
                  <span v-if="!isCoverReadyClean" class="slot-id">封面</span>
                  <strong class="slot-title">公众号封面</strong>
                  <span v-if="!isCoverReadyClean" class="slot-state">
                    <span v-if="isCoverGeneratingAny" class="ai-pulse-dot" />
                    <AppIcon v-else name="pending" />
                    {{ coverStatusText }}
                  </span>
                </div>
                <p
                  v-if="!isCoverReadyClean"
                  class="slot-summary"
                  :class="{ 'is-error-text': isCoverErrorState || coverHasPendingCandidate }"
                >
                  <template v-if="isCoverGenerating">
                    正在撰写封面提示词…
                  </template>
                  <template v-else-if="isCoverSuggesting">
                    正在按意见调整封面方案，完成后自动重绘…
                  </template>
                  <template v-else-if="isCoverImageGenerating">
                    正在生成封面，完成后可核对采用…
                  </template>
                  <template v-else-if="coverHasPendingCandidate">
                    新封面已就绪，点击核对并采用。
                  </template>
                  <template v-else-if="isCoverSuggestError">
                    {{ coverSuggestEntry?.error || "封面改图失败，点击查看或重试。" }}
                  </template>
                  <template v-else-if="coverImageGenFailed">
                    {{ coverCard.latestGeneration?.errorMessage || "生图失败，点击查看或重试。" }}
                  </template>
                  <template v-else-if="coverCard.state === 'failed'">
                    封面提示词生成失败，点击重试。
                  </template>
                  <template v-else>
                    {{ coverCard.prompt?.trim() ? "提示词已就绪，可直接一键生图或上传封面。" : "尚未制作封面，可打开抽屉生成或上传。" }}
                  </template>
                </p>
              </div>
              <div class="slot-actions">
                <template v-if="isCoverReadyClean">
                  <span class="slot-done-mark" role="img" aria-label="已采用" title="已采用">
                    <AppIcon name="done" />
                  </span>
                  <button
                    type="button"
                    class="ghost slot-adjust-btn"
                    @click.stop="openDrawerForCard(coverCard)"
                  >
                    调整
                  </button>
                </template>
                <button v-else-if="isCoverGenerating" type="button" class="outline" disabled>撰写中…</button>
                <button
                  v-else-if="isCoverSuggesting || isCoverImageGenerating"
                  type="button"
                  class="outline"
                  @click.stop="openDrawerForCard(coverCard)"
                >
                  <span class="ai-pulse-dot" />
                  {{ isCoverSuggesting ? "改图中…" : "生图中…" }}
                </button>
                <button
                  v-else-if="coverCard.state === 'failed'"
                  type="button"
                  class="error"
                  @click.stop="retryJobUnit('card', coverCard.id)"
                >
                  重试
                </button>
                <button
                  v-else-if="coverHasPendingCandidate"
                  type="button"
                  class="primary"
                  @click.stop="openDrawerForCard(coverCard)"
                >
                  查看新图
                </button>
                <button
                  v-else-if="isCoverSuggestError || coverImageGenFailed"
                  type="button"
                  class="error"
                  @click.stop="openDrawerForCard(coverCard)"
                >
                  查看重试
                </button>
                <button
                  v-else
                  type="button"
                  class="primary"
                  @click.stop="
                    ui.auth.aiImageConfigured && coverCard.prompt?.trim()
                      ? triggerCardImageGen(coverCard)
                      : openDrawerForCard(coverCard)
                  "
                >
                  <AppIcon v-if="ui.auth.aiImageConfigured && coverCard.prompt?.trim()" name="ai" />
                  {{ ui.auth.aiImageConfigured && coverCard.prompt?.trim() ? "一键生图" : "上传封面" }}
                </button>
              </div>
            </div>

            <EditorContent v-if="editor" :editor="editor" />

            <!-- Mode A Lower English Section (zh_then_en only, single scroll axis, projected by stable ID) -->
            <section
              v-if="isSplitLayout && editor"
              id="split-en-section"
              class="split-en-section"
              aria-label="English Version 英文编辑区"
            >
              <div class="split-en-divider">
                <span class="split-en-divider-pill">English Version</span>
                <small>下方英文内容与中文主文档同源实时同步</small>
              </div>

              <div class="split-en-title-wrap">
                <textarea
                  ref="titleEnInputRef"
                  v-model="titleEnInput"
                  class="title-input split-en-title-input"
                  rows="1"
                  aria-label="英文标题"
                  placeholder="Enter English article title..."
                  :readonly="showAgentOverlay"
                  @input="handleTitleInput"
                  @keydown.enter.prevent="editableEnBlockIds[0] && activateEnBlock(editableEnBlockIds[0])"
                />
              </div>

              <div class="split-en-blocks">
                <template v-for="blk in splitEnBlocks" :key="blk.key">
                  <SplitEnBlockEditor
                    v-if="blk.kind === 'heading'"
                    :ref="(el) => setEnSubRef(blk.id, el)"
                    :main-editor="editor"
                    :article-id="article.id"
                    :block-id="blk.id"
                    block-type="bilingualHeading"
                    :level="blk.level"
                    :en-node-json="blk.enNodeJson"
                    :en-content-sig="blk.enContentSig"
                    :locked="showAgentOverlay"
                    :is-active="activeEnBlockId === blk.id"
                    :is-flashing="
                      Boolean(flashingTarget && flashingTarget.lang === 'en' && flashingTarget.kind === 'heading' && flashingTarget.id === blk.id)
                    "
                    @activate="activateEnBlock"
                    @deactivate="deactivateEnBlock"
                    @move-next="(id) => moveEnBlockFocus(id, 1)"
                    @move-prev="(id) => moveEnBlockFocus(id, -1)"
                    @composing-change="(c) => { enSubComposing = c; }"
                    @selection-change="enSubSelTick += 1"
                  />

                  <SplitEnBlockEditor
                    v-else-if="blk.kind === 'pair'"
                    :ref="(el) => setEnSubRef(blk.id, el)"
                    :main-editor="editor"
                    :article-id="article.id"
                    :block-id="blk.id"
                    block-type="bilingualPair"
                    :tag="blk.tag"
                    :en-node-json="blk.enNodeJson"
                    :en-content-sig="blk.enContentSig"
                    :locked="showAgentOverlay"
                    :is-active="activeEnBlockId === blk.id"
                    :is-flashing="
                      Boolean(flashingTarget && flashingTarget.lang === 'en' && flashingTarget.kind === 'pair' && flashingTarget.id === blk.id)
                    "
                    @activate="activateEnBlock"
                    @deactivate="deactivateEnBlock"
                    @move-next="(id) => moveEnBlockFocus(id, 1)"
                    @move-prev="(id) => moveEnBlockFocus(id, -1)"
                    @composing-change="(c) => { enSubComposing = c; }"
                    @selection-change="enSubSelTick += 1"
                  />

                  <div v-else-if="blk.kind === 'group'" class="split-en-group">
                    <SplitFigureCard
                      v-for="c in blk.cards"
                      :key="c.id"
                      :card="c"
                      language="en"
                      :article-id="article.id"
                      :locked="showAgentOverlay"
                    />
                    <p v-if="blk.afterEn" class="split-after-caption">{{ blk.afterEn }}</p>
                  </div>

                  <EnglishTableEditor
                    v-else-if="blk.kind === 'table'"
                    :article-id="article.id"
                    :node-id="blk.id"
                    :headers="blk.headers"
                    :rows="blk.rows"
                    :headers-en="blk.headersEn"
                    :rows-en="blk.rowsEn"
                    :en-source-hash="blk.enSourceHash"
                    :en-needs-review="blk.enNeedsReview"
                    :locked="showAgentOverlay"
                    :is-flashing="
                      Boolean(flashingTarget && flashingTarget.lang === 'en' && flashingTarget.kind === 'table' && flashingTarget.id === blk.id)
                    "
                  />

                  <EnglishListEditor
                    v-else-if="blk.kind === 'list'"
                    :article-id="article.id"
                    :node-id="blk.id"
                    :list-type="blk.listType"
                    :start="blk.start"
                    :zh-matrix="blk.zhMatrix"
                    :en-items="blk.enItems"
                    :en-source-hash="blk.enSourceHash"
                    :en-needs-review="blk.enNeedsReview"
                    :complex-reason="blk.complexReason"
                    :locked="showAgentOverlay"
                    :is-flashing="
                      Boolean(flashingTarget && flashingTarget.lang === 'en' && flashingTarget.kind === 'list' && flashingTarget.id === blk.id)
                    "
                  />

                  <EnglishOriginalImagePanel
                    v-else-if="blk.kind === 'orig'"
                    :article-id="article.id"
                    :node-id="blk.id"
                    :asset-id="blk.assetId"
                    :en-asset-id="blk.enAssetId"
                    :en-policy="blk.enPolicy"
                    :en-steps="blk.enSteps"
                    :caption-zh="blk.captionZh"
                    :caption-en="blk.captionEn"
                    :source-language="blk.sourceLanguage"
                    :locked="showAgentOverlay"
                    :is-flashing="
                      Boolean(flashingTarget && flashingTarget.lang === 'en' && flashingTarget.kind === 'orig' && flashingTarget.id === blk.id)
                    "
                  />

                  <div v-else-if="blk.kind === 'code'" class="split-en-code-mirror">
                    <div class="row split-en-code-head">
                      <span>{{ (blk.language || "CODE").toUpperCase() }} · 同源只读</span>
                    </div>
                    <pre class="tt-code-block" :data-lang="(blk.language || 'CODE').toUpperCase()"><code>{{ blk.codeText }}</code></pre>
                  </div>

                  <hr v-else-if="blk.kind === 'hr'" class="split-en-hr" />
                </template>
              </div>
            </section>
          </div>
        </div>

          <!-- Two-Stage Frosted Agent Progress Overlay (Locks editor until layout is synced & applied) -->
          <Transition name="agent-overlay">
            <AgentProgressOverlay
              v-if="showAgentOverlay && jobStatus"
              :job="jobStatus"
              :elapsed-ms="jobDisplayElapsedMs"
              :step-elapsed-ms="jobStatus.stepElapsedMs || 0"
              :poll-failed="jobPollFailed"
              :refreshing="refreshingJobStatus"
              :article-refresh-failed="articleRefreshFailed"
              :layout-sync-failed="layoutSyncFailed"
              :syncing-article="syncingLayoutArticle"
              @leave="router.push('/')"
              @retry="(tt, tid) => retryJobUnit(tt, tid)"
              @refresh="refreshJobStatus"
              @resync="resyncLayoutArticle"
              @dismiss="overlayDismissedJobId = jobStatus.id"
            />
          </Transition>
        </div>
      </section>

      <!-- Right: Phone Preview -->
      <section class="pane-right">
        <div class="row pane-bar">
          <AppIcon name="phone" />
          <strong>手机预览</strong>
          <span
            v-if="readingLayout === 'paired'"
            class="orig-en-badge"
            style="font-size: 11px"
            title="该稿件创建于历史逐段对照版式，保持原有逐段编辑、双语图与推送流程不变"
          >
            历史逐段稿
          </span>
          <i class="spacer" />
          <span
            v-if="isAiRunning"
            class="ai-step-pill is-done"
            style="font-size: 11.5px"
          >
            <span class="ai-pulse-dot" />
            AI 排版中
          </span>
          <button
            type="button"
            class="ghost preview-expand-btn"
            :aria-pressed="previewExpanded ? 'true' : 'false'"
            @click="togglePreviewExpanded()"
          >
            {{ previewExpanded ? "返回编辑" : "展开阅读" }}
          </button>
        </div>
        <div class="preview-scroll" :class="{ 'is-expanded': previewExpanded }">
          <div class="phone-shell" :class="{ 'is-expanded': previewExpanded }">
            <div ref="phoneViewportRef" class="phone-viewport" @click="onPreviewClick">
              <div v-if="previewError && previewData" class="phone-refresh-alert" role="alert">
                <span>{{ previewError }}，当前显示上次成功预览</span>
                <button type="button" class="outline" :disabled="previewLoading" @click.stop="refreshPreview">
                  {{ previewLoading ? "重试中…" : "重试" }}
                </button>
              </div>
              <div class="phone-article">
                <div class="phone-article-header">
                  <h1>{{ titleInput }}</h1>
                  <p v-if="titleEnInput && readingLayout === 'paired'" class="en-sub">{{ titleEnInput }}</p>
                  <p v-else-if="readingLayout === 'zh_then_en'" class="en-sub">文末附完整英文版 · Full English Version Below</p>
                  <button
                    type="button"
                    class="byline byline-editable"
                    :class="{ 'is-empty': !authorInput.trim() }"
                    title="点击修改作者（对应公众号后台作者）"
                    @click.stop="focusAuthorInput"
                  >
                    {{ authorInput.trim() || "未填写作者（点击填写）" }}
                  </button>
                </div>
                <div v-if="previewData" class="phone-article-body" v-html="previewData.html" />
                <div v-else-if="previewError" class="phone-state-box is-error" role="alert">
                  <p>{{ previewError }}</p>
                  <button type="button" class="outline" :disabled="previewLoading" @click.stop="refreshPreview">
                    {{ previewLoading ? "加载中…" : "重新加载预览" }}
                  </button>
                </div>
                <div v-else class="phone-state-box">正在渲染预览…</div>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>

    <!-- Unified Right Artwork Drawer -->
    <Transition name="review-dialog">
    <DrawDrawer
      v-if="article && drawCard"
      :card="drawCard"
      :group="drawGroup"
      :all-cards="allActiveCards"
      :article-id="article.id"
      :revision="article.revision"
      :reading-layout="readingLayout"
      :initial-image-language="drawImageLanguage"
      @close="handleCloseDrawDrawer"
      @updated="(a) => applyArticleState(a, false)"
      @restored="handleRestoredInDrawer"
      @switch-card="(c, lang) => { drawImageLanguage = c.isCover || readingLayout !== 'zh_then_en' ? 'bilingual' : (lang || 'zh'); drawCardId = c.id; }"
      @generate-image="(c, p, lang) => triggerCardImageGen(c, p, lang)"
      @revise-card="handleReviseCard"
    />
    </Transition>

    <!-- Whole-Paragraph Conversion Confirmation Modal -->
    <Transition name="modal-dialog">
      <ConvertModal
        v-if="convertDialog"
        :pair-ids="convertDialog.pairIds"
        :preview-lines="convertDialog.previewLines"
        :busy="convertBusy"
        @close="convertDialog = null"
        @confirm="confirmConvert"
      />
    </Transition>

    <!-- Recovery Modal -->
    <Transition name="modal-dialog">
      <RecoveryModal
        v-if="article && showRecovery"
        :article-id="article.id"
        :revision="article.revision"
        @close="showRecovery = false"
        @restored="(a) => { showRecovery = false; applyArticleState(a, true); }"
      />
    </Transition>

    <!-- Raw Input Viewer Modal -->
    <Transition name="modal-dialog">
      <RawInputModal
        v-if="article && showRawInputModal"
        :article-id="article.id"
        @close="showRawInputModal = false"
      />
    </Transition>

    <!-- Before / After Diff Compare Modal -->
    <Transition name="modal-dialog">
      <DiffCompareModal
        v-if="article && showDiffModal"
        :article-id="article.id"
        :revision="article.revision"
        @close="showDiffModal = false"
        @restored-group="(a) => applyArticleState(a, true)"
      />
    </Transition>

    <!-- Pre-flight & Export Modal -->
    <Transition name="modal-dialog">
      <PreflightModal
        v-if="article && showPreflight"
        :article="article"
        @close="showPreflight = false"
        @updated="(a) => applyArticleState(a, false)"
        @open-draw="handlePreflightOpenDraw"
        @locate-card="(cid, lang) => { showPreflight = false; locateInEditor(cid, true, lang); }"
        @locate-node="locateOriginalImageNode"
        @focus-editor="handlePreflightFocusEditor"
      />
    </Transition>
  </div>
</template>
