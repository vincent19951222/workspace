import type {
  AdminAiStatusSummary,
  AdminPromptHistoryItem,
  AdminPromptListResponse,
  AdminPromptMutationResponse,
  AdminStatusResponse,
  AdminTestResponse,
  ArticleDetail,
  ArticleDiffResponse,
  ArticleSummary,
  AuthState,
  CardImageGeneration,
  CardSuggestionResponse,
  ImageLanguage,
  JobStatusResponse,
  OriginalImageEnPolicy,
  OriginalImageResolutionResponse,
  OriginalImageSourceLanguage,
  PreflightResponse,
  PrepareSplitPromptsResponse,
  PreviewResponse,
  PushRecord,
  RawInputResponse,
  ReasoningEffortMode,
  RecoveryResponse,
  SplitBatchGenerateResponse,
  SplitImageLanguage,
  TranslateBlocksResponse,
  UploadedAsset,
} from "@/types/workbench";

export class ApiError extends Error {
  status: number;
  code: string;
  detail: Record<string, unknown>;

  constructor(status: number, code: string, message: string, detail: Record<string, unknown> = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    credentials: "include",
    ...init,
    headers: {
      ...(init.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      ...(init.headers || {}),
    },
  });
  if (!res.ok) {
    let payload: Record<string, unknown> = {};
    try {
      const parsed = await res.json();
      payload = (parsed.detail && typeof parsed.detail === "object" ? parsed.detail : parsed) as Record<
        string,
        unknown
      >;
    } catch {
      payload = { message: res.statusText };
    }
    throw new ApiError(
      res.status,
      String(payload.code || "HTTP_ERROR"),
      String(payload.message || `请求失败 (${res.status})`),
      payload,
    );
  }
  return (await res.json()) as T;
}

export const api = {
  authMe: () => request<AuthState>("/api/auth/me"),
  teamLogin: (passcode: string) =>
    request<{ ok: boolean }>("/api/auth/login", { method: "POST", body: JSON.stringify({ passcode }) }),
  adminLogin: (passcode: string) =>
    request<{ ok: boolean }>("/api/auth/admin/login", { method: "POST", body: JSON.stringify({ passcode }) }),

  getHl7Sample: () => request<{ filename: string; text: string }>("/api/samples/hl7"),

  listArticles: (q = "") =>
    request<{ items: ArticleSummary[] }>(`/api/articles${q ? `?q=${encodeURIComponent(q)}` : ""}`),
  createArticleText: (text: string, filename = "", sourceType: "text" | "md" = "md") =>
    request<ArticleDetail>("/api/articles", {
      method: "POST",
      body: JSON.stringify({ text, filename, sourceType }),
    }),
  importArticleFile: (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return request<ArticleDetail>("/api/articles/import", { method: "POST", body: fd });
  },
  getArticle: (id: string) => request<ArticleDetail>(`/api/articles/${id}`),
  updateArticle: (id: string, body: Record<string, unknown>) =>
    request<ArticleDetail>(`/api/articles/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteArticle: (id: string) =>
    request<{ ok: boolean; deletedId: string; title: string }>(`/api/articles/${id}`, { method: "DELETE" }),

  getPreview: (id: string) => request<PreviewResponse>(`/api/articles/${id}/preview`),
  runPreflight: (id: string) =>
    request<PreflightResponse>(`/api/articles/${id}/preflight`, { method: "POST" }),

  getRawInput: (id: string) => request<RawInputResponse>(`/api/articles/${id}/raw-input`),
  getRecovery: (id: string) => request<RecoveryResponse>(`/api/articles/${id}/recovery`),
  getDiff: (id: string) => request<ArticleDiffResponse>(`/api/articles/${id}/diff`),
  createSnapshot: (id: string, revision: number, reason = "手动记录恢复点") =>
    request<{ snapshotId: string | null; snapshotCount: number }>(`/api/articles/${id}/snapshots`, {
      method: "POST",
      body: JSON.stringify({ revision, reason }),
    }),
  restoreArticle: (
    id: string,
    revision: number,
    targetType: "raw_input" | "snapshot",
    snapshotId?: string,
  ) =>
    request<ArticleDetail>(`/api/articles/${id}/restore`, {
      method: "POST",
      body: JSON.stringify({ revision, targetType, snapshotId }),
    }),

  createGroup: (
    articleId: string,
    body: { revision: number; pairIds: string[]; cardType: string; note: string },
  ) =>
    request<{ groupId: string; cardIds: string[]; article: ArticleDetail }>(
      `/api/articles/${articleId}/groups`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  restoreGroup: (groupId: string, revision: number) =>
    request<ArticleDetail>(`/api/groups/${groupId}/restore`, {
      method: "POST",
      body: JSON.stringify({ revision }),
    }),

  updateCard: (cardId: string, body: Record<string, unknown>) =>
    request<ArticleDetail>(`/api/cards/${cardId}`, { method: "PATCH", body: JSON.stringify(body) }),
  suggestCard: (
    cardId: string,
    feedback: string,
    opts?: { imageLanguage?: SplitImageLanguage; sharedPlanVersion?: number; planVersion?: number },
  ) =>
    request<CardSuggestionResponse>(`/api/cards/${cardId}/suggest`, {
      method: "POST",
      body: JSON.stringify({
        feedback,
        ...(opts?.imageLanguage ? { imageLanguage: opts.imageLanguage } : {}),
        ...(opts?.sharedPlanVersion !== undefined ? { sharedPlanVersion: opts.sharedPlanVersion } : {}),
        ...(opts?.planVersion !== undefined ? { planVersion: opts.planVersion } : {}),
      }),
    }),
  prepareSplitPrompts: (articleId: string, revision: number, cardIds: string[]) =>
    request<PrepareSplitPromptsResponse>(`/api/articles/${articleId}/prepare-split-prompts`, {
      method: "POST",
      body: JSON.stringify({ revision, cardIds }),
    }),
  batchGenerateImages: (
    articleId: string,
    body: {
      revision: number;
      operationId: string;
      imageLanguage: SplitImageLanguage;
      cardIds: string[];
    },
  ) =>
    request<SplitBatchGenerateResponse>(`/api/articles/${articleId}/batch-generate-images`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  translateBlocks: (articleId: string, revision: number, blockIds: string[]) =>
    request<TranslateBlocksResponse>(`/api/articles/${articleId}/translate-blocks`, {
      method: "POST",
      body: JSON.stringify({ revision, blockIds }),
    }),
  resolveOriginalImageEn: (
    articleId: string,
    body: {
      revision: number;
      nodeId: string;
      enPolicy: OriginalImageEnPolicy;
      enSteps?: string;
      captionEn?: string;
      sourceLanguage?: OriginalImageSourceLanguage;
      confirmNeutral?: boolean;
      file?: File;
    },
  ) => {
    const fd = new FormData();
    fd.append("revision", String(body.revision));
    fd.append("nodeId", body.nodeId);
    fd.append("enPolicy", body.enPolicy);
    if (body.enSteps !== undefined) fd.append("enSteps", body.enSteps);
    if (body.captionEn !== undefined) fd.append("captionEn", body.captionEn);
    if (body.sourceLanguage !== undefined) fd.append("sourceLanguage", body.sourceLanguage);
    if (body.confirmNeutral !== undefined) fd.append("confirmNeutral", body.confirmNeutral ? "true" : "false");
    if (body.file) fd.append("file", body.file);
    return request<OriginalImageResolutionResponse>(`/api/articles/${articleId}/original-image/en-resolution`, {
      method: "POST",
      body: fd,
    });
  },
  uploadCardAsset: (cardId: string, file: File, imageLanguage?: ImageLanguage) => {
    const fd = new FormData();
    fd.append("file", file);
    if (imageLanguage) {
      fd.append("imageLanguage", imageLanguage);
    }
    return request<UploadedAsset>(`/api/cards/${cardId}/assets`, { method: "POST", body: fd });
  },
  generateCardImage: (cardId: string, prompt?: string, imageLanguage?: ImageLanguage) =>
    request<CardImageGeneration>(`/api/cards/${cardId}/generate-image`, {
      method: "POST",
      body: JSON.stringify({
        ...(prompt !== undefined ? { prompt } : {}),
        ...(imageLanguage !== undefined ? { imageLanguage } : {}),
      }),
    }),
  generateArticleImages: (articleId: string, imageLanguage?: ImageLanguage) =>
    request<{ items: CardImageGeneration[]; startedCount: number; skippedCount: number }>(
      `/api/articles/${articleId}/generate-images`,
      {
        method: "POST",
        body: JSON.stringify(imageLanguage !== undefined ? { imageLanguage } : {}),
      },
    ),
  listArticleImageGenerations: (articleId: string) =>
    request<{ items: CardImageGeneration[] }>(`/api/articles/${articleId}/image-generations`),
  getImageGeneration: (generationId: string) =>
    request<CardImageGeneration>(`/api/image-generations/${generationId}`),
  uploadOriginalImage: (
    articleId: string,
    nodeId: string,
    revision: number,
    file: File,
    imageLanguage: ImageLanguage = "zh",
  ) => {
    const fd = new FormData();
    fd.append("revision", String(revision));
    fd.append("imageLanguage", imageLanguage);
    fd.append("file", file);
    return request<{ asset: UploadedAsset; article: ArticleDetail }>(
      `/api/articles/${articleId}/original-images/${nodeId}/upload`,
      { method: "POST", body: fd },
    );
  },
  updateOriginalImagePolicy: (
    articleId: string,
    nodeId: string,
    body: {
      revision: number;
      enPolicy: OriginalImageEnPolicy;
      enSteps?: string;
      captionEn?: string;
    },
  ) =>
    request<ArticleDetail>(`/api/articles/${articleId}/original-images/${nodeId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  startAutoLayout: (articleId: string) =>
    request<JobStatusResponse>(`/api/articles/${articleId}/auto-layout`, { method: "POST" }),
  getJob: (jobId: string) => request<JobStatusResponse>(`/api/jobs/${jobId}`),
  retryJob: (jobId: string, targetType?: "chunk" | "card", targetId?: string) =>
    request<JobStatusResponse>(`/api/jobs/${jobId}/retry`, {
      method: "POST",
      body: JSON.stringify({ targetType: targetType || null, targetId: targetId || null }),
    }),

  createWechatDraft: (articleId: string, revision: number, operationId: string) =>
    request<PushRecord>(`/api/articles/${articleId}/drafts`, {
      method: "POST",
      body: JSON.stringify({ revision, operationId }),
    }),
  listArticlePushes: (articleId: string) =>
    request<{ items: PushRecord[] }>(`/api/articles/${articleId}/pushes`),
  getPush: (pushId: string) => request<PushRecord>(`/api/pushes/${pushId}`),
  recheckPushReadback: (pushId: string) =>
    request<PushRecord>(`/api/pushes/${pushId}/readback`, { method: "POST" }),
  resolveUnknownPush: (pushId: string) =>
    request<PushRecord>(`/api/pushes/${pushId}/resolve-unknown`, { method: "POST" }),

  adminStatus: () => request<AdminStatusResponse>("/api/admin/status"),
  adminJobs: () => request<{ items: Record<string, unknown>[] }>("/api/admin/jobs"),
  adminUpdateAiModel: (profileId: string, reasoningEffort?: ReasoningEffortMode) =>
    request<{ ai: AdminAiStatusSummary }>("/api/admin/ai-model", {
      method: "PUT",
      body: JSON.stringify(
        reasoningEffort !== undefined ? { profileId, reasoningEffort } : { profileId },
      ),
    }),
  adminCreateAiProfile: (body: {
    label: string;
    provider: "openai-responses" | "deepseek-responses";
    baseUrl: string;
    model: string;
    apiKey: string;
    jsonMode?: "json_schema" | "json_object";
    reasoningEffort?: ReasoningEffortMode;
    timeoutSeconds?: number;
    activate?: boolean;
  }) =>
    request<{ createdId: string; ai: AdminAiStatusSummary }>("/api/admin/ai-profiles", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  adminUpdateAiProfile: (
    profileId: string,
    body: {
      label?: string;
      baseUrl?: string;
      model?: string;
      apiKey?: string;
      clearApiKey?: boolean;
      jsonMode?: "json_schema" | "json_object";
      reasoningEffort?: ReasoningEffortMode;
      timeoutSeconds?: number;
      activate?: boolean;
    },
  ) =>
    request<{ ai: AdminAiStatusSummary }>(`/api/admin/ai-profiles/${encodeURIComponent(profileId)}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  adminDeleteAiProfile: (profileId: string) =>
    request<{ ai: AdminAiStatusSummary }>(`/api/admin/ai-profiles/${encodeURIComponent(profileId)}`, {
      method: "DELETE",
    }),
  adminResetAiProfile: (profileId: string) =>
    request<{ ai: AdminAiStatusSummary }>(`/api/admin/ai-profiles/${encodeURIComponent(profileId)}/reset`, {
      method: "POST",
    }),
  adminUpdateAiImageConfig: (body: {
    baseUrl?: string;
    orchestratorModel?: string;
    imageModel?: string;
    apiKey?: string;
    clearApiKey?: boolean;
    quality?: "high" | "medium" | "low" | "auto";
    inputFidelity?: "high" | "low";
    timeoutSeconds?: number;
  }) =>
    request<{ ai: AdminAiStatusSummary }>("/api/admin/ai-image-config", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  adminResetAiImageConfig: () =>
    request<{ ai: AdminAiStatusSummary }>("/api/admin/ai-image-config/reset", {
      method: "POST",
    }),
  adminUpdateWechatConfig: (body: {
    accountName?: string;
    defaultAuthor?: string;
    appId?: string;
    appSecret?: string;
    clearAppSecret?: boolean;
  }) =>
    request<{ wechat: AdminStatusResponse["wechat"] }>("/api/admin/wechat-config", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  adminResetWechatConfig: () =>
    request<{ wechat: AdminStatusResponse["wechat"] }>("/api/admin/wechat-config/reset", {
      method: "POST",
    }),
  adminTest: (target: "ai" | "wechat", profileId?: string) =>
    request<AdminTestResponse>("/api/admin/test", {
      method: "POST",
      body: JSON.stringify(profileId ? { target, profileId } : { target }),
    }),
  adminListPrompts: () => request<AdminPromptListResponse>("/api/admin/prompts"),
  adminUpdatePrompt: (promptKey: string, content: string, note = "") =>
    request<AdminPromptMutationResponse>(`/api/admin/prompts/${encodeURIComponent(promptKey)}`, {
      method: "PUT",
      body: JSON.stringify({ content, note }),
    }),
  adminResetPrompt: (promptKey: string) =>
    request<AdminPromptMutationResponse>(`/api/admin/prompts/${encodeURIComponent(promptKey)}/reset`, {
      method: "POST",
    }),
  adminPromptHistory: (promptKey: string) =>
    request<{ promptKey: string; items: AdminPromptHistoryItem[] }>(
      `/api/admin/prompts/${encodeURIComponent(promptKey)}/history`,
    ),
  adminRollbackPrompt: (promptKey: string, historyId: string) =>
    request<AdminPromptMutationResponse>(`/api/admin/prompts/${encodeURIComponent(promptKey)}/rollback`, {
      method: "POST",
      body: JSON.stringify({ historyId }),
    }),
};
