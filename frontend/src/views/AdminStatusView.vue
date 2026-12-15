<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import AdminPromptsPanel from "@/components/AdminPromptsPanel.vue";
import AppIcon from "@/components/AppIcon.vue";
import { api, ApiError } from "@/api/client";
import { useUiStore } from "@/stores/ui";
import type {
  AdminPromptItem,
  AdminStatusResponse,
  AdminTestResponse,
  AiTextProfileSummary,
  ReasoningEffortMode,
} from "@/types/workbench";

interface ProfileEditDraft {
  label: string;
  baseUrl: string;
  model: string;
  apiKey: string;
  jsonMode: "json_schema" | "json_object";
  reasoningEffort: ReasoningEffortMode;
  timeoutSeconds: number;
  showAdvanced: boolean;
}

interface NewProfileDraft {
  presetKey: "deepseek-flash" | "openai-responses" | "custom";
  label: string;
  provider: "openai-responses" | "deepseek-responses";
  baseUrl: string;
  model: string;
  apiKey: string;
  jsonMode: "json_schema" | "json_object";
  reasoningEffort: ReasoningEffortMode;
  timeoutSeconds: number;
  showAdvanced: boolean;
}

interface ImageEditDraft {
  imageModel: string;
  orchestratorModel: string;
  baseUrl: string;
  apiKey: string;
  quality: "high" | "medium" | "low" | "auto";
  inputFidelity: "high" | "low";
  timeoutSeconds: number;
}

const route = useRoute();
const router = useRouter();
const ui = useUiStore();

const activeTab = ref<"prompts" | "diagnostics">(
  route.query.tab === "diagnostics" ? "diagnostics" : "prompts",
);

const passcode = ref("");
const unlocked = ref(false);
const errorMsg = ref("");
const statusData = ref<AdminStatusResponse | null>(null);
const jobs = ref<Record<string, unknown>[]>([]);
const prompts = ref<AdminPromptItem[]>([]);
const loading = ref(true);

const testingProfileId = ref<string | null>(null);
const switchingProfileId = ref<string | null>(null);
const savingProfileId = ref<string | null>(null);
const editingProfileId = ref<string | null>(null);
const profileDraft = ref<ProfileEditDraft | null>(null);
const quickKeys = ref<Record<string, string>>({});

const showAddPanel = ref(false);
const creatingProfile = ref(false);
const newProfile = ref<NewProfileDraft>({
  presetKey: "deepseek-flash",
  label: "DeepSeek Flash",
  provider: "deepseek-responses",
  baseUrl: "https://api.deepseek.com",
  model: "deepseek-flash",
  apiKey: "",
  jsonMode: "json_object",
  reasoningEffort: "auto",
  timeoutSeconds: 120,
  showAdvanced: false,
});

const editingImageConfig = ref(false);
const savingImageConfig = ref(false);
const imageDraft = ref<ImageEditDraft>({
  imageModel: "gpt-image-2.6-sunburst",
  orchestratorModel: "",
  baseUrl: "",
  apiKey: "",
  quality: "high",
  inputFidelity: "high",
  timeoutSeconds: 180,
});

const editingWechatConfig = ref(false);
const savingWechatConfig = ref(false);
const wechatDraft = ref({
  accountName: "",
  defaultAuthor: "",
  appId: "",
  appSecret: "",
});

const testingWx = ref(false);
const profileTests = ref<Record<string, AdminTestResponse>>({});
const wxTest = ref<AdminTestResponse | null>(null);
const effortDrafts = ref<Record<string, ReasoningEffortMode>>({});

const REASONING_OPTIONS: { value: ReasoningEffortMode; label: string; hint: string }[] = [
  { value: "auto", label: "智能分层（推荐）", hint: "翻译/文风/改卡/探针关思考，全文结构规划自动开 low" },
  { value: "none", label: "全部关闭（极速）", hint: "所有阶段不思考，速度最快、消耗最低" },
  { value: "low", label: "轻度思考（low）", hint: "所有业务阶段开启轻度思考（探针仍关思考）" },
  { value: "high", label: "深度思考（high）", hint: "复杂长文精雕，速度较慢但推理更深" },
  { value: "max", label: "最高深度（max）", hint: "最长思考链路，仅建议不赶时间时开启" },
];

const ADD_PRESETS: {
  key: NewProfileDraft["presetKey"];
  title: string;
  label: string;
  provider: "openai-responses" | "deepseek-responses";
  baseUrl: string;
  model: string;
  jsonMode: "json_schema" | "json_object";
  reasoningEffort: ReasoningEffortMode;
  timeoutSeconds: number;
  showAdvanced: boolean;
}[] = [
  {
    key: "deepseek-flash",
    title: "DeepSeek Flash（预填）",
    label: "DeepSeek Flash",
    provider: "deepseek-responses",
    baseUrl: "https://api.deepseek.com",
    model: "deepseek-flash",
    jsonMode: "json_object",
    reasoningEffort: "auto",
    timeoutSeconds: 120,
    showAdvanced: false,
  },
  {
    key: "openai-responses",
    title: "OpenAI Responses（预填）",
    label: "OpenAI Responses",
    provider: "openai-responses",
    baseUrl: "https://api.openai.com/v1",
    model: "gpt-5-mini",
    jsonMode: "json_schema",
    reasoningEffort: "auto",
    timeoutSeconds: 90,
    showAdvanced: false,
  },
  {
    key: "custom",
    title: "自定义兼容网关",
    label: "自定义模型",
    provider: "openai-responses",
    baseUrl: "https://api.openai.com/v1",
    model: "",
    jsonMode: "json_object",
    reasoningEffort: "auto",
    timeoutSeconds: 90,
    showAdvanced: true,
  },
];

const customizedPromptCount = computed(() => prompts.value.filter((p) => p.isCustomized).length);

const textProfiles = computed<AiTextProfileSummary[]>(() => {
  const ai = statusData.value?.ai;
  if (!ai) return [];
  if (ai.profiles && ai.profiles.length > 0) return ai.profiles;
  return [
    {
      id: ai.activeProfileId || "openai",
      label: ai.activeProfileLabel || "OpenAI Responses",
      provider: ai.provider,
      model: ai.model,
      modelValue: ai.model,
      baseUrl: "",
      jsonMode: "json_schema",
      reasoningEffort: ai.activeReasoningEffort || "",
      supportsReasoningEffort: false,
      configured: ai.configured,
      active: true,
    },
  ];
});

function syncEffortDrafts(ai: AdminStatusResponse["ai"]) {
  const next: Record<string, ReasoningEffortMode> = {};
  for (const p of ai.profiles || []) {
    if (p.supportsReasoningEffort) {
      const val = (p.reasoningEffort || "auto") as ReasoningEffortMode;
      next[p.id] = REASONING_OPTIONS.some((o) => o.value === val) ? val : "auto";
    }
  }
  effortDrafts.value = next;
}

function getEffortHint(mode: ReasoningEffortMode | undefined): string {
  return REASONING_OPTIONS.find((o) => o.value === mode)?.hint || "";
}

function applyAddPreset(key: NewProfileDraft["presetKey"]) {
  const p = ADD_PRESETS.find((x) => x.key === key) || ADD_PRESETS[0];
  newProfile.value = {
    presetKey: p.key,
    label: p.label,
    provider: p.provider,
    baseUrl: p.baseUrl,
    model: p.model,
    apiKey: newProfile.value.apiKey,
    jsonMode: p.jsonMode,
    reasoningEffort: p.reasoningEffort,
    timeoutSeconds: p.timeoutSeconds,
    showAdvanced: p.showAdvanced,
  };
}

function toggleAddPanel() {
  showAddPanel.value = !showAddPanel.value;
  if (showAddPanel.value) {
    newProfile.value.apiKey = "";
    applyAddPreset("deepseek-flash");
  }
}

async function submitNewProfile(activate: boolean) {
  if (creatingProfile.value) return;
  const d = newProfile.value;
  if (!d.apiKey.trim()) {
    ui.showToast("请先粘贴 API Key");
    return;
  }
  if (!d.model.trim()) {
    ui.showToast("请填写模型名");
    return;
  }
  creatingProfile.value = true;
  try {
    const res = await api.adminCreateAiProfile({
      label: d.label.trim() || d.model.trim(),
      provider: d.provider,
      baseUrl: d.baseUrl.trim(),
      model: d.model.trim(),
      apiKey: d.apiKey.trim(),
      jsonMode: d.jsonMode,
      reasoningEffort: d.provider === "deepseek-responses" ? d.reasoningEffort : undefined,
      timeoutSeconds: Number(d.timeoutSeconds) || undefined,
      activate,
    });
    if (statusData.value) {
      statusData.value = { ...statusData.value, ai: res.ai };
      syncEffortDrafts(res.ai);
    }
    showAddPanel.value = false;
    newProfile.value.apiKey = "";
    await ui.refreshAuth();
    ui.showToast(activate ? `已添加并切换到 ${d.label.trim() || d.model.trim()}` : `已添加渠道 ${d.label.trim() || d.model.trim()}`);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "新增模型渠道失败");
  } finally {
    creatingProfile.value = false;
  }
}

async function saveQuickKey(profile: AiTextProfileSummary, activate: boolean) {
  const keyVal = (quickKeys.value[profile.id] || "").trim();
  if (!keyVal || savingProfileId.value) {
    ui.showToast("请先输入 API Key");
    return;
  }
  savingProfileId.value = profile.id;
  try {
    const fallbackModel =
      profile.modelValue || (profile.id === "deepseek" ? "deepseek-flash" : "gpt-5-mini");
    const res = await api.adminUpdateAiProfile(profile.id, {
      apiKey: keyVal,
      model: fallbackModel,
      activate,
    });
    if (statusData.value) {
      statusData.value = { ...statusData.value, ai: res.ai };
      syncEffortDrafts(res.ai);
    }
    quickKeys.value = { ...quickKeys.value, [profile.id]: "" };
    await ui.refreshAuth();
    ui.showToast(
      activate
        ? `${profile.label}（${fallbackModel}）已保存并启用`
        : `${profile.label} 密钥已保存，可随时切换使用`,
    );
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "保存 API Key 失败");
  } finally {
    savingProfileId.value = null;
  }
}

async function loadAdminData() {
  loading.value = true;
  errorMsg.value = "";
  try {
    const [st, j, pr] = await Promise.all([
      api.adminStatus(),
      api.adminJobs(),
      api.adminListPrompts(),
    ]);
    statusData.value = st;
    syncEffortDrafts(st.ai);
    jobs.value = j.items;
    prompts.value = pr.items;
    unlocked.value = true;
  } catch (e) {
    unlocked.value = false;
    if (e instanceof ApiError) {
      errorMsg.value = e.message;
    }
  } finally {
    loading.value = false;
  }
}

async function submitAdminPasscode() {
  if (!passcode.value.trim()) return;
  errorMsg.value = "";
  try {
    await api.adminLogin(passcode.value.trim());
    passcode.value = "";
    await loadAdminData();
  } catch (e) {
    errorMsg.value = e instanceof ApiError ? e.message : "管理员验证失败";
  }
}

function openProfileEditor(profile: AiTextProfileSummary, expandAdvanced = false) {
  if (editingProfileId.value === profile.id) {
    editingProfileId.value = null;
    profileDraft.value = null;
    return;
  }
  const jm = profile.jsonMode === "json_object" ? "json_object" : "json_schema";
  const eff = (effortDrafts.value[profile.id] || profile.reasoningEffort || "auto") as ReasoningEffortMode;
  editingProfileId.value = profile.id;
  profileDraft.value = {
    label: profile.label,
    baseUrl: profile.baseUrl || (profile.id === "deepseek" ? "https://api.deepseek.com" : "https://api.openai.com/v1"),
    model: profile.modelValue || (profile.id === "deepseek" ? "deepseek-flash" : "gpt-5-mini"),
    apiKey: "",
    jsonMode: jm,
    reasoningEffort: REASONING_OPTIONS.some((o) => o.value === eff) ? eff : "auto",
    timeoutSeconds: Math.round(profile.timeoutSeconds || (profile.id === "deepseek" ? 120 : 90)),
    showAdvanced: expandAdvanced,
  };
}

async function saveProfileConfig(profile: AiTextProfileSummary, activate = false) {
  if (!profileDraft.value || savingProfileId.value) return;
  savingProfileId.value = profile.id;
  try {
    const d = profileDraft.value;
    const res = await api.adminUpdateAiProfile(profile.id, {
      label: profile.isCustom ? d.label.trim() : undefined,
      baseUrl: d.baseUrl.trim(),
      model: d.model.trim(),
      apiKey: d.apiKey.trim() || undefined,
      jsonMode: d.jsonMode,
      reasoningEffort: profile.supportsReasoningEffort ? d.reasoningEffort : undefined,
      timeoutSeconds: Number(d.timeoutSeconds) || undefined,
      activate,
    });
    if (statusData.value) {
      statusData.value = { ...statusData.value, ai: res.ai };
      syncEffortDrafts(res.ai);
    }
    editingProfileId.value = null;
    profileDraft.value = null;
    await ui.refreshAuth();
    ui.showToast(activate ? `${profile.label} 已保存并设为当前模型` : `${profile.label} 配置已保存`);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "保存渠道配置失败");
  } finally {
    savingProfileId.value = null;
  }
}

async function resetProfileConfig(profile: AiTextProfileSummary) {
  if (savingProfileId.value) return;
  savingProfileId.value = profile.id;
  try {
    const res = await api.adminResetAiProfile(profile.id);
    if (statusData.value) {
      statusData.value = { ...statusData.value, ai: res.ai };
      syncEffortDrafts(res.ai);
    }
    editingProfileId.value = null;
    profileDraft.value = null;
    await ui.refreshAuth();
    ui.showToast(`${profile.label} 已恢复 .env 默认配置`);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "恢复默认配置失败");
  } finally {
    savingProfileId.value = null;
  }
}

async function deleteProfile(profile: AiTextProfileSummary) {
  if (!profile.isCustom || savingProfileId.value) return;
  if (!window.confirm(`确定删除自定义渠道「${profile.label}」吗？`)) return;
  savingProfileId.value = profile.id;
  try {
    const res = await api.adminDeleteAiProfile(profile.id);
    if (statusData.value) {
      statusData.value = { ...statusData.value, ai: res.ai };
      syncEffortDrafts(res.ai);
    }
    if (editingProfileId.value === profile.id) {
      editingProfileId.value = null;
      profileDraft.value = null;
    }
    await ui.refreshAuth();
    ui.showToast(`已删除渠道「${profile.label}」`);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "删除渠道失败");
  } finally {
    savingProfileId.value = null;
  }
}

function openImageConfigEditor() {
  if (editingImageConfig.value) {
    editingImageConfig.value = false;
    return;
  }
  const img = statusData.value?.ai.image;
  const q = img?.quality;
  const fid = img?.inputFidelity;
  imageDraft.value = {
    imageModel: img?.modelValue ?? (img?.model && img.model !== "未配置" ? img.model : "gpt-image-2.6-sunburst"),
    orchestratorModel: img?.orchestratorModelValue || "",
    baseUrl: img?.baseUrlOverrideValue || "",
    apiKey: "",
    quality: q === "medium" || q === "low" || q === "auto" ? q : "high",
    inputFidelity: fid === "low" ? "low" : "high",
    timeoutSeconds: Math.round(img?.timeoutSeconds || 180),
  };
  editingImageConfig.value = true;
}

async function saveImageConfig() {
  if (savingImageConfig.value) return;
  savingImageConfig.value = true;
  try {
    const d = imageDraft.value;
    const res = await api.adminUpdateAiImageConfig({
      imageModel: d.imageModel.trim(),
      orchestratorModel: d.orchestratorModel.trim(),
      baseUrl: d.baseUrl.trim(),
      apiKey: d.apiKey.trim() || undefined,
      quality: d.quality,
      inputFidelity: d.inputFidelity,
      timeoutSeconds: Number(d.timeoutSeconds) || undefined,
    });
    if (statusData.value) {
      statusData.value = { ...statusData.value, ai: res.ai };
    }
    editingImageConfig.value = false;
    await ui.refreshAuth();
    ui.showToast("生图通道配置已保存并立即生效");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "保存生图配置失败");
  } finally {
    savingImageConfig.value = false;
  }
}

async function resetImageConfig() {
  if (savingImageConfig.value) return;
  savingImageConfig.value = true;
  try {
    const res = await api.adminResetAiImageConfig();
    if (statusData.value) {
      statusData.value = { ...statusData.value, ai: res.ai };
    }
    editingImageConfig.value = false;
    await ui.refreshAuth();
    ui.showToast("生图通道已恢复 .env / OpenAI 渠道默认配置");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "恢复默认配置失败");
  } finally {
    savingImageConfig.value = false;
  }
}

async function activateProfile(profile: AiTextProfileSummary) {
  if (!profile.configured || switchingProfileId.value) return;
  switchingProfileId.value = profile.id;
  try {
    const effort = profile.supportsReasoningEffort ? effortDrafts.value[profile.id] : undefined;
    const res = await api.adminUpdateAiModel(profile.id, effort);
    if (statusData.value) {
      statusData.value = { ...statusData.value, ai: res.ai };
      syncEffortDrafts(res.ai);
    }
    await ui.refreshAuth();
    ui.showToast(`已切换文本模型为 ${profile.label}（${profile.model}），对后续新任务生效`);
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "切换模型失败");
  } finally {
    switchingProfileId.value = null;
  }
}

async function handleEffortChange(profile: AiTextProfileSummary) {
  if (!profile.configured) return;
  if (profile.active) {
    await activateProfile(profile);
  } else {
    try {
      const res = await api.adminUpdateAiProfile(profile.id, {
        reasoningEffort: effortDrafts.value[profile.id],
      });
      if (statusData.value) {
        statusData.value = { ...statusData.value, ai: res.ai };
        syncEffortDrafts(res.ai);
      }
      ui.showToast(`已更新 ${profile.label} 思考策略`);
    } catch (e) {
      ui.showToast(e instanceof ApiError ? e.message : "更新思考策略失败");
    }
  }
}

async function runProfileTest(profile: AiTextProfileSummary) {
  testingProfileId.value = profile.id;
  try {
    const res = await api.adminTest("ai", profile.id);
    profileTests.value = { ...profileTests.value, [profile.id]: res };
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "连接测试失败");
  } finally {
    testingProfileId.value = null;
  }
}

async function runWechatTest() {
  testingWx.value = true;
  try {
    wxTest.value = await api.adminTest("wechat");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "微信连接测试失败");
  } finally {
    testingWx.value = false;
  }
}

function openWechatConfigEditor() {
  if (editingWechatConfig.value) {
    editingWechatConfig.value = false;
    return;
  }
  const wx = statusData.value?.wechat;
  wechatDraft.value = {
    accountName: wx?.accountName || "HIT 扫地僧",
    defaultAuthor: wx?.defaultAuthor || "HIT 扫地僧",
    appId: wx?.appId || "",
    appSecret: "",
  };
  editingWechatConfig.value = true;
}

async function saveWechatConfig() {
  if (savingWechatConfig.value) return;
  savingWechatConfig.value = true;
  try {
    const d = wechatDraft.value;
    const res = await api.adminUpdateWechatConfig({
      accountName: d.accountName.trim(),
      defaultAuthor: d.defaultAuthor.trim(),
      appId: d.appId.trim(),
      appSecret: d.appSecret.trim() || undefined,
    });
    if (statusData.value) {
      statusData.value = { ...statusData.value, wechat: res.wechat };
    }
    editingWechatConfig.value = false;
    wechatDraft.value.appSecret = "";
    wxTest.value = null;
    await ui.refreshAuth();
    ui.showToast("公众号配置已保存并立即生效，建议点一次「测试微信连接」核对");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "保存公众号配置失败");
  } finally {
    savingWechatConfig.value = false;
  }
}

async function resetWechatConfig() {
  if (savingWechatConfig.value) return;
  savingWechatConfig.value = true;
  try {
    const res = await api.adminResetWechatConfig();
    if (statusData.value) {
      statusData.value = { ...statusData.value, wechat: res.wechat };
    }
    editingWechatConfig.value = false;
    wechatDraft.value.appSecret = "";
    wxTest.value = null;
    await ui.refreshAuth();
    ui.showToast("公众号配置已恢复 .env 默认值");
  } catch (e) {
    ui.showToast(e instanceof ApiError ? e.message : "恢复默认配置失败");
  } finally {
    savingWechatConfig.value = false;
  }
}

function handlePromptUpdated(updated: AdminPromptItem) {
  const idx = prompts.value.findIndex((p) => p.key === updated.key);
  if (idx >= 0) {
    prompts.value[idx] = updated;
  }
}

function switchTab(tab: "prompts" | "diagnostics") {
  activeTab.value = tab;
  router.replace({ query: { ...route.query, tab } });
}

function fmtTime(iso: string | undefined): string {
  if (!iso) return "未测试";
  return new Date(iso).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

onMounted(loadAdminData);
</script>

<template>
  <div>
    <header class="app-header">
      <strong class="logo" @click="router.push('/')">
        <img class="logo-mark" src="/assets/logo-ip-128.png" width="26" height="26" alt="HIT 扫地僧" />
        <span>HIT 扫地僧</span>
      </strong>
      <span class="divider" />
      <span class="subtitle">后台管理</span>
      <i style="flex: 1" />
      <button type="button" class="ghost" @click="ui.toggleTheme()">
        <AppIcon name="sliders" />
        <span>{{ ui.theme === "dark" ? "浅色" : "深色" }}</span>
      </button>
      <button type="button" class="ghost" @click="router.push('/')">
        <AppIcon name="back" />
        返回工作台
      </button>
    </header>

    <div class="dot-canvas">
      <section class="admin-wrap">
        <div class="admin-head-row">
          <div>
            <h1 style="margin: 0 0 6px; font-size: 22px">后台管理</h1>
            <p style="margin: 0; color: var(--muted); font-size: 13.5px">
              在线管理 AI 提示词、多套文本模型配置与独立生图通道；多套模型并存不互相覆盖，填好 API Key 即可随时一键切换。
            </p>
          </div>
        </div>

        <div v-if="loading" style="padding: 32px 0; color: var(--muted)">正在校验管理状态...</div>

        <div v-else-if="!unlocked" class="diag-card" style="max-width: 440px; margin-top: 18px">
          <h2 style="margin: 0 0 8px; font-size: 16px">独立管理员鉴权</h2>
          <p style="margin: 0 0 12px; font-size: 13px; color: var(--muted)">
            {{ errorMsg || "请输入服务端 WORKBENCH_ADMIN_PASSCODE 以管理提示词与模型配置。" }}
          </p>
          <div class="row">
            <input
              v-model="passcode"
              type="password"
              placeholder="输入管理员口令"
              style="
                flex: 1;
                height: 34px;
                padding: 0 10px;
                border-radius: var(--r-sm);
                border: 1px solid var(--line-strong);
                background: var(--paper);
              "
              @keyup.enter="submitAdminPasscode"
            />
            <button type="button" class="primary" @click="submitAdminPasscode">进入后台</button>
          </div>
        </div>

        <template v-else-if="statusData">
          <div class="admin-tabs">
            <button
              type="button"
              class="admin-tab-btn"
              :class="{ active: activeTab === 'prompts' }"
              @click="switchTab('prompts')"
            >
              <AppIcon name="edit" />
              <span>AI 提示词配置</span>
              <span class="total-pill">
                {{ customizedPromptCount > 0 ? `已自定义 ${customizedPromptCount}/${prompts.length}` : `${prompts.length} 项默认` }}
              </span>
            </button>
            <button
              type="button"
              class="admin-tab-btn"
              :class="{ active: activeTab === 'diagnostics' }"
              @click="switchTab('diagnostics')"
            >
              <AppIcon name="ai" />
              <span>模型切换与系统诊断</span>
              <span class="status-badge" :class="{ warn: !statusData.ai.configured }">
                {{ statusData.ai.configured ? statusData.ai.model : "AI 待配置" }}
              </span>
            </button>
          </div>

          <AdminPromptsPanel
            v-if="activeTab === 'prompts'"
            :prompts="prompts"
            @prompt-updated="handlePromptUpdated"
          />

          <template v-else>
            <div class="diag-card" style="margin-top: 14px">
              <div class="row" style="margin-bottom: 12px; flex-wrap: wrap">
                <AppIcon name="ai" />
                <strong style="font-size: 15px">文本模型切换（多渠道并存）</strong>
                <span class="status-badge" :class="{ warn: !statusData.ai.configured }">
                  {{
                    statusData.ai.configured
                      ? `当前使用：${statusData.ai.activeProfileLabel || statusData.ai.provider} · ${statusData.ai.model}`
                      : "请先为任一渠道填写 API Key"
                  }}
                </span>
                <i class="spacer" />
                <button type="button" class="outline" @click="toggleAddPanel">
                  {{ showAddPanel ? "收起新增" : "+ 新增模型渠道" }}
                </button>
              </div>
              <p style="margin: 0 0 12px; color: var(--muted); font-size: 12.5px">
                每个模型渠道独立保存、互不覆盖，随时一键切换（API Key 只写不回显明文）。预置渠道已填好端点与模型名，粘贴 API Key 即可用。
              </p>

              <form v-if="showAddPanel" class="model-add-panel" @submit.prevent="submitNewProfile(true)">
                <div class="row" style="flex-wrap: wrap">
                  <strong style="font-size: 13.5px">新增文本模型渠道</strong>
                  <i class="spacer" />
                  <div class="preset-pill-row">
                    <button
                      v-for="preset in ADD_PRESETS"
                      :key="preset.key"
                      type="button"
                      class="preset-pill"
                      :class="{ active: newProfile.presetKey === preset.key }"
                      @click="applyAddPreset(preset.key)"
                    >
                      {{ preset.title }}
                    </button>
                  </div>
                </div>

                <label class="model-form-field">
                  <span>API Key（必填，其余参数已按所选模板预填）</span>
                  <input
                    v-model="newProfile.apiKey"
                    type="password"
                    autocomplete="off"
                    class="model-form-input"
                    placeholder="粘贴该渠道的 API Key"
                    required
                  />
                </label>

                <div class="model-form-row">
                  <label class="model-form-field">
                    <span>渠道名称（便于切换时区分）</span>
                    <input v-model="newProfile.label" type="text" class="model-form-input" placeholder="如：DeepSeek 备用 / 公司中转" required />
                  </label>
                  <label class="model-form-field">
                    <span>模型名</span>
                    <input v-model="newProfile.model" type="text" class="model-form-input" placeholder="如：deepseek-flash / gpt-5.4" required />
                  </label>
                </div>

                <button
                  type="button"
                  class="model-adv-toggle"
                  @click="newProfile.showAdvanced = !newProfile.showAdvanced"
                >
                  {{ newProfile.showAdvanced ? "收起高级参数" : `展开高级参数（当前已预填：${newProfile.baseUrl} · ${newProfile.jsonMode}）` }}
                </button>

                <template v-if="newProfile.showAdvanced">
                  <label class="model-form-field">
                    <span>端点 Base URL</span>
                    <input v-model="newProfile.baseUrl" type="text" class="model-form-input" required />
                  </label>
                  <div class="model-form-row">
                    <label class="model-form-field">
                      <span>协议类型</span>
                      <select v-model="newProfile.provider" class="model-form-input">
                        <option value="deepseek-responses">DeepSeek Responses（含思考档位）</option>
                        <option value="openai-responses">OpenAI Responses</option>
                      </select>
                    </label>
                    <label class="model-form-field">
                      <span>JSON 输出模式</span>
                      <select v-model="newProfile.jsonMode" class="model-form-input">
                        <option value="json_object">json_object（DeepSeek / 通用）</option>
                        <option value="json_schema">json_schema（OpenAI 严格）</option>
                      </select>
                    </label>
                  </div>
                  <div class="model-form-row">
                    <label v-if="newProfile.provider === 'deepseek-responses'" class="model-form-field">
                      <span>思考模式策略</span>
                      <select v-model="newProfile.reasoningEffort" class="model-form-input">
                        <option v-for="opt in REASONING_OPTIONS" :key="opt.value" :value="opt.value">
                          {{ opt.label }}
                        </option>
                      </select>
                    </label>
                    <label class="model-form-field">
                      <span>超时（秒）</span>
                      <input v-model.number="newProfile.timeoutSeconds" type="number" min="5" max="600" class="model-form-input" />
                    </label>
                  </div>
                </template>

                <div class="row" style="flex-wrap: wrap">
                  <button type="submit" class="primary" :disabled="creatingProfile">
                    {{ creatingProfile ? "保存中..." : "保存并立即切换" }}
                  </button>
                  <button type="button" class="outline" :disabled="creatingProfile" @click="submitNewProfile(false)">
                    仅保存备用
                  </button>
                  <button type="button" class="ghost" @click="showAddPanel = false">取消</button>
                </div>
              </form>

              <div class="model-profile-grid">
                <div
                  v-for="p in textProfiles"
                  :key="p.id"
                  class="model-profile-card"
                  :class="{ active: p.active && p.configured, disabled: !p.configured && editingProfileId !== p.id }"
                >
                  <div class="row" style="margin-bottom: 8px; flex-wrap: wrap">
                    <strong style="font-size: 14.5px">{{ p.label }}</strong>
                    <span v-if="p.isCustom" class="total-pill">自定义</span>
                    <i class="spacer" />
                    <em v-if="p.active && p.configured" class="status-badge">当前使用</em>
                    <em v-else class="status-badge" :class="{ warn: !p.configured }">
                      {{ p.configured ? "已就绪" : "待填 Key" }}
                    </em>
                  </div>

                  <div class="model-profile-meta">
                    <div>
                      模型：<code>{{ p.modelValue || (p.id === "deepseek" ? "deepseek-flash" : "gpt-5-mini") }}</code>
                      <span style="color: var(--muted)"> · {{ p.baseUrl }}</span>
                    </div>
                    <div v-if="p.hasApiKey">
                      API Key：<code>{{ p.apiKeyMasked }}</code>
                      <span style="color: var(--muted)"> · JSON: {{ p.jsonMode }}</span>
                    </div>
                    <div v-else style="color: var(--muted)">
                      已预填端点、模型名与兼容参数，直接粘贴 API Key 即可启用
                    </div>
                  </div>

                  <!-- 未配置密钥时：直接内联一行输入 API Key，免点开复杂表单 -->
                  <div v-if="!p.configured && editingProfileId !== p.id" class="model-quick-key-box">
                    <input
                      v-model="quickKeys[p.id]"
                      type="password"
                      autocomplete="off"
                      class="model-form-input"
                      :placeholder="`粘贴 ${p.label} API Key...`"
                      @keyup.enter="saveQuickKey(p, true)"
                    />
                    <div class="row" style="flex-wrap: wrap">
                      <button
                        type="button"
                        class="primary"
                        :disabled="!(quickKeys[p.id] || '').trim() || savingProfileId === p.id"
                        @click="saveQuickKey(p, true)"
                      >
                        {{ savingProfileId === p.id ? "保存中..." : "保存并切换" }}
                      </button>
                      <button
                        type="button"
                        class="outline"
                        :disabled="!(quickKeys[p.id] || '').trim() || savingProfileId === p.id"
                        @click="saveQuickKey(p, false)"
                      >
                        仅保存
                      </button>
                      <i class="spacer" />
                      <button type="button" class="model-adv-toggle" @click="openProfileEditor(p, true)">
                        修改端点/模型
                      </button>
                    </div>
                  </div>

                  <!-- DeepSeek 思考策略快捷选择 -->
                  <div v-if="p.supportsReasoningEffort && p.configured && editingProfileId !== p.id" class="model-effort-box">
                    <label class="model-effort-label">
                      <span>思考模式策略</span>
                      <select
                        v-model="effortDrafts[p.id]"
                        class="model-effort-select"
                        :disabled="switchingProfileId === p.id"
                        @change="handleEffortChange(p)"
                      >
                        <option v-for="opt in REASONING_OPTIONS" :key="opt.value" :value="opt.value">
                          {{ opt.label }}
                        </option>
                      </select>
                    </label>
                    <small style="display: block; margin-top: 4px; color: var(--muted); font-size: 12px">
                      {{ getEffortHint(effortDrafts[p.id]) }}
                    </small>
                  </div>

                  <!-- 编辑表单：默认只展示常用项，高级参数按需展开 -->
                  <form
                    v-if="editingProfileId === p.id && profileDraft"
                    class="model-config-form"
                    @submit.prevent="saveProfileConfig(p, false)"
                  >
                    <label v-if="p.isCustom" class="model-form-field">
                      <span>渠道名称</span>
                      <input v-model="profileDraft.label" type="text" class="model-form-input" required />
                    </label>
                    <label class="model-form-field">
                      <span>API Key（只写不回显明文）</span>
                      <input
                        v-model="profileDraft.apiKey"
                        type="password"
                        autocomplete="off"
                        class="model-form-input"
                        :placeholder="p.hasApiKey ? `当前 ${p.apiKeyMasked}（留空保持不变）` : '粘贴 API Key'"
                      />
                    </label>
                    <label class="model-form-field">
                      <span>模型名</span>
                      <input v-model="profileDraft.model" type="text" class="model-form-input" required />
                    </label>
                    <label v-if="p.supportsReasoningEffort" class="model-form-field">
                      <span>思考模式策略</span>
                      <select v-model="profileDraft.reasoningEffort" class="model-form-input">
                        <option v-for="opt in REASONING_OPTIONS" :key="opt.value" :value="opt.value">
                          {{ opt.label }}
                        </option>
                      </select>
                      <small style="color: var(--muted)">{{ getEffortHint(profileDraft.reasoningEffort) }}</small>
                    </label>

                    <button
                      type="button"
                      class="model-adv-toggle"
                      @click="profileDraft.showAdvanced = !profileDraft.showAdvanced"
                    >
                      {{ profileDraft.showAdvanced ? "收起高级参数" : `高级参数（${profileDraft.baseUrl} · ${profileDraft.jsonMode} · ${profileDraft.timeoutSeconds}s）` }}
                    </button>

                    <template v-if="profileDraft.showAdvanced">
                      <label class="model-form-field">
                        <span>端点 Base URL</span>
                        <input v-model="profileDraft.baseUrl" type="text" class="model-form-input" required />
                      </label>
                      <div class="model-form-row">
                        <label class="model-form-field">
                          <span>JSON 输出模式</span>
                          <select v-model="profileDraft.jsonMode" class="model-form-input">
                            <option value="json_schema">json_schema（严格）</option>
                            <option value="json_object">json_object（兼容）</option>
                          </select>
                        </label>
                        <label class="model-form-field">
                          <span>超时（秒）</span>
                          <input v-model.number="profileDraft.timeoutSeconds" type="number" min="5" max="600" class="model-form-input" />
                        </label>
                      </div>
                    </template>

                    <div class="row" style="margin-top: 2px; flex-wrap: wrap">
                      <button type="submit" class="primary" :disabled="savingProfileId === p.id">
                        {{ savingProfileId === p.id ? "保存中..." : "保存修改" }}
                      </button>
                      <button type="button" class="ghost" @click="openProfileEditor(p)">取消</button>
                      <i class="spacer" />
                      <button
                        v-if="!p.isCustom && p.hasOverride"
                        type="button"
                        class="outline"
                        :disabled="savingProfileId === p.id"
                        @click="resetProfileConfig(p)"
                      >
                        恢复 .env 默认
                      </button>
                      <button
                        v-if="p.isCustom"
                        type="button"
                        class="outline"
                        style="color: var(--err)"
                        :disabled="savingProfileId === p.id"
                        @click="deleteProfile(p)"
                      >
                        删除渠道
                      </button>
                    </div>
                  </form>

                  <p
                    v-if="profileTests[p.id]"
                    style="margin: 8px 0 0; font-size: 12.5px"
                    :style="{ color: profileTests[p.id].ok ? 'var(--green)' : 'var(--err)' }"
                  >
                    {{ profileTests[p.id].message }}（{{ fmtTime(profileTests[p.id].testedAt) }}）
                  </p>

                  <!-- 已配置好的卡片底部操作栏 -->
                  <div v-if="p.configured && editingProfileId !== p.id" class="row" style="margin-top: 10px; flex-wrap: wrap">
                    <button
                      type="button"
                      :class="p.active ? 'ghost' : 'primary'"
                      :disabled="p.active || switchingProfileId !== null"
                      @click="activateProfile(p)"
                    >
                      {{
                        p.active
                          ? "当前使用中"
                          : switchingProfileId === p.id
                            ? "切换中..."
                            : "切换使用"
                      }}
                    </button>
                    <button
                      type="button"
                      class="outline"
                      :disabled="testingProfileId !== null"
                      @click="runProfileTest(p)"
                    >
                      {{ testingProfileId === p.id ? "测试中..." : "测试连接" }}
                    </button>
                    <i class="spacer" />
                    <button type="button" class="ghost" @click="openProfileEditor(p, false)">
                      <AppIcon name="edit" />
                      <span>编辑</span>
                    </button>
                  </div>
                </div>
              </div>
            </div>

            <div class="diag-grid">
              <div class="diag-card">
                <div class="row" style="margin-bottom: 10px; flex-wrap: wrap">
                  <AppIcon name="img" />
                  <strong style="font-size: 15px">AI 生图通道（独立配置）</strong>
                  <span v-if="statusData.ai.image?.hasOverride" class="total-pill">已自定义</span>
                  <i class="spacer" />
                  <em class="status-badge" :class="{ warn: !statusData.ai.imageConfigured }">
                    {{ statusData.ai.imageConfigured ? "已就绪" : "待配置" }}
                  </em>
                </div>
                <div style="font-size: 13px; color: var(--ink-2); margin-bottom: 10px">
                  <div>生图模型：<code>{{ statusData.ai.image?.model || statusData.ai.imageModel || "未配置" }}</code></div>
                  <div>编排模型：<code>{{ statusData.ai.image?.orchestratorModel || "未配置" }}</code></div>
                  <div v-if="statusData.ai.image?.baseUrl">
                    端点：<code>{{ statusData.ai.image.baseUrl }}</code>
                  </div>
                  <div>
                    API Key：
                    <code v-if="statusData.ai.image?.hasApiKey">{{ statusData.ai.image.apiKeyMasked }}</code>
                    <span v-else style="color: var(--muted)">未配置</span>
                    <small v-if="statusData.ai.image?.hasApiKey && !statusData.ai.image?.hasCustomApiKey" style="color: var(--muted)">
                      （自动复用 OpenAI 渠道）
                    </small>
                  </div>
                </div>

                <form v-if="editingImageConfig" class="model-config-form" @submit.prevent="saveImageConfig">
                  <label class="model-form-field">
                    <span>生图模型（AI_IMAGE_MODEL）</span>
                    <input v-model="imageDraft.imageModel" type="text" class="model-form-input" placeholder="gpt-image-2.6-sunburst" required />
                  </label>
                  <label class="model-form-field">
                    <span>编排模型（留空默认复用 OpenAI 渠道模型）</span>
                    <input v-model="imageDraft.orchestratorModel" type="text" class="model-form-input" placeholder="留空则继承 OpenAI 文本模型" />
                  </label>
                  <label class="model-form-field">
                    <span>生图端点 Base URL（留空默认复用 OpenAI 渠道端点）</span>
                    <input v-model="imageDraft.baseUrl" type="text" class="model-form-input" placeholder="留空则继承 OpenAI Base URL" />
                  </label>
                  <label class="model-form-field">
                    <span>独立生图 API Key（留空保持当前 / 复用 OpenAI 渠道）</span>
                    <input
                      v-model="imageDraft.apiKey"
                      type="password"
                      autocomplete="off"
                      class="model-form-input"
                      :placeholder="
                        statusData.ai.image?.hasCustomApiKey
                          ? `当前独立密钥 ${statusData.ai.image.apiKeyMasked}（留空保持不变）`
                          : '留空则复用 OpenAI 渠道密钥'
                      "
                    />
                  </label>
                  <div class="model-form-row">
                    <label class="model-form-field">
                      <span>画质（quality）</span>
                      <select v-model="imageDraft.quality" class="model-form-input">
                        <option value="high">high</option>
                        <option value="medium">medium</option>
                        <option value="low">low</option>
                        <option value="auto">auto</option>
                      </select>
                    </label>
                    <label class="model-form-field">
                      <span>参考图保真度</span>
                      <select v-model="imageDraft.inputFidelity" class="model-form-input">
                        <option value="high">high</option>
                        <option value="low">low</option>
                      </select>
                    </label>
                  </div>
                  <div class="row" style="margin-top: 2px; flex-wrap: wrap">
                    <button type="submit" class="primary" :disabled="savingImageConfig">
                      {{ savingImageConfig ? "保存中..." : "保存生图配置" }}
                    </button>
                    <button type="button" class="ghost" @click="openImageConfigEditor">取消</button>
                    <i class="spacer" />
                    <button
                      v-if="statusData.ai.image?.hasOverride"
                      type="button"
                      class="outline"
                      :disabled="savingImageConfig"
                      @click="resetImageConfig"
                    >
                      恢复默认
                    </button>
                  </div>
                </form>

                <template v-else>
                  <small style="color: var(--muted); display: block; margin-bottom: 10px">
                    生图与文本模型已解耦，任意切换文本模型都不会影响一键生图。
                  </small>
                  <div class="row">
                    <button type="button" class="outline" @click="openImageConfigEditor">
                      <AppIcon name="edit" />
                      <span>编辑生图配置</span>
                    </button>
                  </div>
                </template>
              </div>

              <div class="diag-card">
                <div class="row" style="margin-bottom: 10px">
                  <AppIcon name="wx" />
                  <strong style="font-size: 15px">微信公众号</strong>
                  <span v-if="statusData.wechat.hasOverride" class="model-tag">后台配置</span>
                  <i class="spacer" />
                  <em class="status-badge" :class="{ warn: !statusData.wechat.configured || (wxTest && !wxTest.ok) }">
                    {{ wxTest ? (wxTest.ok ? "连接正常" : "连接异常") : statusData.wechat.configured ? "已配置" : "待配置" }}
                  </em>
                </div>
                <div style="font-size: 13px; color: var(--ink-2); margin-bottom: 10px">
                  <div>公众号：{{ statusData.wechat.accountName }}</div>
                  <div>默认作者：{{ statusData.wechat.defaultAuthor }}</div>
                  <div>
                    AppID：<code>{{ statusData.wechat.appId || "未配置" }}</code>
                  </div>
                  <div>
                    AppSecret：
                    <code v-if="statusData.wechat.appSecretMasked">{{ statusData.wechat.appSecretMasked }}</code>
                    <span v-else style="color: var(--muted)">未配置</span>
                  </div>
                  <div>最近测试：{{ fmtTime(wxTest?.testedAt) }}</div>
                </div>
                <p
                  v-if="wxTest"
                  style="margin: 0 0 10px; font-size: 12.5px"
                  :style="{ color: wxTest.ok ? 'var(--green)' : 'var(--err)' }"
                >
                  {{ wxTest.message }}
                </p>

                <form v-if="editingWechatConfig" class="model-edit-form" @submit.prevent="saveWechatConfig">
                  <label class="model-form-field">
                    <span>公众号 AppID</span>
                    <input
                      v-model="wechatDraft.appId"
                      type="text"
                      autocomplete="off"
                      class="model-form-input"
                      placeholder="wx1234567890abcdef"
                    />
                  </label>
                  <label class="model-form-field">
                    <span>公众号 AppSecret（留空保持当前密钥不变）</span>
                    <input
                      v-model="wechatDraft.appSecret"
                      type="password"
                      autocomplete="off"
                      class="model-form-input"
                      :placeholder="
                        statusData.wechat.appSecretMasked
                          ? `当前已保存 ${statusData.wechat.appSecretMasked}（留空保持不变）`
                          : '粘贴公众号开发者密码 AppSecret'
                      "
                    />
                  </label>
                  <div class="model-form-row">
                    <label class="model-form-field">
                      <span>公众号名称（展示备注）</span>
                      <input
                        v-model="wechatDraft.accountName"
                        type="text"
                        class="model-form-input"
                        placeholder="HIT 扫地僧"
                      />
                    </label>
                    <label class="model-form-field">
                      <span>新建稿件默认作者</span>
                      <input
                        v-model="wechatDraft.defaultAuthor"
                        type="text"
                        class="model-form-input"
                        placeholder="HIT 扫地僧"
                      />
                    </label>
                  </div>
                  <div class="row" style="margin-top: 2px; flex-wrap: wrap">
                    <button type="submit" class="primary" :disabled="savingWechatConfig">
                      {{ savingWechatConfig ? "保存中..." : "保存公众号配置" }}
                    </button>
                    <button type="button" class="ghost" @click="openWechatConfigEditor">取消</button>
                    <i class="spacer" />
                    <button
                      v-if="statusData.wechat.hasOverride"
                      type="button"
                      class="outline"
                      :disabled="savingWechatConfig"
                      @click="resetWechatConfig"
                    >
                      恢复默认
                    </button>
                  </div>
                </form>

                <div v-else class="row" style="flex-wrap: wrap; gap: 8px">
                  <button type="button" class="outline" @click="openWechatConfigEditor">
                    <AppIcon name="edit" />
                    <span>编辑公众号配置</span>
                  </button>
                  <button type="button" class="outline" :disabled="testingWx" @click="runWechatTest">
                    {{ testingWx ? "测试中..." : "测试微信连接" }}
                  </button>
                  <small style="color: var(--muted)">仅测 Token 与白名单，不建草稿</small>
                </div>
              </div>
            </div>

            <div class="diag-card" style="margin-bottom: 14px">
              <div class="row">
                <AppIcon name="ip" />
                <strong style="font-size: 15px">IP 素材白名单就绪状态</strong>
                <i class="spacer" />
                <small style="color: var(--muted)">来源：assets/ip/</small>
              </div>
              <div class="ip-grid">
                <div v-for="asset in statusData.ipAssets" :key="asset.id" class="ip-card">
                  <img v-if="asset.ready" :src="`/api/assets/ip/${asset.id}`" :alt="asset.label" />
                  <div class="row">
                    <strong>{{ asset.label }}</strong>
                    <i class="spacer" />
                    <span :style="{ color: asset.ready ? 'var(--green)' : 'var(--err)', fontSize: '12.5px' }">
                      {{ asset.ready ? "已就绪" : "缺失" }}
                    </span>
                  </div>
                  <small style="color: var(--muted)">{{ asset.filename }}</small>
                </div>
              </div>
            </div>

            <div class="diag-card">
              <div class="row" style="margin-bottom: 8px">
                <AppIcon name="time" />
                <strong style="font-size: 15px">近期任务（脱敏）</strong>
                <i class="spacer" />
                <small style="color: var(--muted)">不含正文全文与凭据</small>
              </div>
              <div v-if="!jobs.length" style="color: var(--muted); font-size: 13px">暂无后台任务记录。</div>
              <div
                v-for="j in jobs"
                :key="String(j.id)"
                class="row"
                style="padding: 8px 0; border-top: 1px solid var(--line); font-size: 13px; flex-wrap: wrap"
              >
                <strong>{{ j.article_title || j.article_id }}</strong>
                <span style="color: var(--muted)">{{ j.job_type }}</span>
                <span class="status-badge" :class="{ warn: j.status === 'partial_failed' }">{{ j.status }}</span>
                <i class="spacer" />
                <small style="color: var(--muted)">{{ j.error_message || "正常" }}</small>
              </div>
            </div>
          </template>
        </template>
      </section>
    </div>
  </div>
</template>
