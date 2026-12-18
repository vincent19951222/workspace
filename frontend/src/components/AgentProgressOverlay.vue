<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { JobStatusResponse, JobStepItem, JobStepState } from "@/types/workbench";

const props = defineProps<{
  job: JobStatusResponse;
  elapsedMs: number;
  stepElapsedMs: number;
  pollFailed?: boolean;
  refreshing?: boolean;
  articleRefreshFailed?: boolean;
  layoutSyncFailed?: boolean;
  syncingArticle?: boolean;
}>();

const emit = defineEmits<{
  leave: [];
  retry: [targetType?: "chunk" | "card", targetId?: string];
  refresh: [];
  resync: [];
  dismiss: [];
}>();

// 本地秒表以服务端最近一次响应校准，不依赖客户端/服务端时钟一致
const tickOffsetMs = ref(0);
let tickTimer: number | undefined;
let lastSyncAt = Date.now();

watch(
  () => [props.job.id, props.elapsedMs, props.stepElapsedMs, props.job.updatedAt],
  () => {
    lastSyncAt = Date.now();
    tickOffsetMs.value = 0;
  },
);

onMounted(() => {
  tickTimer = window.setInterval(() => {
    if (!props.pollFailed && (props.job.status === "queued" || props.job.status === "running")) {
      tickOffsetMs.value = Math.max(0, Date.now() - lastSyncAt);
    }
  }, 1000);
});

onBeforeUnmount(() => {
  window.clearInterval(tickTimer);
});

const liveElapsedMs = computed(() => Math.max(0, (props.elapsedMs || 0) + tickOffsetMs.value));
const liveStepElapsedMs = computed(() => Math.max(0, (props.stepElapsedMs || 0) + tickOffsetMs.value));

function formatMmSs(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatDurationSec(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "";
  if (ms < 1000) return "<1 秒";
  return `${Math.round(ms / 1000)} 秒`;
}

const elapsedLabel = computed(() => formatMmSs(liveElapsedMs.value));
const stepWaitSec = computed(() => Math.floor(liveStepElapsedMs.value / 1000));

const isFailed = computed(() => props.job.status === "partial_failed");
const isWaitingSync = computed(() => Boolean(props.job.planDone) && !isFailed.value);
const isWarn = computed(() => isFailed.value || Boolean(props.pollFailed) || Boolean(props.layoutSyncFailed));

const stepById = computed<Record<string, JobStepItem>>(() => {
  const map: Record<string, JobStepItem> = {};
  for (const s of props.job.steps || []) {
    map[s.id] = s;
  }
  return map;
});

function resolveStepState(id: string): JobStepState {
  const s = stepById.value[id];
  if (s) return s.state;
  // 兼容缺少 steps[] 的旧任务 JSON
  if (id === "import") return "done";
  if (id === "translate") {
    if (props.job.chunks.some((c) => c.status === "failed")) return "failed";
    return props.job.stage === "translate" ? "running" : "done";
  }
  if (id === "plan") {
    if (props.job.stage === "plan") return isFailed.value ? "failed" : "running";
    if (props.job.planDone || props.job.stage === "cards" || props.job.stage === "done") return "done";
    return "pending";
  }
  if (id === "check" || id === "layout") {
    return props.job.planDone || props.job.stage === "cards" || props.job.stage === "done" ? "done" : "pending";
  }
  if (id === "review") {
    return props.job.review?.attempted ? "done" : "skipped";
  }
  if (id === "cards") {
    return props.job.stage === "cards" ? "running" : props.job.stage === "done" ? "done" : "pending";
  }
  return "pending";
}

const translateState = computed(() => resolveStepState("translate"));
const planState = computed(() => resolveStepState("plan"));
const checkState = computed(() => resolveStepState("check"));
const reviewState = computed(() => resolveStepState("review"));
const layoutState = computed(() => {
  if (props.layoutSyncFailed) return "failed";
  if (isWaitingSync.value) return "running";
  return resolveStepState("layout");
});

const reviewTriggered = computed(() => {
  const res = props.job.review?.result;
  return Boolean(props.job.review?.attempted) || (Boolean(res) && res !== "not_needed");
});

const checkAndReviewState = computed<JobStepState>(() => {
  if (reviewState.value === "running") return "running";
  if (reviewState.value === "failed" || checkState.value === "failed") return "failed";
  if (checkState.value === "done") return "done";
  if (checkState.value === "running") return "running";
  return "pending";
});

const checkAndReviewSummary = computed(() => {
  const rev = props.job.review;
  const revStep = stepById.value["review"];
  if (rev?.result === "running" || reviewState.value === "running") {
    return `正在执行配图节奏复审 · 已等待 ${stepWaitSec.value} 秒`;
  }
  if (rev?.result === "applied") {
    return revStep?.resultText || "已采纳复审调整";
  }
  if (rev?.result === "kept") {
    return rev.reason ? `复审保留原方案：${rev.reason}` : "复审保留原方案";
  }
  if (rev?.result === "skipped_budget") {
    return "已接近解锁时限，保留原合法方案";
  }
  if (rev?.result === "failed_fallback") {
    return "复审未采纳，已保留原方案，建议查看节奏提醒";
  }
  if (checkState.value === "done") {
    return "检查完成，无需复审";
  }
  return "";
});

const translateRatioPercent = computed(() => {
  if (!props.job.sectionsTotal) return null;
  return Math.min(100, Math.round((props.job.sectionsDone / props.job.sectionsTotal) * 100));
});

const headingTitle = computed(() => {
  if (props.pollFailed) return "暂时取不到进度";
  if (props.layoutSyncFailed) return "正文与图位同步失败";
  if (isFailed.value) return "自动排版在部分步骤暂停";
  if (isWaitingSync.value) return "正在同步正文和配图位置";
  if (reviewState.value === "running") return "正在复审配图节奏";
  if (props.job.stage === "plan") return "正在安排章节和配图";
  if (props.job.status === "queued") return "任务已排队，即将开始整理";
  return "正在整理正文与翻译";
});

const subtitleText = computed(() => {
  if (props.pollFailed) {
    return "网络异常或服务暂不可达，刷新仅重新查询当前原任务，不会重复发起排版。";
  }
  if (props.layoutSyncFailed) {
    return "后台已完成规划并提交布局，当前页面同步正文失败，请点击「重新同步正文」拉取最新内容。";
  }
  if (props.job.errorMessage) return props.job.errorMessage;
  if (props.job.stageNotice) return props.job.stageNotice;
  if (props.job.stage === "plan" && stepWaitSec.value >= 15) {
    return "正在等待全文规划结果，可返回稿件列表，后台会继续处理。";
  }
  if (props.job.stage === "plan") {
    return "全篇正在一次请求内完成内容分析与图文规划，提交后即刻解锁编辑区。";
  }
  return "正文与图位就绪后即刻解锁编辑，逐卡提示词将在后台继续生成。";
});

// 仅播报阶段切换、失败与完成，不包含每秒计时器
const liveAnnouncement = computed(() => {
  if (props.pollFailed) return "暂时取不到进度，请刷新状态";
  if (props.layoutSyncFailed) return "正文同步失败，请重新同步正文";
  if (isFailed.value) return `自动排版暂停：${props.job.errorMessage || "存在失败步骤"}`;
  return headingTitle.value;
});

function chunkStatusText(status: "pending" | "done" | "failed"): string {
  if (status === "done") return "已完成";
  if (status === "failed") return "失败";
  return props.job.stage === "translate" && !isFailed.value && !props.pollFailed ? "处理中" : "等待中";
}
</script>

<template>
  <div class="agent-overlay" role="dialog" aria-modal="false" aria-label="AI 自动排版进度">
    <!-- 仅阶段变化与异常播报，排除秒表 -->
    <span class="sr-only" aria-live="polite">{{ liveAnnouncement }}</span>

    <div class="agent-panel" :class="{ 'is-warn': isWarn }">
      <div class="agent-head">
        <img class="agent-bot" src="/assets/robot-cameo.png" width="34" height="44" alt="" />
        <div class="agent-head-copy">
          <div class="agent-title-row">
            <h3>{{ headingTitle }}</h3>
            <span class="agent-timer" aria-hidden="true">已用 {{ elapsedLabel }}</span>
          </div>
          <p class="agent-subtitle">{{ subtitleText }}</p>
        </div>
      </div>

      <!-- 仅在有真实分子分母的步骤（整理翻译批次）显示确定进度条；单次模型调用使用不定态活动指示 -->
      <div
        v-if="translateState === 'running' && translateRatioPercent !== null"
        class="ai-progress-track"
        role="progressbar"
        :aria-valuenow="translateRatioPercent"
        aria-valuemin="0"
        aria-valuemax="100"
        aria-label="整理与翻译批次进度"
        style="margin-top: 14px"
      >
        <div class="ai-progress-fill" :style="{ width: `${translateRatioPercent}%` }" />
      </div>
      <div
        v-else-if="!isFailed && !pollFailed && !layoutSyncFailed"
        class="ai-progress-track is-indeterminate"
        role="progressbar"
        aria-label="后台处理中"
        style="margin-top: 14px"
      >
        <div class="ai-progress-indeterminate-bar" />
      </div>

      <ol class="agent-steps">
        <!-- 1. 稿件已载入 -->
        <li class="agent-step is-done">
          <span class="agent-step-dot" aria-hidden="true">✓</span>
          <div class="agent-step-body">
            <div class="agent-step-line">
              <strong>稿件已载入</strong>
              <span class="agent-step-meta">
                {{ stepById.import?.resultText || "原稿已备份" }}
              </span>
            </div>
          </div>
        </li>

        <!-- 2. 整理正文与翻译 -->
        <li
          class="agent-step"
          :class="{
            'is-active': translateState === 'running',
            'is-done': translateState === 'done',
            'is-failed': translateState === 'failed',
          }"
        >
          <span class="agent-step-dot" aria-hidden="true">
            <template v-if="translateState === 'done'">✓</template>
            <template v-else-if="translateState === 'failed'">!</template>
            <span v-else-if="translateState === 'running'" class="agent-dot-pulse" />
          </span>
          <div class="agent-step-body">
            <div class="agent-step-line">
              <strong>整理正文与翻译</strong>
              <span class="agent-step-meta">
                {{ job.sectionsDone }}/{{ job.sectionsTotal }} 批
                <template v-if="stepById.translate?.durationMs != null">
                  · {{ formatDurationSec(stepById.translate.durationMs) }}
                </template>
                <template v-else-if="translateState === 'running' && stepWaitSec > 0">
                  · 已等待 {{ stepWaitSec }} 秒
                </template>
              </span>
            </div>
            <p v-if="translateState === 'done' && stepById.translate?.resultText" class="agent-step-desc">
              {{ stepById.translate.resultText }}
            </p>
            <ul v-if="(translateState === 'running' || translateState === 'failed') && job.chunks.length" class="agent-chunk-list">
              <li
                v-for="ch in job.chunks"
                :key="ch.chunkId"
                class="agent-chunk-item"
                :class="`is-${ch.status}`"
              >
                <div class="agent-chunk-row">
                  <span class="agent-chunk-mark" aria-hidden="true">
                    <template v-if="ch.status === 'done'">✓</template>
                    <template v-else-if="ch.status === 'failed'">!</template>
                    <span v-else class="agent-chunk-dot" />
                  </span>
                  <span class="agent-chunk-label">{{ ch.label }}</span>
                  <span class="agent-chunk-state">{{ chunkStatusText(ch.status) }}</span>
                  <button
                    v-if="ch.status === 'failed'"
                    type="button"
                    class="agent-inline-retry"
                    @click="emit('retry', 'chunk', ch.chunkId)"
                  >
                    重试
                  </button>
                </div>
                <p v-if="ch.status === 'failed' && ch.error" class="agent-chunk-error">
                  {{ ch.error }}
                </p>
              </li>
            </ul>
          </div>
        </li>

        <!-- 3. 分析内容并规划图文 -->
        <li
          class="agent-step"
          :class="{
            'is-active': planState === 'running',
            'is-done': planState === 'done',
            'is-failed': planState === 'failed',
            'is-pending': planState === 'pending',
          }"
        >
          <span class="agent-step-dot" aria-hidden="true">
            <template v-if="planState === 'done'">✓</template>
            <template v-else-if="planState === 'failed'">!</template>
            <span v-else-if="planState === 'running'" class="agent-dot-pulse" />
          </span>
          <div class="agent-step-body">
            <div class="agent-step-line">
              <strong>分析内容并规划图文</strong>
              <span class="agent-step-meta">
                <template v-if="planState === 'running'">
                  已等待 {{ stepWaitSec }} 秒
                </template>
                <template v-else-if="planState === 'done'">
                  {{ formatDurationSec(stepById.plan?.durationMs) || "已完成" }}
                </template>
                <template v-else-if="planState === 'failed'">暂停</template>
                <template v-else>等待中</template>
              </span>
            </div>
            <p v-if="planState === 'running' && job.stageNotice" class="agent-stage-notice">
              {{ job.stageNotice }}
            </p>
            <p v-else-if="planState === 'done' && stepById.plan?.resultText" class="agent-step-desc">
              {{ stepById.plan.resultText }}
            </p>
          </div>
        </li>

        <!-- 4. 检查配图节奏（触发复审时自动展开复审状态） -->
        <li
          class="agent-step"
          :class="{
            'is-active': checkAndReviewState === 'running',
            'is-done': checkAndReviewState === 'done',
            'is-failed': checkAndReviewState === 'failed',
            'is-pending': checkAndReviewState === 'pending',
          }"
        >
          <span class="agent-step-dot" aria-hidden="true">
            <template v-if="checkAndReviewState === 'done'">✓</template>
            <template v-else-if="checkAndReviewState === 'failed'">!</template>
            <span v-else-if="checkAndReviewState === 'running'" class="agent-dot-pulse" />
          </span>
          <div class="agent-step-body">
            <div class="agent-step-line">
              <strong>{{ reviewTriggered ? "检查与按需复审" : "检查配图节奏" }}</strong>
              <span class="agent-step-meta">
                <template v-if="reviewState === 'running'">复审中 · {{ stepWaitSec }} 秒</template>
                <template v-else-if="checkAndReviewState === 'done'">
                  {{
                    reviewTriggered && stepById.review?.durationMs != null
                      ? formatDurationSec(stepById.review.durationMs)
                      : formatDurationSec(stepById.check?.durationMs) || "已完成"
                  }}
                </template>
                <template v-else>等待中</template>
              </span>
            </div>
            <p v-if="checkAndReviewSummary" class="agent-step-desc">
              {{ checkAndReviewSummary }}
            </p>
          </div>
        </li>

        <!-- 5. 同步正文和配图位置 -->
        <li
          class="agent-step"
          :class="{
            'is-active': layoutState === 'running',
            'is-done': layoutState === 'done',
            'is-failed': layoutState === 'failed',
            'is-pending': layoutState === 'pending',
          }"
        >
          <span class="agent-step-dot" aria-hidden="true">
            <template v-if="layoutState === 'done'">✓</template>
            <template v-else-if="layoutState === 'failed'">!</template>
            <span v-else-if="layoutState === 'running'" class="agent-dot-pulse" />
          </span>
          <div class="agent-step-body">
            <div class="agent-step-line">
              <strong>同步正文和配图位置</strong>
              <span class="agent-step-meta">
                <template v-if="layoutState === 'failed'">同步失败</template>
                <template v-else-if="layoutState === 'running'">同步中…</template>
                <template v-else-if="layoutState === 'done'">已完成</template>
                <template v-else>等待中</template>
              </span>
            </div>
            <p v-if="layoutState === 'done' && stepById.layout?.resultText" class="agent-step-desc">
              {{ stepById.layout.resultText }}
            </p>
          </div>
        </li>

        <!-- 6. 设计配图并生成提示词（解锁后后台继续） -->
        <li class="agent-step is-pending">
          <span class="agent-step-dot" aria-hidden="true" />
          <div class="agent-step-body">
            <div class="agent-step-line">
              <strong>设计配图并生成提示词</strong>
              <span class="agent-step-meta">正文解锁后后台逐张完成</span>
            </div>
          </div>
        </li>
      </ol>

      <div class="agent-footer">
        <template v-if="layoutSyncFailed">
          <span class="agent-foot-hint">后台规划已提交，重新同步仅拉取最新正文，不重跑模型。</span>
          <div class="row" style="gap: 8px">
            <button type="button" class="ghost" @click="emit('dismiss')">先进入编辑</button>
            <button type="button" class="primary" :disabled="syncingArticle" @click="emit('resync')">
              {{ syncingArticle ? "同步中…" : "重新同步正文" }}
            </button>
          </div>
        </template>
        <template v-else-if="pollFailed">
          <span class="agent-foot-hint">刷新仅查询原任务，不会重复发起排版。</span>
          <div class="row" style="gap: 8px">
            <button type="button" class="ghost" @click="emit('dismiss')">先进入编辑</button>
            <button type="button" class="primary" :disabled="refreshing" @click="emit('refresh')">
              {{ refreshing ? "查询中…" : "刷新状态" }}
            </button>
          </div>
        </template>
        <template v-else-if="isFailed">
          <span class="agent-foot-hint">已完成批次已保存；可刷新状态或仅重试失败单元。</span>
          <div class="row" style="gap: 8px">
            <button type="button" class="ghost" :disabled="refreshing" @click="emit('refresh')">
              {{ refreshing ? "查询中…" : "刷新状态" }}
            </button>
            <button type="button" class="ghost" @click="emit('dismiss')">先进入编辑</button>
            <button type="button" class="primary" @click="emit('retry')">仅重试失败单元</button>
          </div>
        </template>
        <template v-else>
          <span class="agent-foot-hint">
            {{
              articleRefreshFailed
                ? "正文预览同步暂有延迟，仍在持续查询任务进度"
                : "可以返回稿件列表，后台继续处理"
            }}
          </span>
          <button type="button" class="link" @click="emit('leave')">返回稿件列表</button>
        </template>
      </div>
    </div>
  </div>
</template>
