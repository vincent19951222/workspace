<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, provide, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { EditorContent, useEditor } from "@tiptap/vue-3";

import AgentProgressOverlay from "@/components/AgentProgressOverlay.vue";
import AppIcon from "@/components/AppIcon.vue";
import ConvertModal from "@/components/ConvertModal.vue";
import DiffCompareModal from "@/components/DiffCompareModal.vue";
import DrawDrawer from "@/components/DrawDrawer.vue";
import PreflightModal from "@/components/PreflightModal.vue";
import RecoveryModal from "@/components/RecoveryModal.vue";
import type { WorkbenchEditorBus } from "@/components/FigureGroupNodeView.vue";
import { api, ApiError } from "@/api/client";
import {
  buildWorkbenchExtensions,
  extractSelectedPairIds,
  insertBilingualHeadingAfter,
  normalizeDocBeforeSave,
  splitOrInsertBilingualPair,
  updateBilingualViewState,
  type EditorViewMode,
} from "@/editor/extensions";
import { useCardSuggestStore } from "@/stores/cardSuggest";
import { useUiStore } from "@/stores/ui";
import type {
  ArticleDetail,
  ArticleDiffResponse,
  CardImageGeneration,
  CardItem,
  JobStatusResponse,
  PreviewResponse,
} from "@/types/workbench";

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
const titleInputRef = ref<HTMLTextAreaElement | null>(null);
const titleEnInputRef = ref<HTMLTextAreaElement | null>(null);
const authorInputRef = ref<HTMLInputElement | null>(null);
let loadedArticleId = "";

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
  scheduleSave();
}

function handleAuthorInput() {
  scheduleSave();
}

function focusAuthorInput() {
  if (showAgentOverlay.value) return;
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
  if (saveStatus.value === "saving") await flushSave();
  showPreflight.value = true;
}

function focusAfterZhTitle() {
  if (editorViewMode.value === "bilingual" && titleEnInputRef.value) {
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
  updateBilingualViewState(
    editor.value,
    {
      mode: editorViewMode.value,
      expandedPairIds: expandedPairIds.value,
      isTranslating: isAiTranslating.value,
    },
    options,
  );
}

function togglePairEn(pairId: string) {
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

// Drawer / Modals
const flashingCardId = ref<string | null>(null);
const drawCardId = ref<string | null>(null);
const showRecovery = ref(false);
const showPreflight = ref(false);
const showDiffModal = ref(false);
const showDoneSummary = ref(false);
const doneDiffStats = ref<ArticleDiffResponse["stats"] | null>(null);
const overlayDismissedJobId = ref<string | null>(null);
const jobPollFailed = ref(false);
const refreshingJobStatus = ref(false);
const articleRefreshFailed = ref(false);
const completedSyncFailed = ref(false);
const reloadingArticle = ref(false);
const convertDialog = ref<{ pairIds: string[]; previewLines: { zh: string; en: string }[] } | null>(null);
const convertBusy = ref(false);

let saveTimer: number | undefined;
let jobPollTimer: number | undefined;
let jobPollErrorCount = 0;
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

const bodyReadyCount = computed(
  () => bodyCards.value.filter((c) => c.state === "adopted" && Boolean(c.imageUrl)).length,
);

const coverReadyCount = computed(() =>
  coverCard.value && coverCard.value.state === "adopted" && coverCard.value.imageUrl ? 1 : 0,
);

const allActiveCards = computed<CardItem[]>(() =>
  coverCard.value ? [coverCard.value, ...bodyCards.value] : bodyCards.value,
);

const cardNavGeneratingCount = computed(
  () => allActiveCards.value.filter((c) => cardProgressState(c) === "generating").length,
);

const cardNavPendingAdoptCount = computed(
  () => allActiveCards.value.filter((c) => cardProgressState(c) === "pending-adopt").length,
);

const cardNavFailedCount = computed(
  () => allActiveCards.value.filter((c) => cardProgressState(c) === "failed").length,
);

const cardNavTone = computed<"generating" | "failed" | "pending-adopt" | "adopted" | "idle">(() => {
  if (cardNavGeneratingCount.value > 0) return "generating";
  if (cardNavFailedCount.value > 0) return "failed";
  if (cardNavPendingAdoptCount.value > 0) return "pending-adopt";
  if (allActiveCards.value.length > 0 && coverReadyCount.value + bodyReadyCount.value === allActiveCards.value.length) {
    return "adopted";
  }
  return "idle";
});

const activeImageGenCount = computed(
  () =>
    allActiveCards.value.filter(
      (c) => c.latestGeneration?.status === "queued" || c.latestGeneration?.status === "running",
    ).length,
);

const eligibleBatchGenCount = computed(
  () =>
    allActiveCards.value.filter((c) => {
      if (!c.prompt?.trim()) return false;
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

const coverStatusText = computed(() => {
  if (isCoverGenerating.value) return "撰写中…";
  if (isCoverSuggesting.value) return "调整方案中…";
  if (isCoverImageGenerating.value) return "生图中…";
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

const showAgentOverlay = computed(() => {
  const js = jobStatus.value;
  if (!js || js.invalidated || js.status === "completed" || js.status === "cancelled") return false;
  if (overlayDismissedJobId.value === js.id) return false;
  return js.stage === "translate" || js.stage === "plan";
});

const isCoverGenerating = computed(() => {
  if (!isAiRunning.value || !coverCard.value) return false;
  if (jobStatus.value?.stage === "translate" || jobStatus.value?.stage === "plan") return false;
  const meta = jobStatus.value?.cards?.[coverCard.value.id];
  return Boolean(meta && meta.status !== "done" && meta.status !== "failed");
});

const aiProgressPercent = computed(() => {
  const js = jobStatus.value;
  if (!js) return 0;
  if (js.status === "completed") return 100;
  if (js.stage === "translate") {
    const ratio = js.sectionsTotal ? js.sectionsDone / js.sectionsTotal : 0;
    return Math.max(8, Math.round(10 + ratio * 40));
  }
  if (js.stage === "plan") return 58;
  if (js.stage === "cards") {
    const ratio = js.promptsTotal ? js.promptsDone / js.promptsTotal : 0;
    return Math.min(96, Math.round(64 + ratio * 32));
  }
  return 100;
});

const aiStageHint = computed(() => {
  const js = jobStatus.value;
  if (!js) return "";
  if (jobPollFailed.value) {
    return "暂时无法获取进度，后台任务可能仍在运行，可点击「刷新状态」重新查询原任务。";
  }
  if (js.errorMessage) return js.errorMessage;
  if (js.stage === "translate") {
    return "正在并发整理中文并补译英文对照（点阵流光处即将落地），你随时可以直接修改中文正文，不会被覆盖。";
  }
  if (js.stage === "plan") {
    return js.stageNotice || "双语正文已就绪，正在规划章节标题、封面和正文配图。";
  }
  if (js.stage === "cards") {
    return `正在逐张撰写生图提示词（${js.promptsDone}/${js.promptsTotal}），已经点亮的卡片现在就可以先打开制作配图。`;
  }
  return "";
});

const proseNotes = computed(() => {
  const doc = (article.value?.document as { content?: Record<string, unknown>[] } | undefined)?.content || [];
  const list: { id: string; level: string; msg: string; before?: string; suggestedZh?: string; suggestedEn?: string }[] = [];
  for (const node of doc) {
    const attrs = (node.attrs || {}) as Record<string, unknown>;
    const note = attrs.proseNote as Record<string, unknown> | null | undefined;
    if (note && !note.dismissed) {
      list.push({
        id: String(attrs.pairId || attrs.id || ""),
        level: String(note.level || "warn"),
        msg: String(note.msg || ""),
        before: note.before ? String(note.before) : undefined,
        suggestedZh: note.suggestedZh ? String(note.suggestedZh) : undefined,
        suggestedEn: note.suggestedEn ? String(note.suggestedEn) : undefined,
      });
    }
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

function syncRemoteArticleInPoll(latest: ArticleDetail, forceDocSync = false) {
  if (!article.value) {
    applyArticleState(latest, true);
    return;
  }
  const editorDoc = editor.value ? (editor.value.getJSON() as Record<string, unknown>) : null;
  const slotsOutOfSync =
    editorDoc !== null && extractSlotGroupIds(editorDoc) !== extractSlotGroupIds(latest.document);
  const needsDocSync =
    saveStatus.value === "saved" &&
    (forceDocSync || slotsOutOfSync || latest.revision > article.value.revision);

  if (needsDocSync) {
    if (editor.value?.view.composing) {
      // 输入法组词期间绝不强制改写正文或移动光标，留待下次轮询同步
      return;
    }
    const prevPos = editor.value?.state.selection.from ?? null;
    applyArticleState(latest, true);
    if (prevPos !== null && editor.value && !editor.value.view.composing) {
      try {
        const maxPos = Math.max(1, editor.value.state.doc.content.size);
        const safePos = Math.min(prevPos, maxPos);
        editor.value.commands.setTextSelection(safePos);
      } catch {
        // 光标位置落到图卡原子节点边界时安全忽略，绝不中断轮询
      }
    }
  } else {
    // Stage 3 卡片提示词更新不改动正文结构：仅刷新 cards / groups 与预览，绝不打断光标和撤销栈
    article.value = {
      ...article.value,
      cards: latest.cards,
      groups: latest.groups,
      snapshotCount: latest.snapshotCount,
      updatedAt: latest.updatedAt,
    };
    refreshPreview();
  }
}

async function pollJob(jobId: string, skipInitialArticleFetch = false) {
  stopJobPolling();
  let st: JobStatusResponse;
  try {
    st = await api.getJob(jobId);
    jobPollErrorCount = 0;
    jobPollFailed.value = false;
    jobStatus.value = st;
  } catch {
    // 仅任务查询本身失败才计入连续失败次数；连续失败 6 次后提示并允许手动刷新原任务
    jobPollErrorCount += 1;
    if (jobPollErrorCount < 6 && article.value) {
      jobPollTimer = window.setTimeout(() => pollJob(jobId), 2500);
    } else {
      jobPollFailed.value = true;
      ui.showToast("暂时无法获取进度，请点击「刷新状态」重新查询");
    }
    return;
  }

  // 分开处理文章刷新：文章刷新失败不中断任务轮询
  const mustFetch = !skipInitialArticleFetch || st.status === "completed" || st.status === "partial_failed";
  let articleSynced = !mustFetch;
  if (article.value && mustFetch) {
    try {
      const latest = await api.getArticle(article.value.id);
      syncRemoteArticleInPoll(latest, st.status === "completed" && saveStatus.value === "saved");
      articleRefreshFailed.value = false;
      completedSyncFailed.value = false;
      articleSynced = true;
    } catch {
      articleRefreshFailed.value = true;
      if (st.status === "completed") {
        completedSyncFailed.value = true;
      }
    }
  }

  if (st.status === "queued" || st.status === "running") {
    jobPollTimer = window.setTimeout(() => pollJob(jobId), 1500);
  } else if (st.status === "completed") {
    if (articleSynced) {
      showDoneSummary.value = true;
      if (article.value) {
        api
          .getDiff(article.value.id)
          .then((d) => {
            doneDiffStats.value = d.stats;
          })
          .catch(() => {});
      }
      ui.showToast("AI 整理、双语补译与配图提示词已全部就绪，可点「对照原稿」核对改动");
    } else {
      showDoneSummary.value = false;
      ui.showToast("排版已完成，文章刷新失败，请点击「重新加载」获取最新内容");
    }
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

async function reloadCompletedArticle() {
  if (!article.value || reloadingArticle.value) return;
  if (saveStatus.value !== "saved") {
    ui.showToast("检测到未保存的编辑，已保留当前正文，请先保存或处理冲突后再重新加载");
    return;
  }
  reloadingArticle.value = true;
  try {
    const latest = await api.getArticle(article.value.id);
    syncRemoteArticleInPoll(latest, true);
    articleRefreshFailed.value = false;
    completedSyncFailed.value = false;
    if (jobStatus.value?.status === "completed") {
      showDoneSummary.value = true;
      api
        .getDiff(article.value.id)
        .then((d) => {
          doneDiffStats.value = d.stats;
        })
        .catch(() => {});
    }
    ui.showToast("已重新加载最新正文");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "文章刷新失败，请稍后重试");
  } finally {
    reloadingArticle.value = false;
  }
}

async function startAiAutoLayout() {
  if (!article.value) return;
  if (saveStatus.value === "saving") await flushSave();
  startingAi.value = true;
  showDoneSummary.value = false;
  doneDiffStats.value = null;
  overlayDismissedJobId.value = null;
  jobPollFailed.value = false;
  articleRefreshFailed.value = false;
  completedSyncFailed.value = false;
  try {
    const st = await api.startAutoLayout(article.value.id);
    jobStatus.value = st;
    ui.showToast("AI Agent 已开始自动排版，前两步将临时锁定编辑区");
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
  if (saveStatus.value === "saving") await flushSave();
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

async function dismissProseNote(nodeId: string) {
  if (!article.value || !editor.value) return;
  const doc = normalizeDocBeforeSave(editor.value.getJSON() as Record<string, unknown>) as {
    content?: Record<string, unknown>[];
  };
  for (const node of doc.content || []) {
    const attrs = (node.attrs || {}) as Record<string, unknown>;
    if ((attrs.pairId || attrs.id) === nodeId && attrs.proseNote) {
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
    isRemoteSync: () => applyingRemoteDoc,
    onTogglePairEn: (pairId) => togglePairEn(pairId),
    onGuardBlocked: (msg) => ui.showToast(msg),
  }),
  content: { type: "doc", content: [] },
  onUpdate: () => {
    if (applyingRemoteDoc || showAgentOverlay.value) return;
    scheduleSave();
  },
});

async function refreshPreview() {
  if (!article.value) return;
  try {
    previewData.value = await api.getPreview(article.value.id);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "渲染预览失败");
  }
}

function applyArticleState(next: ArticleDetail, syncEditorContent = true) {
  article.value = next;
  titleInput.value = next.title;
  titleEnInput.value = next.titleEn;
  authorInput.value = next.author;
  conflictMessage.value = "";
  saveStatus.value = "saved";
  pruneExpandedPairIds(next.document);
  if (syncEditorContent && editor.value) {
    applyingRemoteDoc = true;
    editor.value.commands.setContent(next.document, false);
    applyingRemoteDoc = false;
    syncViewPluginState();
  }
  nextTick(() => syncTitleHeights());
  refreshPreview();
}

async function loadArticle() {
  const id = String(route.params.id || "");
  if (!id) return;
  if (loadedArticleId !== id) {
    loadedArticleId = id;
    expandedPairIds.value = new Set();
    editorViewMode.value = readArticleViewMode(id);
  }
  stopJobPolling();
  stopImageGenPolling();
  jobPollErrorCount = 0;
  jobPollFailed.value = false;
  articleRefreshFailed.value = false;
  completedSyncFailed.value = false;
  showDoneSummary.value = false;
  doneDiffStats.value = null;
  overlayDismissedJobId.value = null;
  loading.value = true;
  try {
    const data = await api.getArticle(id);
    applyArticleState(data, true);
    const activeJobId = data.activeJob ? String((data.activeJob as Record<string, unknown>).id || "") : "";
    loading.value = false;
    await nextTick();
    if (editor.value && article.value) {
      applyingRemoteDoc = true;
      editor.value.commands.setContent(article.value.document, false);
      applyingRemoteDoc = false;
      syncViewPluginState();
    }
    syncTitleHeights();
    if (activeJobId) {
      await pollJob(activeJobId, true);
    } else {
      jobStatus.value = null;
    }
    ensureImageGenPolling();
  } catch (e) {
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

function cardProgressState(c: CardItem): "adopted" | "pending-adopt" | "generating" | "failed" | "pending" {
  const g = c.latestGeneration;
  const s = suggestStore.getEntry(c.id);
  if (s?.status === "revising" || g?.status === "queued" || g?.status === "running") return "generating";
  if (g?.isPendingAdopt && g?.asset) return "pending-adopt";
  if (c.state === "failed" || g?.status === "failed" || s?.status === "error") return "failed";
  if (c.state === "adopted" && c.imageUrl) return "adopted";
  return "pending";
}

function cardProgressLabel(c: CardItem): string {
  const s = suggestStore.getEntry(c.id);
  if (s?.status === "revising") return "改图中";
  const st = cardProgressState(c);
  if (st === "generating") return "生图中";
  if (st === "pending-adopt") return "待采用";
  if (st === "adopted") return "已采用";
  if (st === "failed") return "失败";
  return "待生图";
}

function jumpToCard(c: CardItem) {
  cardNavOpen.value = false;
  locateInEditor(c.id, false);
  locateInPreview(c.id);
  drawCardId.value = c.id;
}

function patchCardGenerations(items: CardImageGeneration[]) {
  if (!article.value || !items.length) return;
  const byCard = new Map(items.map((it) => [it.cardId, it]));
  let changed = false;
  let previewNeedsRefresh = false;
  const nextCards = article.value.cards.map((c) => {
    const incoming = byCard.get(c.id);
    if (!incoming) return c;
    const prev = c.latestGeneration;
    const prevStatus = prev?.status;
    if (
      prevStatus !== incoming.status ||
      prev?.assetId !== incoming.assetId ||
      prev?.isPendingAdopt !== incoming.isPendingAdopt
    ) {
      previewNeedsRefresh = true;
    }
    if (prevStatus === "queued" || prevStatus === "running") {
      if (incoming.status === "completed") {
        ui.showToast(`${cardLabel(c)} AI 生图完成，可在预览或槽位核对采用`);
      } else if (incoming.status === "failed") {
        ui.showToast(`${cardLabel(c)} AI 生图失败，可重试或改用手动上传`);
      }
    }
    changed = true;
    return { ...c, latestGeneration: incoming };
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

async function triggerCardImageGen(card: CardItem, promptOverride?: string) {
  if (!ui.auth.aiImageConfigured) {
    ui.showToast("服务端尚未配置 AI 生图模型，请使用手动上传");
    return;
  }
  try {
    const gen = await api.generateCardImage(card.id, promptOverride);
    patchCardGenerations([gen]);
    ui.showToast(`已启动「${cardLabel(card)}」AI 生图，请稍候…`);
    ensureImageGenPolling();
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

function scheduleSave() {
  window.clearTimeout(saveTimer);
  saveStatus.value = "saving";
  saveTimer = window.setTimeout(flushSave, 650);
}

function mergeLocalEditsIntoLatest(
  baseDoc: Record<string, unknown>,
  localDoc: Record<string, unknown>,
  latestDoc: Record<string, unknown>,
): Record<string, unknown> {
  const baseNodes = ((baseDoc.content as Record<string, unknown>[]) || []);
  const localNodes = ((localDoc.content as Record<string, unknown>[]) || []);
  const latestNodes = JSON.parse(JSON.stringify((latestDoc.content as Record<string, unknown>[]) || [])) as Record<
    string,
    unknown
  >[];

  const keyOf = (n: Record<string, unknown>): string => {
    const a = (n.attrs || {}) as Record<string, unknown>;
    return String(a.pairId || a.id || "");
  };
  const baseById = new Map(baseNodes.map((n) => [keyOf(n), JSON.stringify(n.content || [])]));
  const editedById = new Map<string, Record<string, unknown>>();

  for (const ln of localNodes) {
    const k = keyOf(ln);
    if (!k) continue;
    if (baseById.get(k) !== JSON.stringify(ln.content || [])) {
      const cloned = JSON.parse(JSON.stringify(ln)) as Record<string, unknown>;
      cloned.attrs = { ...((cloned.attrs || {}) as Record<string, unknown>), userEdited: true };
      editedById.set(k, cloned);
    }
  }

  for (let i = 0; i < latestNodes.length; i++) {
    const k = keyOf(latestNodes[i]);
    if (k && editedById.has(k)) {
      latestNodes[i] = editedById.get(k)!;
    }
  }
  return { type: "doc", content: latestNodes };
}

async function flushSave() {
  if (!article.value || !editor.value) return;
  window.clearTimeout(saveTimer);
  saveStatus.value = "saving";
  const baseDoc = article.value.document;
  const normalizedDoc = normalizeDocBeforeSave(editor.value.getJSON() as Record<string, unknown>);
  try {
    const updated = await api.updateArticle(article.value.id, {
      revision: article.value.revision,
      title: titleInput.value,
      titleEn: titleEnInput.value,
      author: authorInput.value,
      document: normalizedDoc,
    });
    // 仅更新 revision 和服务端元数据，不重置编辑器光标
    article.value = {
      ...updated,
      document: normalizedDoc,
    };
    saveStatus.value = "saved";
    conflictMessage.value = "";
    refreshPreview();
  } catch (e) {
    if (
      e instanceof ApiError &&
      e.status === 409 &&
      jobStatus.value &&
      (jobStatus.value.status === "queued" || jobStatus.value.status === "running")
    ) {
      // 后台 AI 任务刚刚推进了一章：按节点合并作者已改段落到最新稿，不产生假冲突
      try {
        const latest = await api.getArticle(article.value.id);
        const merged = mergeLocalEditsIntoLatest(baseDoc, normalizedDoc, latest.document);
        const savedMerged = await api.updateArticle(article.value.id, {
          revision: latest.revision,
          title: titleInput.value,
          titleEn: titleEnInput.value,
          author: authorInput.value,
          document: merged,
        });
        article.value = { ...savedMerged, document: merged };
        saveStatus.value = "saved";
        conflictMessage.value = "";
        refreshPreview();
        return;
      } catch {
        // 若二次合并仍冲突，降级为标准冲突提示
      }
    }
    if (e instanceof ApiError && e.status === 409) {
      saveStatus.value = "conflict";
      conflictMessage.value = e.message;
      ui.showToast("检测到跨窗口版本冲突，已保留本地未保存内容");
    } else {
      saveStatus.value = "error";
      ui.showToast(e instanceof ApiError ? e.message : "保存失败");
    }
  }
}

async function handleReviseCard(card: CardItem, feedback: string) {
  if (!article.value) return;
  await suggestStore.reviseAndGenerate({
    articleId: article.value.id,
    cardId: card.id,
    label: cardLabel(card),
    feedback,
    getRevision: () => article.value?.revision ?? 0,
    onArticleUpdated: (updated) => applyArticleState(updated, false),
    onTriggerGenerate: (nextCard, prompt) => triggerCardImageGen(nextCard, prompt),
  });
}

function openDrawerForCard(card: CardItem) {
  drawCardId.value = card.id;
  locateInPreview(card.id);
}

function locateInPreview(cardId: string) {
  const el = document.querySelector(`[data-preview-card-id="${cardId}"]`);
  if (el) {
    el.scrollIntoView({ behavior: "smooth", block: "center" });
  }
}

function locateInEditor(cardId: string, openDrawer = true) {
  mobileTab.value = "edit";
  const el = document.getElementById(`card-slot-${cardId}`);
  if (el) {
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    flashingCardId.value = cardId;
    window.setTimeout(() => {
      if (flashingCardId.value === cardId) flashingCardId.value = null;
    }, 1400);
    if (openDrawer) {
      const card = article.value?.cards.find((c) => c.id === cardId);
      if (card) {
        drawCardId.value = card.id;
      }
    }
  }
}

function onPreviewClick(e: MouseEvent) {
  const target = (e.target as HTMLElement | null)?.closest("[data-preview-card-id]") as HTMLElement | null;
  if (!target) return;
  const cid = target.dataset.previewCardId;
  if (cid) locateInEditor(cid);
}

function triggerConvert() {
  if (!editor.value) return;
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
  if (saveStatus.value === "saving") await flushSave();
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
      window.setTimeout(() => locateInEditor(firstCardId), 120);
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
  if (saveStatus.value === "saving") await flushSave();
  try {
    const res = await api.createSnapshot(article.value.id, article.value.revision, "手动记录恢复点");
    article.value.snapshotCount = res.snapshotCount;
    ui.showToast("已记录恢复点（每篇最多保留 5 个）");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "记录恢复点失败");
  }
}

async function handleUploadOriginalImage(nodeId: string, file: File) {
  if (!article.value) return;
  try {
    const res = await api.uploadOriginalImage(article.value.id, nodeId, article.value.revision, file);
    applyArticleState(res.article, true);
    ui.showToast("原稿图片已补传");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "补传图片失败");
  }
}

const noteStyles = [
  { tag: "elder", label: "师傅手记" },
  { tag: "robot", label: "机器人问" },
] as const;

function toggleParagraphStyle(tag: "blockquote" | "elder" | "robot") {
  if (!editor.value) return;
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
  scheduleSave();
}

const bus: WorkbenchEditorBus = {
  article,
  jobStatus,
  activeCardId: drawCardId,
  flashingCardId,
  onOpenDraw: (card) => openDrawerForCard(card),
  onGenerateCardImage: (card) => {
    void triggerCardImageGen(card);
  },
  onRetryCard: (cardId) => {
    retryJobUnit("card", cardId);
  },
  onUploadOriginalImage: handleUploadOriginalImage,
};
provide("workbenchBus", bus);

function onGlobalClick() {
  if (moreOpen.value) moreOpen.value = false;
  if (cardNavOpen.value) cardNavOpen.value = false;
}

function onGlobalKeydown(e: KeyboardEvent) {
  if (e.key === "Escape") {
    if (cardNavOpen.value) cardNavOpen.value = false;
    if (moreOpen.value) moreOpen.value = false;
  }
}

onMounted(() => {
  loadArticle();
  window.addEventListener("click", onGlobalClick);
  window.addEventListener("keydown", onGlobalKeydown);
  window.addEventListener("resize", syncTitleHeights);
});

onBeforeUnmount(() => {
  window.clearTimeout(saveTimer);
  stopJobPolling();
  stopImageGenPolling();
  window.removeEventListener("click", onGlobalClick);
  window.removeEventListener("keydown", onGlobalKeydown);
  window.removeEventListener("resize", syncTitleHeights);
});

watch(editor, (ed) => {
  if (ed && article.value) {
    applyingRemoteDoc = true;
    ed.commands.setContent(article.value.document, false);
    applyingRemoteDoc = false;
    syncViewPluginState();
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
    } else if (prevLocked && jobStatus.value?.stage === "cards" && isAiRunning.value) {
      ui.showToast("中英正文与配图槽位已就绪，编辑区已解锁，提示词继续后台逐张点亮");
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
          max-width: 320px;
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
        v-if="ui.auth.aiConfigured && ui.auth.aiTextModel"
        class="model-badge-pill hide-sm"
        :title="`当前文本模型：${ui.auth.aiTextProfileLabel || ''} · ${ui.auth.aiTextModel}（可在后台管理中切换）`"
      >
        <AppIcon name="ai" />
        <span>{{ ui.auth.aiTextModel }}</span>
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
          title="更多（对照原稿、恢复、导出）"
          aria-label="更多"
          @click="cardNavOpen = false; moreOpen = !moreOpen"
        >
          <AppIcon name="dots" />
        </button>
        <div v-if="moreOpen && article" class="dropdown-menu" role="menu">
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
            style="border: 0; padding: 7px 10px"
            :href="`/api/articles/${article.id}/export?format=clean_md`"
            download
          >
            <AppIcon name="download" />
            导出 article.md
          </a>
          <a
            class="ref-chip"
            style="border: 0; padding: 7px 10px"
            :href="`/api/articles/${article.id}/export?format=work_md`"
            download
          >
            <AppIcon name="download" />
            导出工作稿（含提示词）
          </a>
          <a
            class="ref-chip"
            style="border: 0; padding: 7px 10px"
            :href="`/api/articles/${article.id}/export?format=zip`"
            download
          >
            <AppIcon name="download" />
            导出稿件包 (.zip)
          </a>
        </div>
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
      <button type="button" class="primary" :disabled="!article" @click="openPreflight">
        <AppIcon name="send" />
        送入草稿箱
      </button>
    </header>

    <div class="workspace-switch">
      <button type="button" :class="{ primary: mobileTab === 'edit' }" @click="mobileTab = 'edit'">
        文章编辑
      </button>
      <button type="button" :class="{ primary: mobileTab === 'preview' }" @click="mobileTab = 'preview'">
        手机预览
      </button>
    </div>

    <div v-if="loading" style="padding: 48px; text-align: center; color: var(--muted)">
      正在载入稿件与配图状态...
    </div>

    <div v-else-if="article" class="workspace" :class="{ 'is-preview': mobileTab === 'preview' }">
      <!-- Left: Tiptap Bilingual Editor -->
      <section class="pane-left">
        <div class="editor-stage">
          <div class="editor-tools" :aria-disabled="showAgentOverlay ? 'true' : undefined">
          <button
            type="button"
            class="tool-icon"
            title="粗体"
            aria-label="粗体"
            :class="{ active: editor?.isActive('bold') }"
            @click="editor?.chain().focus().toggleBold().run()"
          >
            <AppIcon name="bold" />
          </button>
          <button
            type="button"
            class="tool-icon"
            title="高亮"
            aria-label="高亮"
            :class="{ active: editor?.isActive('highlight') }"
            @click="editor?.chain().focus().toggleHighlight().run()"
          >
            <AppIcon name="highlight" />
          </button>
          <button
            type="button"
            class="tool-icon"
            title="下划线"
            aria-label="下划线"
            :class="{ active: editor?.isActive('underline') }"
            @click="editor?.chain().focus().toggleUnderline().run()"
          >
            <AppIcon name="underline" />
          </button>
          <button
            type="button"
            class="tool-icon"
            title="行内代码"
            aria-label="行内代码"
            :class="{ active: editor?.isActive('code') }"
            @click="editor?.chain().focus().toggleCode().run()"
          >
            <AppIcon name="code" />
          </button>
          <button type="button" class="tool-icon" title="引用" aria-label="引用" @click="toggleParagraphStyle('blockquote')">
            <AppIcon name="quote" />
          </button>
          <button
            v-for="item in noteStyles" :key="item.tag" type="button"
            :title="item.label + '，再次点击恢复正文'"
            :aria-pressed="!!editor?.isActive('bilingualPair', { tag: item.tag })"
            :class="{ active: editor?.isActive('bilingualPair', { tag: item.tag }) }"
            :disabled="showAgentOverlay"
            @click="toggleParagraphStyle(item.tag)"
          >{{ item.label }}</button>
          <button
            type="button"
            class="tool-icon"
            title="撤销"
            aria-label="撤销"
            @click="editor?.chain().focus().undo().run()"
          >
            <AppIcon name="undo" />
          </button>
          <span class="divider" />
          <button
            type="button"
            title="在光标处拆段或插入新段落"
            @click="editor && splitOrInsertBilingualPair(editor)"
          >
            拆段
          </button>
          <button
            type="button"
            title="在当前块后插入章节小标题"
            @click="editor && insertBilingualHeadingAfter(editor)"
          >
            + 标题
          </button>
          <button type="button" class="link" @click="triggerConvert">
            <AppIcon name="img" />
            转为配图
          </button>
          <div class="editor-tools-right">
            <div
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
                <span class="card-nav-count">{{ coverReadyCount + bodyReadyCount }}/{{ allActiveCards.length }}</span>
                <AppIcon name="chevronDown" class="card-nav-caret" :class="{ 'is-open': cardNavOpen }" />
              </button>

              <div v-if="cardNavOpen" class="card-nav-popover" role="region" aria-label="配图导航">
                <div class="card-nav-popover-head">
                  <strong>配图导航</strong>
                  <small class="card-progress-count">
                    已采用 {{ coverReadyCount + bodyReadyCount }}/{{ allActiveCards.length }}
                    <template v-if="cardNavGeneratingCount > 0"> · 生成中 {{ cardNavGeneratingCount }}</template>
                    <template v-if="cardNavPendingAdoptCount > 0"> · 待采用 {{ cardNavPendingAdoptCount }}</template>
                    <template v-if="cardNavFailedCount > 0"> · 失败 {{ cardNavFailedCount }}</template>
                  </small>
                </div>
                <div class="card-nav-popover-grid">
                  <button
                    v-for="c in allActiveCards"
                    :key="c.id"
                    type="button"
                    class="card-nav-pill"
                    :class="[`is-${cardProgressState(c)}`, { 'is-active': drawCardId === c.id }]"
                    :title="`${cardLabel(c)} · ${cardProgressLabel(c)}`"
                    @click="jumpToCard(c)"
                  >
                    <span v-if="cardProgressState(c) === 'generating'" class="ai-pulse-dot" />
                    <span v-else class="card-nav-dot" />
                    <span>{{ cardLabel(c) }}</span>
                    <small v-if="cardProgressState(c) !== 'adopted'">{{ cardProgressLabel(c) }}</small>
                  </button>
                </div>
              </div>
            </div>
            <button
              v-if="ui.auth.aiImageConfigured && (eligibleBatchGenCount > 0 || activeImageGenCount > 0)"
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
              v-if="ui.auth.aiConfigured && !hasAiLayout"
              type="button"
              class="outline"
              :disabled="startingAi"
              @click="startAiAutoLayout"
            >
              <AppIcon name="ai" />
              AI 排版
            </button>
          </div>
        </div>

        <div ref="editorScrollRef" class="editor-scroll">
          <div
            class="paper-inner"
            :class="{
              'is-mode-zh': editorViewMode === 'zh',
              'is-mode-bilingual': editorViewMode === 'bilingual',
              'is-ai-translating': isAiTranslating,
              'is-ai-planning': isAiPlanning,
            }"
          >
            <!-- Sticky Live AI Progress Card (Visible after Stage 3 unlocks editor, or if overlay dismissed) -->
            <div
              v-if="!showAgentOverlay && jobStatus && jobStatus.status !== 'completed' && !jobStatus.invalidated"
              class="ai-stage-card"
              :class="{ 'is-warn': jobStatus.status === 'partial_failed' || jobPollFailed }"
            >
              <div class="ai-stage-top">
                <img class="ai-stage-bot" src="/assets/robot-cameo.png" alt="" />
                <div class="ai-step-pills">
                  <span class="ai-step-pill is-done">✓ 原稿已载入</span>
                  <span
                    class="ai-step-pill"
                    :class="
                      jobStatus.stage === 'translate'
                        ? 'is-active'
                        : 'is-done'
                    "
                  >
                    <span v-if="jobStatus.stage === 'translate'" class="ai-pulse-dot" />
                    <template v-else>✓ </template>
                    整理与补译 {{ jobStatus.sectionsDone }}/{{ jobStatus.sectionsTotal }}
                  </span>
                  <span
                    class="ai-step-pill"
                    :class="
                      jobStatus.stage === 'plan'
                        ? 'is-active'
                        : jobStatus.stage === 'cards' || jobStatus.promptsTotal > 0
                          ? 'is-done'
                          : ''
                    "
                  >
                    <span v-if="jobStatus.stage === 'plan'" class="ai-pulse-dot" />
                    <template v-else-if="jobStatus.stage === 'cards' || jobStatus.promptsTotal > 0">✓ </template>
                    规划章节与配图
                  </span>
                  <span
                    class="ai-step-pill"
                    :class="
                      jobStatus.stage === 'cards'
                        ? 'is-active'
                        : ''
                    "
                  >
                    <span v-if="jobStatus.stage === 'cards'" class="ai-pulse-dot" />
                    生图提示词 {{ jobStatus.promptsDone }}/{{ jobStatus.promptsTotal }}
                  </span>
                </div>
                <i class="spacer" />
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
              <small style="color: var(--ink-2); display: block; margin-top: 8px; line-height: 1.5">
                {{ aiStageHint }}
              </small>
              <small
                v-if="articleRefreshFailed && !jobPollFailed"
                style="color: var(--warn); display: block; margin-top: 4px; line-height: 1.45"
              >
                文章正文暂未刷新成功，仍在持续查询任务进度。
              </small>
              <div class="ai-progress-track">
                <div class="ai-progress-fill" :style="{ width: `${aiProgressPercent}%` }" />
              </div>
              <div
                v-if="jobStatus.chunks.some((c) => c.status === 'failed')"
                style="margin-top: 8px; display: flex; flex-direction: column; gap: 6px"
              >
                <div
                  v-for="ch in jobStatus.chunks.filter((c) => c.status === 'failed')"
                  :key="ch.chunkId"
                  class="row"
                  style="flex-wrap: wrap; gap: 8px"
                >
                  <button
                    type="button"
                    class="error"
                    @click="retryJobUnit('chunk', ch.chunkId)"
                  >
                    重试 {{ ch.label }}
                  </button>
                  <small v-if="ch.error" style="color: var(--err); line-height: 1.45">
                    {{ ch.error }}
                  </small>
                </div>
              </div>
              <div
                v-if="Object.values(jobStatus.cards).some((c) => c.status === 'failed')"
                class="row"
                style="margin-top: 8px; flex-wrap: wrap"
              >
                <button
                  v-for="fc in Object.values(jobStatus.cards).filter((c) => c.status === 'failed')"
                  :key="fc.cardId"
                  type="button"
                  class="error"
                  @click="retryJobUnit('card', fc.cardId)"
                >
                  重试失败卡片 {{ fc.isCover ? "封面" : fc.cardId.slice(-4) }}
                </button>
              </div>
            </div>

            <!-- Completed Job but Article Refresh Failed Bar -->
            <div v-if="completedSyncFailed && jobStatus?.status === 'completed'" class="ai-done-bar is-warn">
              <strong style="color: var(--warn)">排版已完成，文章刷新失败</strong>
              <span style="color: var(--ink-2)">
                后台排版已完成，当前页面尚未同步最新正文，请手动重新加载（不会覆盖未保存编辑）。
              </span>
              <i class="spacer" />
              <button type="button" class="primary" :disabled="reloadingArticle" @click="reloadCompletedArticle">
                {{ reloadingArticle ? "加载中…" : "重新加载" }}
              </button>
            </div>

            <!-- Non-intrusive Completion Summary Bar -->
            <div v-if="showDoneSummary && !completedSyncFailed && jobStatus?.status === 'completed'" class="ai-done-bar">
              <strong style="color: var(--green)">✓ AI 排版完成</strong>
              <span v-if="doneDiffStats" style="color: var(--ink-2)">
                润色 {{ doneDiffStats.polishedCount }} 段中文 · 补译 {{ doneDiffStats.translatedCount }} 段英文 · 规划 {{ doneDiffStats.hasCover ? "1 封面 + " : "" }}{{ doneDiffStats.bodyCardCount }} 正文图
              </span>
              <span v-else style="color: var(--ink-2)">
                全篇中文整理、英文对照与配图提示词已就绪
              </span>
              <i class="spacer" />
              <button type="button" class="primary" @click="showDiffModal = true">
                对照原稿
              </button>
              <button type="button" class="ghost" aria-label="关闭完成条" @click="showDoneSummary = false">
                ×
              </button>
            </div>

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
                  <button type="button" class="ghost" @click="dismissProseNote(pn.id)">知道了</button>
                </div>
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
          </div>
        </div>

          <!-- Two-Stage Frosted Agent Progress Overlay (Locks editor during Stage 1 & Stage 2) -->
          <Transition name="agent-overlay">
            <AgentProgressOverlay
              v-if="showAgentOverlay && jobStatus"
              :job="jobStatus"
              :progress-percent="aiProgressPercent"
              :poll-failed="jobPollFailed"
              :refreshing="refreshingJobStatus"
              :article-refresh-failed="articleRefreshFailed"
              @leave="router.push('/')"
              @retry="(tt, tid) => retryJobUnit(tt, tid)"
              @refresh="refreshJobStatus"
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
          <i class="spacer" />
          <span
            v-if="isAiRunning"
            class="ai-step-pill is-done"
            style="font-size: 11.5px"
          >
            <span class="ai-pulse-dot" />
            AI 排版中
          </span>
        </div>
        <div class="preview-scroll">
          <div class="phone-frame" @click="onPreviewClick">
            <div class="phone-article-header">
              <h1>{{ titleInput }}</h1>
              <p v-if="titleEnInput" class="en-sub">{{ titleEnInput }}</p>
              <button
                type="button"
                class="byline byline-editable"
                :class="{ 'is-empty': !authorInput.trim() }"
                title="点击修改作者（对应公众号后台作者）"
                @click="focusAuthorInput"
              >
                {{ authorInput.trim() || "未填写作者（点击填写）" }}
              </button>
            </div>
            <div v-if="previewData" v-html="previewData.html" />
            <div v-else style="color: #888; font-size: 13px">正在渲染预览…</div>
          </div>
        </div>
      </section>
    </div>

    <!-- Unified Right Artwork Drawer -->
    <DrawDrawer
      v-if="article && drawCard"
      :card="drawCard"
      :group="drawGroup"
      :all-cards="allActiveCards"
      :article-id="article.id"
      :revision="article.revision"
      @close="drawCardId = null"
      @updated="(a) => applyArticleState(a, false)"
      @restored="(a) => { drawCardId = null; applyArticleState(a, true); }"
      @switch-card="(c) => (drawCardId = c.id)"
      @generate-image="(c, p) => triggerCardImageGen(c, p)"
      @revise-card="handleReviseCard"
    />

    <!-- Whole-Paragraph Conversion Confirmation Modal -->
    <ConvertModal
      v-if="convertDialog"
      :pair-ids="convertDialog.pairIds"
      :preview-lines="convertDialog.previewLines"
      :busy="convertBusy"
      @close="convertDialog = null"
      @confirm="confirmConvert"
    />

    <!-- Recovery Modal -->
    <RecoveryModal
      v-if="article && showRecovery"
      :article-id="article.id"
      :revision="article.revision"
      @close="showRecovery = false"
      @restored="(a) => { showRecovery = false; applyArticleState(a, true); }"
    />

    <!-- Before / After Diff Compare Modal -->
    <DiffCompareModal
      v-if="article && showDiffModal"
      :article-id="article.id"
      :revision="article.revision"
      @close="showDiffModal = false"
      @restored-group="(a) => applyArticleState(a, true)"
    />

    <!-- Pre-flight & Export Modal -->
    <PreflightModal
      v-if="article && showPreflight"
      :article="article"
      @close="showPreflight = false"
      @updated="(a) => applyArticleState(a, false)"
      @open-draw="(c) => { showPreflight = false; drawCardId = c.id; }"
      @locate-card="(cid) => { showPreflight = false; locateInEditor(cid); }"
    />
  </div>
</template>
