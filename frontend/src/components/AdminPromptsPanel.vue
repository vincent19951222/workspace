<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import AppIcon from "@/components/AppIcon.vue";
import { api, ApiError } from "@/api/client";
import { useUiStore } from "@/stores/ui";
import type {
  AdminPromptHistoryItem,
  AdminPromptItem,
  CardType,
} from "@/types/workbench";

const props = defineProps<{
  prompts: AdminPromptItem[];
}>();

const emit = defineEmits<{
  (e: "prompt-updated", item: AdminPromptItem): void;
}>();

const ui = useUiStore();

const selectedKey = ref<string>("section_refine");
const draftText = ref<string>("");
const draftNote = ref<string>("");
const showDefaultCompare = ref<boolean>(false);
const activeInspectorTab = ref<"preview" | "contract" | "history">("preview");

const saving = ref(false);
const resetting = ref(false);
const rollingBackId = ref<string | null>(null);
const loadingHistory = ref(false);
const historyItems = ref<AdminPromptHistoryItem[]>([]);
const expandedHistoryId = ref<string | null>(null);

const previewStageKey = ref<string>("section_refine");
const previewCardType = ref<CardType>("info");
const previewRuleHost = ref<"card_prompt" | "card_revise">("card_prompt");

const CARD_TYPE_OPTIONS: { value: CardType; label: string }[] = [
  { value: "cover", label: "cover 封面" },
  { value: "comic", label: "comic 四格漫画" },
  { value: "info", label: "info 知识卡" },
  { value: "compare", label: "compare 对比卡" },
  { value: "flow", label: "flow 流程图" },
  { value: "checklist", label: "checklist 速查卡" },
  { value: "scene", label: "scene 场景图" },
];

const STAGE_PREVIEW_OPTIONS: { value: string; label: string }[] = [
  { value: "section_refine", label: "步骤 1 · 章节整理" },
  { value: "prose_fix", label: "步骤 1.5 · 文风纠错" },
  { value: "full_plan", label: "步骤 2 · 全文规划" },
  { value: "card_prompt", label: "步骤 3 · 逐卡提示词" },
  { value: "card_revise", label: "交互 · 单卡改稿" },
];

const stagePrompts = computed(() =>
  props.prompts.filter((p) => p.group === "stage").sort((a, b) => a.stageOrder - b.stageOrder),
);

const cardRulePrompts = computed(() =>
  props.prompts.filter((p) => p.group === "card_rule").sort((a, b) => a.stageOrder - b.stageOrder),
);

const promptByKey = computed(() => {
  const map: Record<string, AdminPromptItem> = {};
  for (const item of props.prompts) {
    map[item.key] = item;
  }
  return map;
});

const activeItem = computed<AdminPromptItem | null>(() => {
  if (!props.prompts.length) return null;
  return promptByKey.value[selectedKey.value] || props.prompts[0] || null;
});

const isDirty = computed(() => {
  if (!activeItem.value) return false;
  return draftText.value.trim() !== activeItem.value.currentContent.trim();
});

const isDifferentFromDefault = computed(() => {
  if (!activeItem.value) return false;
  return draftText.value.trim() !== activeItem.value.defaultContent.trim();
});

interface PreviewSection {
  label: string;
  sourceKey: string;
  isLiveDraft: boolean;
  text: string;
}

const composedPreviewSections = computed<PreviewSection[]>(() => {
  const cur = activeItem.value;
  if (!cur) return [];

  const getText = (key: string) => {
    if (key === cur.key) return draftText.value.trim();
    return promptByKey.value[key]?.currentContent || "";
  };

  if (cur.key === "system") {
    const stageKey = previewStageKey.value;
    const stageSpec = promptByKey.value[stageKey];
    const sections: PreviewSection[] = [
      { label: "1. 通用系统指令（system · 编辑中）", sourceKey: "system", isLiveDraft: true, text: getText("system") },
      {
        label: `2. ${stageSpec?.stageBadge || ""} ${stageSpec?.title || stageKey}`,
        sourceKey: stageKey,
        isLiveDraft: false,
        text: getText(stageKey),
      },
    ];
    if (stageKey === "card_prompt" || stageKey === "card_revise") {
      const ruleKey = `card_rule_${previewCardType.value}`;
      sections.push({
        label: `3. 本卡图型规则（${previewCardType.value}）`,
        sourceKey: ruleKey,
        isLiveDraft: false,
        text: `【本卡图型规则（${previewCardType.value}）】\n${getText(ruleKey)}`,
      });
    }
    return sections;
  }

  if (cur.group === "card_rule" && cur.cardType) {
    const hostKey = previewRuleHost.value;
    const hostSpec = promptByKey.value[hostKey];
    return [
      { label: "1. 通用系统指令（system）", sourceKey: "system", isLiveDraft: false, text: getText("system") },
      {
        label: `2. ${hostSpec?.stageBadge || ""} ${hostSpec?.title || hostKey}`,
        sourceKey: hostKey,
        isLiveDraft: false,
        text: getText(hostKey),
      },
      {
        label: `3. 本卡图型规则（${cur.cardType} · 编辑中）`,
        sourceKey: cur.key,
        isLiveDraft: true,
        text: `【本卡图型规则（${cur.cardType}）】\n${getText(cur.key)}`,
      },
    ];
  }

  if (cur.key === "card_prompt_split" || cur.key === "card_revise_split") {
    return [
      {
        label: `1. ${cur.stageBadge} · ${cur.title}（独立模板 · 编辑中，不拼 system 与双语图型规则）`,
        sourceKey: cur.key,
        isLiveDraft: true,
        text: getText(cur.key),
      },
    ];
  }

  const sections: PreviewSection[] = [
    { label: "1. 通用系统指令（system）", sourceKey: "system", isLiveDraft: false, text: getText("system") },
    {
      label: `2. ${cur.stageBadge} · ${cur.title}（编辑中）`,
      sourceKey: cur.key,
      isLiveDraft: true,
      text: getText(cur.key),
    },
  ];
  if (cur.key === "card_prompt" || cur.key === "card_revise") {
    const ruleKey = `card_rule_${previewCardType.value}`;
    sections.push({
      label: `3. 本卡图型规则（${previewCardType.value}）`,
      sourceKey: ruleKey,
      isLiveDraft: false,
      text: `【本卡图型规则（${previewCardType.value}）】\n${getText(ruleKey)}`,
    });
  }
  return sections;
});

const composedFullText = computed(() =>
  composedPreviewSections.value
    .map((s) => s.text)
    .filter(Boolean)
    .join("\n\n"),
);

function syncDraftFromActive() {
  if (!activeItem.value) return;
  draftText.value = activeItem.value.currentContent;
  draftNote.value = "";
  showDefaultCompare.value = false;
  expandedHistoryId.value = null;
}

async function loadHistory(promptKey: string) {
  loadingHistory.value = true;
  try {
    const res = await api.adminPromptHistory(promptKey);
    historyItems.value = res.items;
  } catch (e) {
    historyItems.value = [];
    ui.showToast(e instanceof ApiError ? e.message : "加载修改历史失败");
  } finally {
    loadingHistory.value = false;
  }
}

function selectPrompt(key: string) {
  if (key === selectedKey.value) return;
  if (isDirty.value && !window.confirm("当前提示词有未保存的修改，切换将放弃这些修改，是否继续？")) {
    return;
  }
  selectedKey.value = key;
  syncDraftFromActive();
  void loadHistory(key);
}

function discardDraft() {
  if (!activeItem.value) return;
  draftText.value = activeItem.value.currentContent;
  draftNote.value = "";
}

function fillDefaultIntoEditor() {
  if (!activeItem.value) return;
  draftText.value = activeItem.value.defaultContent;
  ui.showToast("已将系统默认模板填入编辑框，点击「保存并立即生效」后应用");
}

async function savePrompt() {
  const cur = activeItem.value;
  if (!cur || saving.value) return;
  if (!draftText.value.trim()) {
    ui.showToast("提示词内容不能为空");
    return;
  }
  saving.value = true;
  try {
    const res = await api.adminUpdatePrompt(cur.key, draftText.value, draftNote.value);
    emit("prompt-updated", res.item);
    draftText.value = res.item.currentContent;
    draftNote.value = "";
    historyItems.value = res.history;
    ui.showToast(
      res.item.isCustomized
        ? `已保存「${res.item.title}」，新任务将立即生效`
        : `「${res.item.title}」内容与默认一致，已切换为系统默认`,
    );
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "保存提示词失败");
  } finally {
    saving.value = false;
  }
}

async function resetPrompt() {
  const cur = activeItem.value;
  if (!cur || resetting.value) return;
  if (
    !window.confirm(
      `确定将「${cur.title}」恢复为系统默认模板（${cur.filePath}）吗？原有修改仍可在历史记录中找回。`,
    )
  ) {
    return;
  }
  resetting.value = true;
  try {
    const res = await api.adminResetPrompt(cur.key);
    emit("prompt-updated", res.item);
    draftText.value = res.item.currentContent;
    draftNote.value = "";
    historyItems.value = res.history;
    ui.showToast(`已恢复「${res.item.title}」为系统默认`);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "恢复默认失败");
  } finally {
    resetting.value = false;
  }
}

async function rollbackVersion(entry: AdminPromptHistoryItem) {
  const cur = activeItem.value;
  if (!cur || rollingBackId.value) return;
  if (
    !window.confirm(
      `确定将「${cur.title}」回滚至 ${fmtDateTime(entry.createdAt)} 的历史版本吗？`,
    )
  ) {
    return;
  }
  rollingBackId.value = entry.id;
  try {
    const res = await api.adminRollbackPrompt(cur.key, entry.id);
    emit("prompt-updated", res.item);
    draftText.value = res.item.currentContent;
    draftNote.value = "";
    historyItems.value = res.history;
    ui.showToast(`已回滚「${res.item.title}」至所选历史版本`);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "回滚版本失败");
  } finally {
    rollingBackId.value = null;
  }
}

async function copyComposed() {
  try {
    await navigator.clipboard.writeText(composedFullText.value);
    ui.showToast("已复制完整拼装后的系统指令");
  } catch {
    ui.showToast("复制失败，请手动选中复制");
  }
}

function onEditorKeydown(e: KeyboardEvent) {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
    e.preventDefault();
    if (isDirty.value && !saving.value) {
      void savePrompt();
    }
  }
}

function fmtDateTime(iso: string | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function actionLabel(action: string): string {
  if (action === "update") return "保存自定义";
  if (action === "reset") return "恢复默认";
  if (action === "rollback") return "版本回滚";
  return action;
}

watch(
  () => props.prompts.length,
  (len) => {
    if (len > 0 && !draftText.value && activeItem.value) {
      syncDraftFromActive();
      void loadHistory(activeItem.value.key);
    }
  },
);

onMounted(() => {
  if (activeItem.value) {
    syncDraftFromActive();
    void loadHistory(activeItem.value.key);
  }
});
</script>

<template>
  <div class="prompt-admin-layout">
    <!-- Left Navigation: Pipeline Stages + 7 Card Rules -->
    <aside class="prompt-nav-card">
      <div class="prompt-nav-group-title">
        <span>流水线步骤提示词</span>
        <small>{{ stagePrompts.length }} 项</small>
      </div>
      <div class="prompt-nav-list">
        <button
          v-for="item in stagePrompts"
          :key="item.key"
          type="button"
          class="prompt-nav-item"
          :class="{ active: activeItem?.key === item.key }"
          @click="selectPrompt(item.key)"
        >
          <div class="prompt-nav-top">
            <span class="prompt-stage-pill">{{ item.stageBadge }}</span>
            <i class="spacer" />
            <span v-if="activeItem?.key === item.key && isDirty" class="prompt-dot dirty" title="有未保存修改" />
            <span v-else-if="item.isCustomized" class="prompt-dot custom" title="已自定义" />
          </div>
          <div class="prompt-nav-title">{{ item.title }}</div>
          <div class="prompt-nav-sub">
            <code>{{ item.filePath }}</code>
            <span v-if="item.isCustomized" class="prompt-custom-tag">已自定义</span>
          </div>
        </button>
      </div>

      <div class="prompt-nav-group-title" style="margin-top: 16px">
        <span>7 种图型专项规则</span>
        <small>追加到步骤 3 / 改稿</small>
      </div>
      <div class="prompt-nav-list">
        <button
          v-for="item in cardRulePrompts"
          :key="item.key"
          type="button"
          class="prompt-nav-item compact"
          :class="{ active: activeItem?.key === item.key }"
          @click="selectPrompt(item.key)"
        >
          <div class="prompt-nav-top">
            <span class="prompt-nav-title">{{ item.title }}</span>
            <i class="spacer" />
            <span v-if="activeItem?.key === item.key && isDirty" class="prompt-dot dirty" title="有未保存修改" />
            <span v-else-if="item.isCustomized" class="prompt-dot custom" title="已自定义" />
          </div>
          <div class="prompt-nav-sub">
            <code>{{ item.filePath }}</code>
            <span v-if="item.isCustomized" class="prompt-custom-tag">已自定义</span>
          </div>
        </button>
      </div>
    </aside>

    <!-- Right Workspace: Editor + Composed Preview / Schema Contract / History -->
    <section v-if="activeItem" class="prompt-editor-col">
      <div class="diag-card prompt-main-card">
        <div class="prompt-head">
          <div>
            <div class="row" style="flex-wrap: wrap; margin-bottom: 6px">
              <span class="prompt-stage-pill strong">{{ activeItem.stageBadge }}</span>
              <h2 class="prompt-title">{{ activeItem.title }}</h2>
              <span class="status-badge" :class="{ gray: !activeItem.isCustomized }">
                {{ activeItem.isCustomized ? "已自定义（生效中）" : "系统默认" }}
              </span>
              <span v-if="isDirty" class="status-badge warn">未保存修改</span>
            </div>
            <p class="prompt-desc">{{ activeItem.description }}</p>
            <div class="prompt-meta-row">
              <span>默认基线：<code>workbench/backend/prompts/{{ activeItem.filePath }}</code></span>
              <span>拼装方式：<code>{{ activeItem.composeInfo }}</code></span>
              <span v-if="activeItem.updatedAt">上次更新：{{ fmtDateTime(activeItem.updatedAt) }}</span>
            </div>
          </div>
        </div>

        <div class="prompt-toolbar">
          <span class="prompt-char-count">{{ draftText.trim().length }} 字符</span>
          <i class="spacer" />
          <button type="button" class="ghost" @click="showDefaultCompare = !showDefaultCompare">
            <AppIcon name="file" />
            {{ showDefaultCompare ? "收起默认对照" : "对照系统默认" }}
          </button>
          <button type="button" class="ghost" :disabled="!isDirty" @click="discardDraft">
            <AppIcon name="undo" />
            放弃未保存
          </button>
          <button
            type="button"
            class="outline"
            :disabled="!activeItem.isCustomized || resetting"
            @click="resetPrompt"
          >
            {{ resetting ? "恢复中..." : "一键恢复默认" }}
          </button>
        </div>

        <div v-if="showDefaultCompare" class="prompt-default-box">
          <div class="row" style="margin-bottom: 6px">
            <strong>系统默认基线（只读 · {{ activeItem.filePath }}）</strong>
            <i class="spacer" />
            <button
              type="button"
              class="link"
              :disabled="!isDifferentFromDefault"
              @click="fillDefaultIntoEditor"
            >
              填入编辑框
            </button>
          </div>
          <pre class="prompt-pre">{{ activeItem.defaultContent }}</pre>
        </div>

        <textarea
          v-model="draftText"
          class="prompt-textarea"
          spellcheck="false"
          placeholder="输入该步骤的提示词指令..."
          @keydown="onEditorKeydown"
        />

        <div class="prompt-save-bar">
          <input
            v-model="draftNote"
            type="text"
            class="prompt-note-input"
            maxlength="200"
            placeholder="可选：填写修改备注（如：调整拆段字数到 60 字），记录在版本历史中"
            @keyup.enter="isDirty && savePrompt()"
          />
          <button
            type="button"
            class="primary"
            :disabled="!isDirty || !draftText.trim() || saving"
            @click="savePrompt"
          >
            <AppIcon name="safe" />
            {{ saving ? "保存中..." : "保存并立即生效" }}
          </button>
        </div>
      </div>

      <!-- Inspector Tabs: Composed Preview / Input-Output Contract / History -->
      <div class="diag-card prompt-inspector-card">
        <div class="prompt-tab-bar">
          <button
            type="button"
            class="prompt-tab-btn"
            :class="{ active: activeInspectorTab === 'preview' }"
            @click="activeInspectorTab = 'preview'"
          >
            <AppIcon name="ai" />
            实际完整拼装预览
          </button>
          <button
            type="button"
            class="prompt-tab-btn"
            :class="{ active: activeInspectorTab === 'contract' }"
            @click="activeInspectorTab = 'contract'"
          >
            <AppIcon name="code" />
            固定输入 / 输出字段说明
          </button>
          <button
            type="button"
            class="prompt-tab-btn"
            :class="{ active: activeInspectorTab === 'history' }"
            @click="activeInspectorTab = 'history'; loadHistory(activeItem.key)"
          >
            <AppIcon name="time" />
            修改历史与回滚 ({{ Math.max(activeItem.historyCount, historyItems.length) }})
          </button>
        </div>

        <!-- Tab 1: Composed Instructions Live Preview -->
        <div v-if="activeInspectorTab === 'preview'" class="prompt-inspector-body">
          <div class="row" style="flex-wrap: wrap; margin-bottom: 10px">
            <span style="font-size: 12.5px; color: var(--muted)">
              实时展示发送给 OpenAI Responses API 的完整 <code>instructions</code>（共 {{ composedFullText.length }} 字符）：
            </span>
            <i class="spacer" />
            <button type="button" class="outline" @click="copyComposed">
              <AppIcon name="copy" />
              复制完整拼装
            </button>
          </div>

          <div v-if="activeItem.key === 'system'" class="prompt-preview-controls">
            <span class="control-label">搭配步骤：</span>
            <button
              v-for="opt in STAGE_PREVIEW_OPTIONS"
              :key="opt.value"
              type="button"
              class="mini-pill-btn"
              :class="{ active: previewStageKey === opt.value }"
              @click="previewStageKey = opt.value"
            >
              {{ opt.label }}
            </button>
          </div>

          <div
            v-if="
              activeItem.key === 'card_prompt' ||
              activeItem.key === 'card_revise' ||
              (activeItem.key === 'system' && (previewStageKey === 'card_prompt' || previewStageKey === 'card_revise'))
            "
            class="prompt-preview-controls"
          >
            <span class="control-label">附加图型规则：</span>
            <button
              v-for="opt in CARD_TYPE_OPTIONS"
              :key="opt.value"
              type="button"
              class="mini-pill-btn"
              :class="{ active: previewCardType === opt.value }"
              @click="previewCardType = opt.value"
            >
              {{ opt.label }}
            </button>
          </div>

          <div v-if="activeItem.group === 'card_rule'" class="prompt-preview-controls">
            <span class="control-label">宿主步骤：</span>
            <button
              type="button"
              class="mini-pill-btn"
              :class="{ active: previewRuleHost === 'card_prompt' }"
              @click="previewRuleHost = 'card_prompt'"
            >
              步骤 3 · 逐卡生成提示词
            </button>
            <button
              type="button"
              class="mini-pill-btn"
              :class="{ active: previewRuleHost === 'card_revise' }"
              @click="previewRuleHost = 'card_revise'"
            >
              交互 · 工作台单卡改稿
            </button>
          </div>

          <div class="composed-stack">
            <div
              v-for="(sec, idx) in composedPreviewSections"
              :key="idx"
              class="composed-block"
              :class="{ 'is-live': sec.isLiveDraft }"
            >
              <div class="composed-block-head">
                <strong>{{ sec.label }}</strong>
                <span v-if="sec.isLiveDraft" class="live-badge">实时预览当前编辑框</span>
              </div>
              <pre class="prompt-pre">{{ sec.text }}</pre>
            </div>
          </div>
        </div>

        <!-- Tab 2: Fixed Input/Output JSON Schema Contract & Guardrails -->
        <div v-else-if="activeInspectorTab === 'contract'" class="prompt-inspector-body">
          <div v-if="activeItem.guardrailTips.length" class="guardrail-box">
            <strong>防改坏护栏提醒</strong>
            <ul>
              <li v-for="(tip, i) in activeItem.guardrailTips" :key="i">{{ tip }}</li>
            </ul>
          </div>

          <div class="contract-grid">
            <div class="contract-col">
              <h4>后端传入 JSON 字段（Input Payload）</h4>
              <div v-if="!activeItem.inputContract.length" class="empty-note">
                图型规则不单独发起调用，随 <code>card_prompt</code> 或 <code>card_revise</code> 共同接收上下文。
              </div>
              <div v-else class="contract-list">
                <div v-for="field in activeItem.inputContract" :key="field.name" class="contract-row">
                  <code>{{ field.name }}</code>
                  <span>{{ field.desc }}</span>
                </div>
              </div>
            </div>

            <div class="contract-col">
              <h4>后端强校验的输出 JSON 字段（Structured Output）</h4>
              <div v-if="!activeItem.outputContract.length" class="empty-note">
                图型规则不改变外层 JSON Schema，只约束 <code>prompt</code>、<code>ratio</code>、<code>copy</code> 等内容细节。
              </div>
              <div v-else class="contract-list">
                <div v-for="field in activeItem.outputContract" :key="field.name" class="contract-row">
                  <div>
                    <code>{{ field.name }}</code>
                    <em class="type-pill">{{ field.type }}</em>
                  </div>
                  <span>{{ field.desc }}</span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- Tab 3: Revision History & Rollback -->
        <div v-else class="prompt-inspector-body">
          <div v-if="loadingHistory" class="empty-note">正在加载修改历史...</div>
          <div v-else-if="!historyItems.length" class="empty-note">
            当前项尚无修改记录，正在使用默认模板（<code>{{ activeItem.filePath }}</code>）。每次保存、恢复默认或回滚都会自动归档在此（单条最多保留 30 个历史版本）。
          </div>
          <div v-else class="history-list">
            <div v-for="entry in historyItems" :key="entry.id" class="history-item">
              <div class="row" style="flex-wrap: wrap">
                <span class="status-badge" :class="{ gray: entry.action === 'reset' }">
                  {{ actionLabel(entry.action) }}
                </span>
                <span class="history-time">{{ fmtDateTime(entry.createdAt) }}</span>
                <span v-if="entry.note" class="history-note">{{ entry.note }}</span>
                <i class="spacer" />
                <button
                  type="button"
                  class="ghost"
                  @click="expandedHistoryId = expandedHistoryId === entry.id ? null : entry.id"
                >
                  {{ expandedHistoryId === entry.id ? "收起内容" : "查看内容" }}
                </button>
                <button
                  type="button"
                  class="outline"
                  :disabled="rollingBackId === entry.id"
                  @click="rollbackVersion(entry)"
                >
                  {{ rollingBackId === entry.id ? "回滚中..." : "回滚到此版本" }}
                </button>
              </div>
              <pre v-if="expandedHistoryId === entry.id" class="prompt-pre history-pre">{{ entry.content }}</pre>
            </div>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>
