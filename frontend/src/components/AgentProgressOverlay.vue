<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import type { JobStatusResponse } from "@/types/workbench";

const props = defineProps<{
  job: JobStatusResponse;
  progressPercent: number;
}>();

const emit = defineEmits<{
  leave: [];
  retry: [targetType?: "chunk" | "card", targetId?: string];
  dismiss: [];
}>();

const elapsedSec = ref(0);
let tickTimer: number | undefined;

onMounted(() => {
  tickTimer = window.setInterval(() => {
    if (props.job.status === "queued" || props.job.status === "running") {
      elapsedSec.value += 1;
    }
  }, 1000);
});

onBeforeUnmount(() => {
  window.clearInterval(tickTimer);
});

const elapsedLabel = computed(() => {
  const m = Math.floor(elapsedSec.value / 60);
  const s = elapsedSec.value % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
});

const isFailed = computed(() => props.job.status === "partial_failed");

const translateState = computed<"active" | "done" | "failed">(() => {
  if (props.job.chunks.some((c) => c.status === "failed")) return "failed";
  if (props.job.stage === "translate") return "active";
  return "done";
});

const planState = computed<"pending" | "active" | "done" | "failed">(() => {
  if (props.job.stage === "plan") {
    return isFailed.value ? "failed" : "active";
  }
  if (props.job.stage === "cards" || props.job.stage === "done" || props.job.promptsTotal > 0) {
    return "done";
  }
  return "pending";
});

const headingTitle = computed(() => {
  if (isFailed.value) return "自动排版在部分步骤暂停";
  if (props.job.stage === "plan") return "正在规划章节与配图";
  return "AI Agent 正在自动排版";
});

const subtitleText = computed(() => {
  if (props.job.errorMessage) return props.job.errorMessage;
  if (props.job.stage === "plan") {
    return "中英文已就绪，正在通读全文，安排双语标题、封面和正文配图，完成后即刻解锁编辑区。";
  }
  return "结构重组期间暂时锁定编辑区，右侧手机预览实时同步；进入提示词阶段后即刻解锁。";
});

function chunkStatusText(status: "pending" | "done" | "failed", index: number): string {
  if (status === "done") return "已完成";
  if (status === "failed") return "处理失败";
  // Stage 1 runs sections concurrently, so pending chunks are actively in-flight
  return props.job.stage === "translate" && !isFailed.value ? (index < 3 ? "整理补译中…" : "排队中") : "待处理";
}
</script>

<template>
  <div class="agent-overlay" role="status" aria-live="polite" aria-label="AI 正在自动排版">
    <div class="agent-panel" :class="{ 'is-warn': isFailed }">
      <div class="agent-head">
        <img class="agent-bot" src="/assets/robot-cameo.png" width="34" height="44" alt="" />
        <div class="agent-head-copy">
          <div class="agent-title-row">
            <h3>{{ headingTitle }}</h3>
            <span class="agent-timer">{{ elapsedLabel }}</span>
          </div>
          <p class="agent-subtitle">{{ subtitleText }}</p>
        </div>
      </div>

      <div class="ai-progress-track" style="margin-top: 14px">
        <div class="ai-progress-fill" :style="{ width: `${progressPercent}%` }" />
      </div>

      <ol class="agent-steps">
        <!-- Step 1 -->
        <li class="agent-step is-done">
          <span class="agent-step-dot" aria-hidden="true">✓</span>
          <div class="agent-step-body">
            <div class="agent-step-line">
              <strong>载入原稿并锁定受保护代码块</strong>
              <span class="agent-step-meta">已完成</span>
            </div>
            <p class="agent-step-desc">原稿已留存只读备份，代码块与表格不参与改写。</p>
          </div>
        </li>

        <!-- Step 2 -->
        <li
          class="agent-step"
          :class="{
            'is-active': translateState === 'active',
            'is-done': translateState === 'done',
            'is-failed': translateState === 'failed',
          }"
        >
          <span class="agent-step-dot" aria-hidden="true">
            <template v-if="translateState === 'done'">✓</template>
            <template v-else-if="translateState === 'failed'">!</template>
            <span v-else class="agent-dot-pulse" />
          </span>
          <div class="agent-step-body">
            <div class="agent-step-line">
              <strong>分段润色中文与补译英文对照</strong>
              <span class="agent-step-meta">{{ job.sectionsDone }}/{{ job.sectionsTotal }} 节</span>
            </div>
            <ul v-if="job.chunks.length" class="agent-chunk-list">
              <li
                v-for="(ch, idx) in job.chunks"
                :key="ch.chunkId"
                class="agent-chunk-item"
                :class="`is-${ch.status}`"
              >
                <span class="agent-chunk-mark" aria-hidden="true">
                  <template v-if="ch.status === 'done'">✓</template>
                  <template v-else-if="ch.status === 'failed'">!</template>
                  <span v-else class="agent-chunk-dot" />
                </span>
                <span class="agent-chunk-label">{{ ch.label }}</span>
                <span class="agent-chunk-state">{{ chunkStatusText(ch.status, idx) }}</span>
                <button
                  v-if="ch.status === 'failed'"
                  type="button"
                  class="agent-inline-retry"
                  @click="emit('retry', 'chunk', ch.chunkId)"
                >
                  重试
                </button>
              </li>
            </ul>
          </div>
        </li>

        <!-- Step 3 -->
        <li
          class="agent-step"
          :class="{
            'is-active': planState === 'active',
            'is-done': planState === 'done',
            'is-failed': planState === 'failed',
          }"
        >
          <span class="agent-step-dot" aria-hidden="true">
            <template v-if="planState === 'done'">✓</template>
            <template v-else-if="planState === 'failed'">!</template>
            <span v-else-if="planState === 'active'" class="agent-dot-pulse" />
          </span>
          <div class="agent-step-body">
            <div class="agent-step-line">
              <strong>规划双语章节、封面与配图</strong>
              <span class="agent-step-meta">
                {{
                  planState === "active"
                    ? "分析中…"
                    : planState === "done"
                      ? "已完成"
                      : planState === "failed"
                        ? "暂停"
                        : "等待中"
                }}
              </span>
            </div>
            <p class="agent-step-desc">
              {{
                planState === "active"
                  ? "正在定位核心转折段落，生成独立 2.35:1 封面与正文插图槽位…"
                  : "规划完成后将自动收起遮罩并解锁编辑区。"
              }}
            </p>
          </div>
        </li>

        <!-- Step 4 -->
        <li class="agent-step is-pending">
          <span class="agent-step-dot" aria-hidden="true" />
          <div class="agent-step-body">
            <div class="agent-step-line">
              <strong>逐张撰写生图提示词</strong>
              <span class="agent-step-meta">解锁后后台继续</span>
            </div>
            <p class="agent-step-desc">每完成一张即刻点亮，可一边微调文字一边先去画图。</p>
          </div>
        </li>
      </ol>

      <div class="agent-footer">
        <template v-if="isFailed">
          <span class="agent-foot-hint">其余已完成章节已保存，可重试或直接进入编辑。</span>
          <div class="row" style="gap: 8px">
            <button type="button" class="ghost" @click="emit('dismiss')">先进入编辑</button>
            <button type="button" class="primary" @click="emit('retry')">仅重试失败单元</button>
          </div>
        </template>
        <template v-else>
          <span class="agent-foot-hint">右侧手机预览同步更新，切离页面不中断任务</span>
          <button type="button" class="link" @click="emit('leave')">返回稿件列表</button>
        </template>
      </div>
    </div>
  </div>
</template>
