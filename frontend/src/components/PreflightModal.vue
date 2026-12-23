<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { api, ApiError } from "@/api/client";
import { useUiStore } from "@/stores/ui";
import type {
  ArticleDetail,
  CardItem,
  ImageLanguage,
  PreflightIssue,
  PreflightResponse,
  PushRecord,
} from "@/types/workbench";

const props = defineProps<{
  article: ArticleDetail;
}>();

const emit = defineEmits<{
  close: [];
  updated: [article: ArticleDetail];
  openDraw: [card: CardItem, imageLanguage?: ImageLanguage];
  locateCard: [cardId: string, imageLanguage?: ImageLanguage];
  locateNode: [nodeId: string, issueKind?: string];
  focusEditor: [target: "title" | "titleEn" | "body", nodeId?: string];
}>();

const ui = useUiStore();
const author = ref(props.article.author);
const digest = ref(props.article.digest);
const authorDirty = ref(false);
const digestDirty = ref(false);

watch(
  () => props.article.author,
  (val) => {
    if (!authorDirty.value) {
      author.value = val;
    }
  },
);
watch(
  () => props.article.digest,
  (val) => {
    if (!digestDirty.value) {
      digest.value = val;
    }
  },
);
const preflight = ref<PreflightResponse | null>(null);
const pushes = ref<PushRecord[]>([]);
const loading = ref(true);
const savingMeta = ref(false);
const pushing = ref(false);
const rechecking = ref(false);
const activeOpId = ref<string | null>(null);

const coverCard = computed(() => props.article.cards.find((c) => c.isCover) || null);
const latestPush = computed<PushRecord | null>(() => pushes.value[0] || props.article.latestPush || null);
const hasPendingUnknown = computed(() => latestPush.value?.status === "unknown");
const hasPendingReadback = computed(
  () =>
    latestPush.value?.status === "created_readback_failed" ||
    latestPush.value?.status === "created_pending_readback",
);
const hasWechatBlock = computed(() => hasPendingUnknown.value || hasPendingReadback.value);
const hasVerifiedBefore = computed(() => pushes.value.some((p) => p.status === "verified"));

const primaryDisabledReason = computed(() => {
  if (hasPendingUnknown.value) return "请先核对微信草稿箱并点击上方确认按钮，防止重复创建草稿。";
  if (hasPendingReadback.value) return "草稿已创建，请先点击上方「仅重查回读」核对已有草稿。";
  if (preflight.value && !preflight.value.ready) return `请先处理上方 ${preflight.value.issues.length} 项问题后再送稿。`;
  return "";
});

function genOperationId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `op_${crypto.randomUUID().replaceAll("-", "")}`;
  }
  return `op_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
}

function fmtDateTime(iso: string): string {
  return new Date(iso).toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

async function runCheck() {
  loading.value = true;
  try {
    const [pf, ps] = await Promise.all([
      api.runPreflight(props.article.id),
      api.listArticlePushes(props.article.id),
    ]);
    preflight.value = pf;
    pushes.value = ps.items;
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "预检失败");
  } finally {
    loading.value = false;
  }
}

async function saveMeta() {
  if (author.value === props.article.author && digest.value === props.article.digest) {
    authorDirty.value = false;
    digestDirty.value = false;
    return;
  }
  savingMeta.value = true;
  try {
    const updated = await api.updateArticle(props.article.id, {
      revision: props.article.revision,
      author: author.value,
      digest: digest.value,
    });
    authorDirty.value = false;
    digestDirty.value = false;
    emit("updated", updated);
    await runCheck();
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "保存署名或摘要失败");
  } finally {
    savingMeta.value = false;
  }
}

function issueCardCode(issue: PreflightIssue): string {
  if (issue.kind === "cover") return "封面";
  if (issue.kind === "card") {
    const num = Number(issue.cardNumber || 0);
    const base = num > 0 ? `图 ${String(num).padStart(2, "0")}` : "配图";
    if (issue.imageLanguage === "zh") return `${base} · 中文`;
    if (issue.imageLanguage === "en") return `${base} · 英文`;
    return base;
  }
  if (issue.kind === "original_image_en") return "原图 · 英文";
  if (issue.kind === "original_image_caption_en") return "原图 · 英文图注";
  if (issue.kind === "original_image") return "原图";
  if (issue.kind === "english_translation_missing") return "英文缺译";
  if (issue.kind === "table_en") return "表格 · 英文";
  if (issue.kind === "list_en") return "列表 · 英文";
  return "";
}

function issueCardName(issue: PreflightIssue): string {
  if (issue.cardName) return String(issue.cardName);
  if (issue.cardId) {
    const card = props.article.cards.find((c) => c.id === issue.cardId);
    if (card) return card.isCover ? "公众号封面" : card.name || "正文配图";
  }
  return "";
}

function issueActionLabel(issue: PreflightIssue): string {
  const card = issue.cardId ? props.article.cards.find((c) => c.id === issue.cardId) : null;
  const hasPending = Boolean(
    issue.hasPendingCandidate || (card?.latestGeneration?.isPendingAdopt && card?.latestGeneration?.asset),
  );
  const isGen = Boolean(
    issue.isGenerating ||
      card?.latestGeneration?.status === "queued" ||
      card?.latestGeneration?.status === "running",
  );
  if (hasPending) return "核对并采用";
  if (isGen) return "查看进度";
  if (issue.state === "stale" || card?.state === "stale") return "核对变更";
  return "生成或上传";
}

async function fixCard(cardId: unknown, imageLanguage?: ImageLanguage) {
  if (author.value !== props.article.author || digest.value !== props.article.digest) {
    await saveMeta();
  }
  const card = props.article.cards.find((c) => c.id === cardId);
  if (card) emit("openDraw", card, imageLanguage);
}

async function restoreGroupIssue(groupId: unknown) {
  if (!groupId || typeof groupId !== "string") return;
  if (author.value !== props.article.author || digest.value !== props.article.digest) {
    await saveMeta();
  }
  try {
    const updated = await api.restoreGroup(groupId, props.article.revision);
    emit("updated", updated);
    ui.showToast("已恢复该配图组原文");
    await runCheck();
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "恢复原文失败");
  }
}

async function pushToWechat() {
  if (pushing.value || !preflight.value?.ready || hasWechatBlock.value) return;
  if (author.value !== props.article.author || digest.value !== props.article.digest) {
    await saveMeta();
  }
  pushing.value = true;
  // 同次点击锁住同一个 operationId；主动再次新建时生成新的 operationId
  const opId = activeOpId.value || genOperationId();
  activeOpId.value = opId;
  try {
    const rec = await api.createWechatDraft(props.article.id, props.article.revision, opId);
    pushes.value = [rec, ...pushes.value.filter((p) => p.id !== rec.id)];
    activeOpId.value = null;
    if (rec.status === "verified") {
      ui.showToast(`已送入微信草稿箱并回读通过（ID: ${rec.wechatMediaId}）`);
    } else if (rec.status === "unknown") {
      ui.showToast("创建结果未知，请先人工核对微信草稿箱，切勿重复提交");
    } else if (rec.status === "created_readback_failed") {
      ui.showToast("草稿已创建，回读失败，请点击「仅重查回读」");
    } else {
      ui.showToast(rec.errorMessage || "推送失败，请查看详情");
    }
    // 刷新稿件元数据（含最新推送记录与留点计数）
    const refreshed = await api.getArticle(props.article.id);
    emit("updated", refreshed);
  } catch (e) {
    activeOpId.value = null;
    ui.showToast(e instanceof ApiError ? e.message : "送入微信草稿箱失败");
    await runCheck();
  } finally {
    pushing.value = false;
  }
}

async function recheckReadback(pushId: string) {
  rechecking.value = true;
  try {
    const rec = await api.recheckPushReadback(pushId);
    pushes.value = [rec, ...pushes.value.filter((p) => p.id !== rec.id)];
    ui.showToast(rec.status === "verified" ? "回读核对通过！" : rec.errorMessage || "回读仍未通过");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "重查回读失败");
  } finally {
    rechecking.value = false;
  }
}

async function resolveUnknown(pushId: string) {
  try {
    const rec = await api.resolveUnknownPush(pushId);
    pushes.value = [rec, ...pushes.value.filter((p) => p.id !== rec.id)];
    ui.showToast("已确认人工核对完成，现在可安全发起新的推送");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "确认失败");
  }
}

onMounted(runCheck);
</script>

<template>
  <div class="modal-backdrop" @click.self="!pushing && emit('close')">
    <div class="modal-panel" role="dialog" aria-label="送入微信草稿箱">
      <div class="row modal-title-row">
        <h2>送稿检查与微信草稿箱</h2>
        <span class="layout-mode-badge">
          {{ article.readingLayout === "zh_then_en" ? "先中后英（单语分图）" : "逐段对照（双语图）" }}
        </span>
        <i class="spacer" />
        <button type="button" class="close" :disabled="pushing" aria-label="关闭" @click="emit('close')">×</button>
      </div>

      <!-- Latest Push Status Banner -->
      <div
        v-if="latestPush && latestPush.status === 'verified'"
        style="
          padding: 10px 12px;
          border-radius: var(--r-sm);
          background: var(--soft);
          border: 1px solid var(--soft-border);
          color: var(--green);
          font-size: 13px;
          margin-bottom: 12px;
        "
      >
        <strong>✓ 已写入微信草稿箱并回读通过</strong>
        <div style="margin-top: 4px; font-size: 12.5px">
          草稿 ID：<code>{{ latestPush.wechatMediaId }}</code> · {{ fmtDateTime(latestPush.updatedAt) }}
        </div>
        <small style="display: block; margin-top: 4px; color: var(--ink-2)">
          再次点击下方按钮将新建一条微信草稿，不会覆盖已有草稿，也不会群发。
        </small>
      </div>

      <div
        v-else-if="
          latestPush &&
          (latestPush.status === 'created_readback_failed' || latestPush.status === 'created_pending_readback')
        "
        style="
          padding: 10px 12px;
          border-radius: var(--r-sm);
          background: var(--warn-bg);
          border: 1px solid var(--warn-border);
          color: var(--warn);
          font-size: 13px;
          margin-bottom: 12px;
        "
      >
        <strong>草稿已创建，待回读核对</strong>
        <div style="margin: 4px 0 8px; font-size: 12.5px">
          草稿 ID：<code>{{ latestPush.wechatMediaId }}</code>
          <template v-if="latestPush.errorMessage"> · {{ latestPush.errorMessage }}</template>
        </div>
        <button type="button" class="outline" :disabled="rechecking" @click="recheckReadback(latestPush.id)">
          {{ rechecking ? "重查中..." : "仅重查回读（不新建草稿）" }}
        </button>
      </div>

      <div
        v-else-if="latestPush && latestPush.status === 'unknown'"
        style="
          padding: 10px 12px;
          border-radius: var(--r-sm);
          background: var(--err-bg);
          border: 1px solid var(--err-border);
          color: var(--err);
          font-size: 13px;
          margin-bottom: 12px;
        "
      >
        <strong>⚠ 创建结果未知 · 已禁止自动重试</strong>
        <p style="margin: 4px 0 8px; font-size: 12.5px">
          {{ latestPush.errorMessage }}
        </p>
        <button type="button" class="outline" @click="resolveUnknown(latestPush.id)">
          我已打开微信草稿箱核对，确认未创建
        </button>
      </div>

      <div
        v-else-if="latestPush && (latestPush.status === 'failed' || latestPush.status === 'rejected')"
        style="
          padding: 10px 12px;
          border-radius: var(--r-sm);
          background: var(--err-bg);
          border: 1px solid var(--err-border);
          color: var(--err);
          font-size: 13px;
          margin-bottom: 12px;
        "
      >
        <strong>上次推送未成功（阶段：{{ latestPush.stage }}）</strong>
        <p style="margin: 4px 0 0; font-size: 12.5px">{{ latestPush.errorMessage }}</p>
      </div>

      <img
        v-if="coverCard?.imageUrl"
        :src="coverCard.imageUrl"
        alt="公众号封面"
        style="width: 100%; max-height: 160px; object-fit: cover; border-radius: 8px; margin-bottom: 12px"
      />

      <h3 style="margin: 0 0 10px; font-size: 16px">{{ article.title || "请填写标题" }}</h3>

      <label style="display: block; font-size: 13px; margin-bottom: 8px">
        <span style="display: block; margin-bottom: 4px; color: var(--ink-2)">作者（对应公众号后台作者）</span>
        <input
          v-model="author"
          type="text"
          placeholder="填写作者（对应公众号后台作者）"
          :disabled="pushing"
          style="
            width: 100%;
            height: 36px;
            padding: 0 10px;
            border-radius: var(--r-sm);
            border: 1px solid var(--line-strong);
            background: var(--paper);
          "
          @input="authorDirty = true"
          @blur="saveMeta"
        />
      </label>

      <label style="display: block; font-size: 13px; margin-bottom: 14px">
        <span style="display: block; margin-bottom: 4px; color: var(--ink-2)">摘要</span>
        <textarea
          v-model="digest"
          :disabled="pushing"
          class="pop-textarea"
          style="min-height: 64px"
          @input="digestDirty = true"
          @blur="saveMeta"
        />
      </label>

      <div v-if="loading" style="color: var(--muted); font-size: 13px">正在执行送稿预检...</div>
      <div v-else-if="preflight">
        <div
          v-if="preflight.ready"
          style="
            padding: 10px 12px;
            border-radius: var(--r-sm);
            background: var(--subtle);
            border: 1px solid var(--line-strong);
            color: var(--ink-2);
            font-size: 13px;
            margin-bottom: 12px;
          "
        >
          ✓ 预检通过：标题、署名、摘要、独立封面、全部正文图与 HTML 体积（{{ (preflight.htmlBytes / 1024).toFixed(1) }} KB）均满足微信草稿要求。
        </div>
        <div v-else style="margin-bottom: 12px">
          <div style="font-size: 13px; font-weight: 700; color: var(--warn); margin-bottom: 8px">
            处理以下问题后即可送稿（共 {{ preflight.issues.length }} 项）：
          </div>
          <div
            v-for="(issue, idx) in preflight.issues"
            :key="`${issue.kind || 'i'}-${issue.cardId || issue.nodeId || issue.field || ''}-${issue.imageLanguage || ''}-${issue.nodeType || ''}-${idx}`"
            class="preflight-issue-row"
          >
            <div class="preflight-issue-main">
              <div v-if="issueCardCode(issue)" class="preflight-issue-title">
                <span class="preflight-issue-code" :class="{ 'is-cover': issue.kind === 'cover' }">
                  {{ issueCardCode(issue) }}
                </span>
                <strong class="preflight-issue-name">{{ issueCardName(issue) }}</strong>
              </div>
              <span class="preflight-issue-reason">{{ issue.reason || issue.message }}</span>
            </div>
            <div class="preflight-issue-actions">
              <button
                v-if="issue.cardId"
                type="button"
                class="outline"
                :disabled="savingMeta || pushing"
                @click="fixCard(issue.cardId, issue.imageLanguage)"
              >
                {{ issueActionLabel(issue) }}
              </button>
              <button
                v-if="
                  issue.nodeId &&
                  (issue.kind === 'original_image' ||
                    issue.kind === 'original_image_en' ||
                    issue.kind === 'original_image_caption_en')
                "
                type="button"
                class="outline"
                :disabled="savingMeta || pushing"
                @click="emit('locateNode', String(issue.nodeId), String(issue.kind || ''))"
              >
                去处理原图
              </button>
              <button
                v-if="issue.nodeId && (issue.kind === 'table_en' || issue.kind === 'list_en')"
                type="button"
                class="outline"
                :disabled="savingMeta || pushing"
                @click="emit('locateNode', String(issue.nodeId), String(issue.kind || ''))"
              >
                去补译
              </button>
              <button
                v-if="issue.kind === 'english_translation_missing'"
                type="button"
                class="outline"
                @click="
                  emit(
                    'focusEditor',
                    issue.nodeType === 'title' ? 'titleEn' : 'body',
                    issue.nodeId ? String(issue.nodeId) : undefined,
                  )
                "
              >
                {{ issue.nodeType === "title" ? "去填英文标题" : "去补英文译文" }}
              </button>
              <button
                v-if="issue.kind === 'card' && issue.groupId"
                type="button"
                class="ghost"
                :disabled="savingMeta || pushing"
                @click="restoreGroupIssue(issue.groupId)"
              >
                保留文字
              </button>
              <button
                v-if="issue.kind === 'meta' && (issue.field === 'body' || issue.field === 'title')"
                type="button"
                class="outline"
                @click="emit('focusEditor', issue.field === 'title' ? 'title' : 'body')"
              >
                {{ issue.field === "title" ? "去填标题" : "编辑正文" }}
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- Primary WeChat Draft Push Action -->
      <div style="margin: 14px 0">
        <button
          type="button"
          class="primary big"
          style="width: 100%"
          :disabled="pushing || savingMeta || !preflight?.ready || hasWechatBlock"
          @click="pushToWechat"
        >
          {{
            pushing
              ? "正在上传图片、创建微信草稿并回读核对..."
              : hasVerifiedBefore
                ? "再次新建微信草稿"
                : "送入微信草稿箱"
          }}
        </button>
        <small
          v-if="primaryDisabledReason"
          style="display: block; margin-top: 6px; color: var(--muted); font-size: 12px; text-align: center"
        >
          {{ primaryDisabledReason }}
        </small>
      </div>

      <!-- Secondary Local Export Options -->
      <div
        class="row"
        style="flex-wrap: wrap; padding-top: 12px; border-top: 1px solid var(--line); font-size: 12.5px"
      >
        <small style="color: var(--muted)">离线导出：</small>
        <a class="ref-chip" :href="`/api/articles/${article.id}/export?format=clean_md`" download>
          正文 Markdown
        </a>
        <a class="ref-chip" :href="`/api/articles/${article.id}/export?format=work_md`" download>
          工作稿 Markdown
        </a>
        <a class="ref-chip" :href="`/api/articles/${article.id}/export?format=zip`" download>
          完整稿件包
        </a>
      </div>
    </div>
  </div>
</template>
