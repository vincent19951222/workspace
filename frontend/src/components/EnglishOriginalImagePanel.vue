<script setup lang="ts">
import { computed, inject, onBeforeUnmount, ref, watch } from "vue";
import type { WorkbenchEditorBus } from "@/components/FigureGroupNodeView.vue";
import type { OriginalImageEnPolicy, OriginalImageSourceLanguage } from "@/types/workbench";

const props = defineProps<{
  articleId: string;
  nodeId: string;
  assetId: string | null;
  enAssetId: string | null;
  enPolicy: OriginalImageEnPolicy;
  enSteps: string;
  captionZh: string;
  captionEn: string;
  sourceLanguage: OriginalImageSourceLanguage;
  locked?: boolean;
  isFlashing?: boolean;
}>();

const bus = inject<WorkbenchEditorBus>("workbenchBus");
const rootEl = ref<HTMLElement | null>(null);
const enFileInput = ref<HTMLInputElement | null>(null);

const draftKey = computed(() => `${props.articleId}:orig:${props.nodeId}`);
const editingSteps = ref(false);
const stepsDraft = ref(props.enSteps || "");
const captionEnDraft = ref(props.captionEn || "");
const dirty = ref(false);
const saving = ref(false);

watch(
  [rootEl, () => props.articleId, () => props.nodeId],
  ([el], [prevEl, prevAid, prevId]) => {
    if (prevEl && prevAid && prevId) {
      bus?.registerJumpEl?.(prevAid, "en", "orig", prevId, null);
    }
    if (el && props.articleId && props.nodeId) {
      bus?.registerJumpEl?.(props.articleId, "en", "orig", props.nodeId, el);
    }
  },
  { immediate: true },
);

watch(
  [draftKey, () => props.enSteps, () => props.captionEn],
  ([, steps, capEn], [prevKey]) => {
    if (prevKey !== draftKey.value || !dirty.value) {
      stepsDraft.value = steps || "";
      captionEnDraft.value = capEn || "";
      dirty.value = false;
      bus?.onBlockDraftStateChange?.(draftKey.value, false);
    }
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  bus?.onBlockDraftStateChange?.(draftKey.value, false);
  if (props.articleId && props.nodeId) {
    bus?.registerJumpEl?.(props.articleId, "en", "orig", props.nodeId, null);
  }
});

const enResolved = computed(() => {
  if (!props.assetId) return false;
  if (props.captionZh.trim() && !props.captionEn.trim()) return false;
  if (props.enPolicy === "en_screenshot") return Boolean(props.enAssetId);
  if (props.enPolicy === "neutral_reuse") return true;
  if (props.enPolicy === "en_steps") return Boolean(props.enSteps.trim());
  return false;
});

const statusLabel = computed(() => {
  if (!props.assetId) return "请先在中文区补传原图";
  if (props.enPolicy === "en_screenshot" && props.enAssetId) {
    return props.captionZh.trim() && !props.captionEn.trim() ? "已配英文截图 · 缺英文图注" : "已配英文截图";
  }
  if (props.enPolicy === "neutral_reuse") {
    return props.captionZh.trim() && !props.captionEn.trim() ? "已确认中立复用 · 缺英文图注" : "已确认无字中立图复用";
  }
  if (props.enPolicy === "en_steps" && props.enSteps.trim()) {
    return props.captionZh.trim() && !props.captionEn.trim() ? "已配英文步骤 · 缺英文图注" : "已配英文文字步骤";
  }
  return "待处理（阻断送稿）";
});

function pickEnFile() {
  if (props.locked || !props.assetId) return;
  enFileInput.value?.click();
}

function onEnFileChange(e: Event) {
  const input = e.target as HTMLInputElement;
  const f = input.files?.[0];
  input.value = "";
  if (f && props.nodeId) {
    bus?.onUploadOriginalImage(props.nodeId, f, "en");
  }
}

async function markZhUi() {
  if (props.locked || saving.value || !props.assetId || !bus?.onUpdateOriginalImagePolicy) return;
  saving.value = true;
  try {
    const ok = await bus.onUpdateOriginalImagePolicy(props.nodeId, {
      enPolicy: props.enPolicy === "neutral_reuse" ? "pending" : props.enPolicy,
      sourceLanguage: "zh_ui",
      enSteps: props.enPolicy === "en_steps" ? props.enSteps : "",
      captionEn: captionEnDraft.value,
    });
    if (ok) {
      dirty.value = false;
      bus?.onBlockDraftStateChange?.(draftKey.value, false);
    }
  } finally {
    saving.value = false;
  }
}

async function markNeutralReuse() {
  if (props.locked || saving.value || !props.assetId || props.sourceLanguage === "zh_ui" || !bus?.onUpdateOriginalImagePolicy) {
    return;
  }
  saving.value = true;
  try {
    const ok = await bus.onUpdateOriginalImagePolicy(props.nodeId, {
      enPolicy: "neutral_reuse",
      sourceLanguage: "neutral",
      confirmNeutral: true,
      captionEn: captionEnDraft.value,
    });
    if (ok) {
      editingSteps.value = false;
      dirty.value = false;
      bus?.onBlockDraftStateChange?.(draftKey.value, false);
    }
  } finally {
    saving.value = false;
  }
}

async function saveCaptionEnOnly() {
  if (props.locked || saving.value || !props.assetId || props.enPolicy === "pending" || !bus?.onUpdateOriginalImagePolicy) {
    return;
  }
  saving.value = true;
  try {
    const ok = await bus.onUpdateOriginalImagePolicy(props.nodeId, {
      enPolicy: props.enPolicy,
      sourceLanguage: props.sourceLanguage,
      confirmNeutral: props.enPolicy === "neutral_reuse" ? true : undefined,
      enSteps: props.enPolicy === "en_steps" ? props.enSteps : undefined,
      captionEn: captionEnDraft.value.trim(),
    });
    if (ok) {
      dirty.value = false;
      bus?.onBlockDraftStateChange?.(draftKey.value, false);
    }
  } finally {
    saving.value = false;
  }
}

async function saveEnSteps() {
  if (props.locked || saving.value || !props.assetId || !stepsDraft.value.trim() || !bus?.onUpdateOriginalImagePolicy) {
    return;
  }
  saving.value = true;
  try {
    const ok = await bus.onUpdateOriginalImagePolicy(props.nodeId, {
      enPolicy: "en_steps",
      enSteps: stepsDraft.value.trim(),
      captionEn: captionEnDraft.value.trim(),
    });
    if (ok) {
      editingSteps.value = false;
      dirty.value = false;
      bus?.onBlockDraftStateChange?.(draftKey.value, false);
    }
  } finally {
    saving.value = false;
  }
}

async function resetEnPolicy() {
  if (props.locked || saving.value || !props.assetId || !bus?.onUpdateOriginalImagePolicy) return;
  saving.value = true;
  try {
    const ok = await bus.onUpdateOriginalImagePolicy(props.nodeId, {
      enPolicy: "pending",
      captionEn: captionEnDraft.value.trim(),
    });
    if (ok) {
      editingSteps.value = false;
      dirty.value = false;
      bus?.onBlockDraftStateChange?.(draftKey.value, false);
    }
  } finally {
    saving.value = false;
  }
}

function markDirty() {
  dirty.value = true;
  bus?.onBlockDraftStateChange?.(draftKey.value, true);
}

function jumpToZh() {
  bus?.onJumpToTarget?.("zh", "orig", props.nodeId);
}
</script>

<template>
  <div
    ref="rootEl"
    :id="`en-orig-${nodeId}`"
    class="split-en-card"
    :class="{ flash: isFlashing }"
  >
    <div class="row split-en-card-head">
      <strong>English Original Image</strong>
      <span class="orig-en-badge" :class="enResolved ? 'is-ok' : 'is-warn'">
        {{ statusLabel }}
      </span>
      <span v-if="sourceLanguage === 'zh_ui'" class="orig-en-badge is-warn">含中文界面</span>
      <i class="spacer" />
      <button
        type="button"
        class="ghost"
        style="height: 26px; font-size: 11.5px"
        aria-label="跳回上方中文原图"
        @click="jumpToZh"
      >
        中文↑
      </button>
    </div>

    <div style="padding: 10px 12px">
      <div v-if="!assetId" style="font-size: 12.5px; color: var(--warn)">
        请先在上方中文区补传原图，再配置英文区处理方式。
      </div>
      <template v-else>
        <div class="row" style="gap: 6px; flex-wrap: wrap; margin-bottom: 8px">
          <button
            v-if="sourceLanguage !== 'zh_ui'"
            type="button"
            class="ghost"
            style="height: 26px; font-size: 11.5px"
            :disabled="locked"
            @click="markZhUi"
          >
            标记含中文界面
          </button>
          <button
            type="button"
            class="outline"
            style="height: 26px; font-size: 11.5px"
            :disabled="locked"
            @click="pickEnFile"
          >
            {{ enAssetId ? "更换英文截图" : "上传英文截图" }}
          </button>
          <button
            type="button"
            class="outline"
            :class="{ active: enPolicy === 'neutral_reuse' }"
            :disabled="locked || sourceLanguage === 'zh_ui'"
            style="height: 26px; font-size: 11.5px"
            @click="markNeutralReuse"
          >
            确认无字中立图复用
          </button>
          <button
            type="button"
            class="outline"
            :class="{ active: enPolicy === 'en_steps' || editingSteps }"
            :disabled="locked"
            style="height: 26px; font-size: 11.5px"
            @click="editingSteps = !editingSteps"
          >
            {{ editingSteps ? "收起英文步骤" : "填写英文文字步骤" }}
          </button>
          <button
            v-if="enPolicy !== 'pending'"
            type="button"
            class="ghost"
            style="height: 26px; font-size: 11.5px"
            :disabled="locked"
            @click="resetEnPolicy"
          >
            撤销处置
          </button>
        </div>

        <div v-if="captionZh.trim() || enPolicy !== 'pending'" class="row" style="gap: 6px; margin-bottom: 8px">
          <input
            v-model="captionEnDraft"
            type="text"
            :disabled="locked"
            :placeholder="captionZh.trim() ? `英文图注（必填，对应中文：${captionZh}）` : '英文图注（选填）'"
            style="
              flex: 1;
              height: 30px;
              padding: 0 8px;
              border: 1px solid var(--line-strong);
              border-radius: 4px;
              background: var(--paper);
              font-size: 12px;
            "
            @input="markDirty"
          />
          <button
            v-if="enPolicy !== 'pending' && !editingSteps && captionEnDraft.trim() !== captionEn.trim()"
            type="button"
            class="outline"
            style="height: 30px; font-size: 11.5px"
            :disabled="locked"
            @click="saveCaptionEnOnly"
          >
            保存英文图注
          </button>
        </div>

        <div v-if="enPolicy === 'en_screenshot' && enAssetId" style="margin-top: 8px; text-align: center">
          <img
            :src="`/api/assets/${enAssetId}?variant=compressed`"
            :alt="captionEn || 'English UI Screenshot'"
            style="max-width: 100%; max-height: 180px; border-radius: 6px; border: 1px solid var(--line)"
          />
        </div>
        <div v-else-if="enPolicy === 'neutral_reuse'" style="margin-top: 8px; text-align: center">
          <img
            :src="`/api/assets/${assetId}?variant=compressed`"
            :alt="captionEn || 'Neutral Image'"
            style="max-width: 100%; max-height: 160px; border-radius: 6px; border: 1px solid var(--line); opacity: 0.92"
          />
        </div>

        <div v-if="editingSteps || enPolicy === 'en_steps'" style="margin-top: 8px">
          <template v-if="editingSteps">
            <textarea
              v-model="stepsDraft"
              class="pop-textarea"
              style="min-height: 76px; font-size: 12px; margin-bottom: 6px"
              :disabled="locked"
              placeholder="输入完整英文界面操作步骤（每行一步，替代含中文界面的截图）..."
              @input="markDirty"
            />
            <div class="row" style="justify-content: flex-end; gap: 6px">
              <button type="button" class="ghost" style="height: 26px; font-size: 11.5px" @click="editingSteps = false">
                取消
              </button>
              <button
                type="button"
                class="primary"
                style="height: 26px; font-size: 11.5px"
                :disabled="locked || !stepsDraft.trim()"
                @click="saveEnSteps"
              >
                保存英文步骤
              </button>
            </div>
          </template>
          <pre
            v-else
            style="
              margin: 0;
              padding: 8px 10px;
              border-radius: var(--r-sm);
              background: var(--subtle);
              border: 1px solid var(--line);
              font-size: 12px;
              white-space: pre-wrap;
              color: var(--ink-2);
            "
          >{{ enSteps }}</pre>
        </div>
      </template>

      <input ref="enFileInput" type="file" hidden accept="image/jpeg,image/png" @change="onEnFileChange" />
    </div>
  </div>
</template>
