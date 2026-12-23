<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import AppIcon from "@/components/AppIcon.vue";
import { api, ApiError } from "@/api/client";
import { useUiStore } from "@/stores/ui";
import { deriveStageFromSummary, type DerivedArticleStage } from "@/utils/articleStage";
import {
  formatHtmlPasteSummary,
  htmlToCleanMarkdown,
  shouldConvertHtmlPaste,
} from "@/utils/pasteToMarkdown";
import type { ArticleSummary } from "@/types/workbench";

const LAST_OPENED_ARTICLE_KEY = "hitWorkbenchLastArticleId";

const router = useRouter();
const ui = useUiStore();

const inputText = ref("");
const pendingFile = ref<File | null>(null);
const fileNotice = ref("");
const richPasteFallback = ref<{ plainText: string; summary: string } | null>(null);
const dragOver = ref(false);
const inputFocused = ref(false);
const submitting = ref(false);
const deleteTarget = ref<ArticleSummary | null>(null);
const deleting = ref(false);
const rawInputEl = ref<HTMLTextAreaElement | null>(null);

const IDLE_GREETINGS = [
  "茶泡好了，丢段排障笔记进来聊聊？",
  "扫完今天的线上坑了？进来歇会儿记一笔～",
  "不用写得多工整，三行吐槽也能成篇。",
  "手头没原稿？点左侧「试用 HL7 示例」逛逛。",
];
const greetingIdx = ref(0);
const mascotBounce = ref(false);

const hasDraftInput = computed(() => Boolean(pendingFile.value || inputText.value.trim()));

const mascotMood = computed<"submitting" | "drag" | "ready" | "focused" | "idle">(() => {
  if (submitting.value) return "submitting";
  if (dragOver.value) return "drag";
  if (hasDraftInput.value) return "ready";
  if (inputFocused.value) return "focused";
  return "idle";
});

const mascotBubble = computed(() => {
  switch (mascotMood.value) {
    case "submitting":
      return "师徒开工中，这就带你进工作台…";
    case "drag":
      return "稳稳接住！松手就帮你收进茶桌～";
    case "ready":
      return pendingFile.value || fileNotice.value
        ? "好料已就位，点「一键排版」马上开工。"
        : "有料！点「一键排版」，剩下的交给我们。";
    case "focused":
      return "洗耳恭听，直接粘贴或拖文件进来就行～";
    default:
      return IDLE_GREETINGS[greetingIdx.value];
  }
});

function nudgeMascot() {
  if (mascotMood.value === "idle") {
    greetingIdx.value = (greetingIdx.value + 1) % IDLE_GREETINGS.length;
  }
  mascotBounce.value = false;
  requestAnimationFrame(() => {
    mascotBounce.value = true;
    window.setTimeout(() => {
      mascotBounce.value = false;
    }, 420);
  });
  if (!pendingFile.value) {
    rawInputEl.value?.focus();
  }
}

const articles = ref<ArticleSummary[]>([]);
const allUnfilteredArticles = ref<ArticleSummary[]>([]);
const searchQuery = ref("");
const loadingList = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);
const lastOpenedId = ref("");
let listRequestSeq = 0;
let searchDebounceTimer: number | undefined;

function readLastOpenedId(): string {
  try {
    return window.localStorage.getItem(LAST_OPENED_ARTICLE_KEY) || "";
  } catch {
    return "";
  }
}

const lastVisitedArticle = computed<ArticleSummary | null>(() => {
  if (!lastOpenedId.value) return null;
  return allUnfilteredArticles.value.find((a) => a.id === lastOpenedId.value) || null;
});

const lastVisitedStage = computed<DerivedArticleStage | null>(() =>
  lastVisitedArticle.value ? deriveStageFromSummary(lastVisitedArticle.value) : null,
);

function stageOf(item: ArticleSummary): DerivedArticleStage {
  return deriveStageFromSummary(item);
}

function coverProgressText(item: ArticleSummary): string {
  if (item.coverState === "generating") return "封面生成中";
  if (item.coverState === "pending-adopt" || item.coverPendingAdopt) return "封面待核对";
  if (item.coverState === "failed") return "封面失败";
  if (item.coverState === "stale") return "封面待核对变更";
  if (item.coverReady === 1) return "封面已采用";
  return "封面待制作";
}

function openArticleByStage(item: ArticleSummary) {
  const st = deriveStageFromSummary(item);
  if (st.routeAction) {
    void router.push({ path: `/articles/${item.id}`, query: { action: st.routeAction } });
    return;
  }
  void router.push(`/articles/${item.id}`);
}

async function fetchList() {
  const seq = ++listRequestSeq;
  const query = searchQuery.value.trim();
  loadingList.value = true;
  try {
    const res = await api.listArticles(query);
    if (seq !== listRequestSeq) return;
    articles.value = res.items;
    if (!query) {
      allUnfilteredArticles.value = res.items;
    }
  } catch (e) {
    if (seq !== listRequestSeq) return;
    ui.showToast(e instanceof ApiError ? e.message : "加载团队稿件失败");
  } finally {
    if (seq === listRequestSeq) {
      loadingList.value = false;
    }
  }
}

function onSearchInput() {
  window.clearTimeout(searchDebounceTimer);
  searchDebounceTimer = window.setTimeout(() => {
    void fetchList();
  }, 180);
}

async function loadHl7Sample() {
  try {
    const res = await api.getHl7Sample();
    pendingFile.value = null;
    richPasteFallback.value = null;
    fileNotice.value = `已载入示例：${res.filename}`;
    inputText.value = res.text;
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "加载示例失败");
  }
}

async function handlePickedFile(file: File | undefined | null) {
  if (!file) return;
  const ext = file.name.split(".").pop()?.toLowerCase() || "";
  if (ext === "doc") {
    ui.showToast("暂不支持旧版 .doc 文件，请另存为 .docx 或直接粘贴正文");
    return;
  }
  if (!["md", "markdown", "txt", "docx"].includes(ext)) {
    ui.showToast("请选择 .md、.txt 或 .docx 文件");
    return;
  }
  if (inputText.value.trim() && !window.confirm(`导入文件「${file.name}」将替换当前输入框内容，是否继续？`)) {
    return;
  }

  if (ext === "docx") {
    pendingFile.value = file;
    richPasteFallback.value = null;
    inputText.value = "";
    fileNotice.value = `已就绪 Word 文件：${file.name}（${Math.max(1, Math.round(file.size / 1024))} KB），点击「一键排版」解析入库`;
    return;
  }

  try {
    const text = await file.text();
    if (!text.trim()) {
      ui.showToast("文件内容为空，请重新选择");
      return;
    }
    pendingFile.value = null;
    richPasteFallback.value = null;
    inputText.value = text;
    fileNotice.value = `已读取文件：${file.name}`;
  } catch {
    ui.showToast("读取文件失败，请重选或粘贴正文");
  }
}

function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement;
  const f = input.files?.[0];
  input.value = "";
  handlePickedFile(f);
}

function onDrop(e: DragEvent) {
  dragOver.value = false;
  handlePickedFile(e.dataTransfer?.files?.[0]);
}

function clearFile() {
  pendingFile.value = null;
  fileNotice.value = "";
}

function onRawPaste(e: ClipboardEvent) {
  if (pendingFile.value) return;
  const html = e.clipboardData?.getData("text/html") || "";
  const plain = e.clipboardData?.getData("text/plain") || "";
  if (!shouldConvertHtmlPaste(html, plain)) return;

  const { markdown, stats } = htmlToCleanMarkdown(html);
  const normalizedPlain = plain.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  if (!markdown || markdown === normalizedPlain.trim()) return;

  e.preventDefault();
  const el = rawInputEl.value;
  const start = el ? el.selectionStart : inputText.value.length;
  const end = el ? el.selectionEnd : inputText.value.length;
  const before = inputText.value.slice(0, start);
  const after = inputText.value.slice(end);

  const mdResult = `${before}${markdown}${after}`;
  const plainResult = `${before}${normalizedPlain}${after}`;

  inputText.value = mdResult;
  fileNotice.value = "";
  richPasteFallback.value = {
    plainText: plainResult,
    summary: formatHtmlPasteSummary(stats),
  };

  const caretPos = start + markdown.length;
  requestAnimationFrame(() => {
    if (rawInputEl.value) {
      rawInputEl.value.selectionStart = caretPos;
      rawInputEl.value.selectionEnd = caretPos;
    }
  });
}

function revertToPlainPaste() {
  if (!richPasteFallback.value) return;
  inputText.value = richPasteFallback.value.plainText;
  richPasteFallback.value = null;
  ui.showToast("已切换为纯文本粘贴");
}

function dismissRichPasteNotice() {
  richPasteFallback.value = null;
}

async function startWorkbench() {
  if (!pendingFile.value && !inputText.value.trim()) return;
  submitting.value = true;
  const clickStartMs = Date.now();
  try {
    const created = pendingFile.value
      ? await api.importArticleFile(pendingFile.value)
      : await api.createArticleText(inputText.value.trim(), "", "md");
    if (ui.auth.aiConfigured) {
      try {
        const started = await api.startAutoLayout(created.id);
        try {
          window.sessionStorage.setItem(`hitLayoutClickTs:${started.id}`, String(clickStartMs));
        } catch {
          // ignore storage restriction
        }
        ui.showToast("原稿已载入，后台已启动整理翻译与图文规划");
      } catch {
        ui.showToast("原稿已载入（可在工作台手动启动 AI 排版）");
      }
    } else {
      ui.showToast("原稿已载入并保存至团队列表");
    }
    router.push(`/articles/${created.id}`);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "导入失败，请核对文件内容");
  } finally {
    submitting.value = false;
  }
}

function fmtRelative(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime();
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return "刚刚";
  if (mins < 60) return `${mins} 分钟前`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs} 小时前`;
  return new Date(iso).toLocaleDateString("zh-CN");
}

function scrollToTeam() {
  document.getElementById("team-section")?.scrollIntoView({ behavior: "smooth" });
}

function askDeleteArticle(item: ArticleSummary) {
  deleteTarget.value = item;
}

async function confirmDeleteArticle() {
  if (!deleteTarget.value || deleting.value) return;
  const target = deleteTarget.value;
  deleting.value = true;
  try {
    await api.deleteArticle(target.id);
    articles.value = articles.value.filter((a) => a.id !== target.id);
    allUnfilteredArticles.value = allUnfilteredArticles.value.filter((a) => a.id !== target.id);
    if (lastOpenedId.value === target.id) {
      lastOpenedId.value = "";
      try {
        window.localStorage.removeItem(LAST_OPENED_ARTICLE_KEY);
      } catch {
        // ignore storage restriction
      }
    }
    deleteTarget.value = null;
    ui.showToast(`已删除稿件「${target.title}」`);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "删除稿件失败");
  } finally {
    deleting.value = false;
  }
}

onMounted(() => {
  lastOpenedId.value = readLastOpenedId();
  void fetchList();
});

onBeforeUnmount(() => {
  window.clearTimeout(searchDebounceTimer);
});
</script>

<template>
  <div>
    <header class="app-header">
      <strong class="logo" @click="router.push('/')">
        <img class="logo-mark" src="/assets/logo-ip-128.png" width="26" height="26" alt="HIT 扫地僧" />
        <span>HIT 扫地僧</span>
      </strong>
      <span class="divider hide-sm" />
      <span class="subtitle hide-sm">图文排版工作台</span>
      <i style="flex: 1" />
      <button type="button" class="ghost" @click="scrollToTeam">
        <AppIcon name="team" />
        团队稿件
      </button>
      <button type="button" class="ghost" @click="ui.toggleTheme()">
        <AppIcon name="sliders" />
        <span>{{ ui.theme === "dark" ? "浅色" : "深色" }}</span>
      </button>
      <button type="button" class="ghost" @click="router.push('/admin')">
        <AppIcon name="gear" />
        后台管理
      </button>
    </header>

    <div class="dot-canvas">
      <section class="home-wrap">
        <div v-if="lastVisitedArticle && lastVisitedStage" class="resume-bar">
          <div class="resume-main">
            <span class="resume-tag">继续上次稿件</span>
            <button
              type="button"
              class="resume-title-link"
              @click="router.push(`/articles/${lastVisitedArticle.id}`)"
            >
              {{ lastVisitedArticle.title || "未命名稿件" }}
            </button>
            <span
              class="status-badge"
              :class="`is-${lastVisitedStage.tone}`"
              :title="lastVisitedStage.statusTooltip"
            >
              <span v-if="lastVisitedStage.tone === 'running'" class="ai-pulse-dot" />
              {{ lastVisitedStage.statusText }}
            </span>
            <small v-if="lastVisitedStage.secondaryText" class="resume-sub">
              {{ lastVisitedStage.secondaryText }}
            </small>
          </div>
          <div class="resume-actions">
            <button
              type="button"
              class="outline"
              @click="openArticleByStage(lastVisitedArticle)"
            >
              {{ lastVisitedStage.homeActionLabel }}
              <AppIcon name="arrow" />
            </button>
          </div>
        </div>

        <div class="hero-shell">
          <div class="hero-main">
            <div class="hero-head">
              <div class="hero">
                <h1><label for="raw-input">今天想分享什么？</label></h1>
                <p>贴入中文稿或上传 Markdown / Word，统一管理双语正文、配图提示词与手机版预览。</p>
              </div>
            </div>

            <div
              class="composer"
              :class="{ 'drag-over': dragOver }"
              @dragover.prevent="dragOver = true"
              @dragleave="dragOver = false"
              @drop.prevent="onDrop"
            >
              <textarea
                id="raw-input"
                ref="rawInputEl"
                v-model="inputText"
                :disabled="Boolean(pendingFile)"
                placeholder="粘贴中文纯文本、Markdown 或直接从公众号/飞书复制富文本，也可拖入 .md、.txt、.docx 文件..."
                @focus="inputFocused = true"
                @blur="inputFocused = false"
                @paste="onRawPaste"
                @input="richPasteFallback = null"
              />
              <div v-if="fileNotice" class="file-info">
                <span>{{ fileNotice }}</span>
                <button type="button" class="ghost" @click="clearFile">清除</button>
              </div>
              <div v-else-if="richPasteFallback" class="file-info">
                <span>{{ richPasteFallback.summary }}</span>
                <div class="row" style="gap: 4px">
                  <button type="button" class="ghost" @click="revertToPlainPaste">改用纯文本</button>
                  <button type="button" class="ghost" @click="dismissRichPasteNotice">关闭</button>
                </div>
              </div>
              <div class="row composer-bar">
                <button type="button" class="ghost" @click="fileInput?.click()">
                  <AppIcon name="up" />
                  上传文件
                </button>
                <input ref="fileInput" type="file" hidden accept=".md,.markdown,.txt,.docx" @change="onFileChange" />
                <span class="divider" />
                <button type="button" class="link" @click="loadHl7Sample">
                  <AppIcon name="file" />
                  试用 HL7 示例
                </button>
                <i class="spacer" />
                <button
                  type="button"
                  class="primary big"
                  :disabled="submitting || (!pendingFile && !inputText.trim())"
                  @click="startWorkbench"
                >
                  <AppIcon name="star" />
                  {{ submitting ? "正在载入..." : "一键排版" }}
                </button>
              </div>
            </div>
          </div>

          <aside
            class="hero-stage"
            :class="[`mood-${mascotMood}`, { 'is-bouncing': mascotBounce }]"
            @dragover.prevent="dragOver = true"
            @dragleave="dragOver = false"
            @drop.prevent="onDrop"
          >
            <div class="mascot-bubble" role="status" aria-live="polite">
              <span>{{ mascotBubble }}</span>
            </div>
            <button
              type="button"
              class="mascot-stage-btn"
              title="点击和师徒打个招呼，并聚焦输入框"
              @click="nudgeMascot"
            >
              <img
                class="mascot-tea-art"
                src="/assets/hero-tea-welcome.png"
                width="667"
                height="680"
                alt="老师傅与小机器人在茶桌前迎客"
              />
            </button>
          </aside>
        </div>

        <div id="team-section" class="row team-head">
          <h2>团队稿件</h2>
          <span class="total-pill">{{ articles.length }} 篇</span>
          <i class="spacer" />
          <label class="search-box">
            <AppIcon name="search" />
            <input
              v-model="searchQuery"
              placeholder="搜索标题或署名..."
              aria-label="搜索标题"
              @input="onSearchInput"
            />
          </label>
        </div>

        <div class="table-card">
          <div class="tr th">
            <span>文章</span>
            <span class="hide-sm">署名</span>
            <span class="hide-sm">配图进度</span>
            <span class="hide-sm">状态</span>
            <span class="hide-sm">最近修改</span>
            <span>操作</span>
          </div>

          <div v-if="loadingList" style="padding: 24px; text-align: center; color: var(--muted)">
            正在读取团队稿件列表...
          </div>
          <div v-else-if="!articles.length" style="padding: 28px; text-align: center; color: var(--muted)">
            暂无稿件。可在上方粘贴正文、上传 Word/Markdown，或点「试用 HL7 示例」体验。
          </div>
          <div v-for="item in articles" :key="item.id" class="tr">
            <div class="row" style="min-width: 0">
              <img v-if="item.coverUrl" :src="item.coverUrl" alt="" class="thumb" />
              <span v-else class="thumb-placeholder"><AppIcon name="file" /></span>
              <button
                type="button"
                class="tr-title-btn"
                :title="item.title"
                @click="router.push(`/articles/${item.id}`)"
              >
                {{ item.title }}
              </button>
              <span
                v-if="item.readingLayout === 'paired'"
                class="orig-en-badge"
                style="font-size: 10.5px; flex-shrink: 0"
                title="历史逐段对照版式稿件"
              >
                历史逐段稿
              </span>
            </div>
            <span class="hide-sm">{{ item.author }}</span>
            <div class="counts hide-sm">
              <span>
                正文已采用 {{ item.bodyReady }}/{{ item.bodyTotal }}
                <template v-if="item.bodyPendingAdopt"> · 待核对 {{ item.bodyPendingAdopt }}</template>
              </span>
              <span class="counts-cover">{{ coverProgressText(item) }}</span>
            </div>
            <div class="status-cell hide-sm">
              <em
                class="status-badge"
                :class="`is-${stageOf(item).tone}`"
                :title="stageOf(item).statusTooltip"
              >
                <span v-if="stageOf(item).tone === 'running'" class="ai-pulse-dot" />
                {{ stageOf(item).statusText }}
              </em>
              <small v-if="stageOf(item).secondaryText" class="status-sub">
                {{ stageOf(item).secondaryText }}
              </small>
            </div>
            <small class="hide-sm" style="color: var(--muted)">{{ fmtRelative(item.updatedAt) }}</small>
            <div class="tr-actions">
              <button type="button" class="link" @click="openArticleByStage(item)">
                {{ stageOf(item).homeActionLabel }}
                <AppIcon name="arrow" />
              </button>
              <button
                type="button"
                class="icon-btn danger"
                title="删除这篇稿件"
                :aria-label="`删除稿件 ${item.title}`"
                @click="askDeleteArticle(item)"
              >
                <AppIcon name="trash" />
              </button>
            </div>
          </div>
        </div>
      </section>
    </div>

    <!-- Delete Article Confirmation Modal -->
    <Transition name="modal-dialog">
      <div v-if="deleteTarget" class="modal-backdrop" @click.self="!deleting && (deleteTarget = null)">
        <div class="modal-panel" role="dialog" aria-label="确认删除稿件" style="max-width: 420px">
          <div class="row modal-title-row">
            <h2>确认删除这篇稿件？</h2>
            <i class="spacer" />
            <button type="button" class="close" :disabled="deleting" aria-label="关闭" @click="deleteTarget = null">
              ×
            </button>
          </div>
          <p style="margin: 0 0 8px; font-size: 14px; color: var(--ink)">
            <strong>{{ deleteTarget.title || "未命名稿件" }}</strong>
          </p>
          <p style="margin: 0 0 18px; font-size: 13px; color: var(--muted); line-height: 1.6">
            删除后将同步移除该稿件的正文、恢复点和本地配图文件，无法撤销；已经推送到微信公众号草稿箱的内容不受影响。
          </p>
          <div class="row" style="justify-content: flex-end; gap: 8px">
            <button type="button" class="ghost" :disabled="deleting" @click="deleteTarget = null">取消</button>
            <button type="button" class="danger-solid" :disabled="deleting" @click="confirmDeleteArticle">
              {{ deleting ? "删除中..." : "确认删除" }}
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </div>
</template>
