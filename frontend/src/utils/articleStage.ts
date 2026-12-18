import type { ArticleSummary } from "@/types/workbench";

export type StageKey =
  | "wechat_check"
  | "layout_locked"
  | "review"
  | "failed"
  | "stale"
  | "generating"
  | "layout_stage2"
  | "raw"
  | "missing"
  | "ready";

export type StageTone = "done" | "warn" | "err" | "running" | "neutral";

export interface StageInput {
  hasLayout: boolean;
  coverReady: number;
  bodyReady: number;
  bodyTotal: number;
  pendingAdoptCount: number;
  generatingCount: number;
  failedCount: number;
  staleCount: number;
  missingCardCount: number;
  missingOriginalCount: number;
  activeJobStatus: string | null;
  activeJobStage: string | null;
  activeJobLocked: boolean;
  latestPushStatus: string | null;
  lastVerifiedPushAt: string | null;
  aiConfigured?: boolean;
}

export interface DerivedArticleStage {
  key: StageKey;
  tone: StageTone;
  statusText: string;
  secondaryText: string;
  statusTooltip: string;
  homeActionLabel: string;
  workbenchActionLabel: string;
  routeAction?: "review" | "fix-card" | "preflight";
  isVerifiedPush: boolean;
  lastVerifiedPushAt: string | null;
}

export function isWechatCheckStatus(status: string | null | undefined): boolean {
  return status === "unknown" || status === "created_pending_readback" || status === "created_readback_failed";
}

export function formatFullPushTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "";
  const month = dt.getMonth() + 1;
  const day = dt.getDate();
  const hh = String(dt.getHours()).padStart(2, "0");
  const mm = String(dt.getMinutes()).padStart(2, "0");
  return `${month}月${day}日 ${hh}:${mm}`;
}

export function deriveArticleStage(input: StageInput): DerivedArticleStage {
  const isVerifiedPush = input.latestPushStatus === "verified";
  const lastVerifiedPushAt = input.lastVerifiedPushAt;
  const withTip = (stage: Omit<DerivedArticleStage, "statusTooltip">, extraTip = ""): DerivedArticleStage => ({
    ...stage,
    statusTooltip: [stage.statusText, stage.secondaryText, extraTip].filter(Boolean).join(" · "),
  });

  // 1. 微信创建结果未知或待回读核对（最高优先级，防重复创建）
  if (isWechatCheckStatus(input.latestPushStatus)) {
    return withTip({
      key: "wechat_check",
      tone: input.latestPushStatus === "unknown" ? "err" : "warn",
      statusText: "微信草稿待核对",
      secondaryText: input.latestPushStatus === "unknown" ? "需先人工确认草稿箱" : "草稿已建，待重查回读",
      homeActionLabel: "核对草稿",
      workbenchActionLabel: "核对微信草稿",
      routeAction: "preflight",
      isVerifiedPush: false,
      lastVerifiedPushAt,
    });
  }

  // 2. 正文仍锁定（第一阶段排版中）
  if (input.activeJobLocked) {
    const runningText = input.activeJobStage === "plan" ? "正在规划配图" : "正在整理正文";
    return withTip({
      key: "layout_locked",
      tone: "running",
      statusText: runningText,
      secondaryText: "",
      homeActionLabel: "查看进度",
      workbenchActionLabel: "查看进度",
      isVerifiedPush,
      lastVerifiedPushAt,
    });
  }

  // 3. 有可审候选（其他图片仍在生成时也允许先审）
  if (input.pendingAdoptCount > 0) {
    const notes: string[] = [];
    if (input.generatingCount > 0) notes.push(`${input.generatingCount} 张生成中`);
    if (input.failedCount > 0) notes.push(`${input.failedCount} 张失败`);
    if (input.staleCount > 0) notes.push(`${input.staleCount} 张变更`);
    return withTip({
      key: "review",
      tone: "warn",
      statusText: `${input.pendingAdoptCount} 张新图待核对`,
      secondaryText: notes.join(" · "),
      homeActionLabel: "开始审图",
      workbenchActionLabel: `核对 ${input.pendingAdoptCount} 张配图`,
      routeAction: "review",
      isVerifiedPush,
      lastVerifiedPushAt,
    });
  }

  // 4. 无候选，但有失败 / 变更 / 生成中 / 缺图 / 尚未整理
  if (input.failedCount > 0) {
    const notes: string[] = [];
    if (input.generatingCount > 0) notes.push(`${input.generatingCount} 张生成中`);
    if (input.missingCardCount > 0) notes.push(`${input.missingCardCount} 张待制作`);
    return withTip({
      key: "failed",
      tone: "err",
      statusText: `${input.failedCount} 张图处理失败`,
      secondaryText: notes.join(" · "),
      homeActionLabel: "查看失败项",
      workbenchActionLabel: `处理 ${input.failedCount} 项失败`,
      routeAction: "fix-card",
      isVerifiedPush,
      lastVerifiedPushAt,
    });
  }

  if (input.staleCount > 0) {
    const notes: string[] = [];
    if (input.generatingCount > 0) notes.push(`${input.generatingCount} 张生成中`);
    return withTip({
      key: "stale",
      tone: "warn",
      statusText: `${input.staleCount} 张图设计已变更`,
      secondaryText: notes.join(" · "),
      homeActionLabel: "核对变更",
      workbenchActionLabel: `核对 ${input.staleCount} 张变更`,
      routeAction: "fix-card",
      isVerifiedPush,
      lastVerifiedPushAt,
    });
  }

  if (input.generatingCount > 0) {
    const notes: string[] = [];
    if (input.missingCardCount > 0) notes.push(`${input.missingCardCount} 张待制作`);
    return withTip({
      key: "generating",
      tone: "running",
      statusText: `正在生成 ${input.generatingCount} 张图`,
      secondaryText: notes.join(" · "),
      homeActionLabel: "查看进度",
      workbenchActionLabel: `生图中 (${input.generatingCount})`,
      isVerifiedPush,
      lastVerifiedPushAt,
    });
  }

  if (input.activeJobStatus === "queued" || input.activeJobStatus === "running") {
    return withTip({
      key: "layout_stage2",
      tone: "running",
      statusText: "正在生成配图方案",
      secondaryText: "正文已可编辑",
      homeActionLabel: "继续编辑",
      workbenchActionLabel: "查看方案进度",
      isVerifiedPush,
      lastVerifiedPushAt,
    });
  }

  if (!input.hasLayout && input.bodyTotal === 0 && input.coverReady === 0) {
    return withTip({
      key: "raw",
      tone: "neutral",
      statusText: "原稿已保存，待整理",
      secondaryText: "",
      homeActionLabel: "继续编辑",
      workbenchActionLabel: input.aiConfigured ? "AI 排版" : "处理配图",
      routeAction: undefined,
      isVerifiedPush,
      lastVerifiedPushAt,
    });
  }

  if (input.missingCardCount > 0 || input.missingOriginalCount > 0) {
    const hasMissingCards = input.missingCardCount > 0;
    const statusText = hasMissingCards
      ? `还有 ${input.missingCardCount} 张图待制作`
      : `还有 ${input.missingOriginalCount} 张原图待补传`;
    const secondaryText =
      hasMissingCards && input.missingOriginalCount > 0
        ? `另缺 ${input.missingOriginalCount} 张原图`
        : "";
    return withTip({
      key: "missing",
      tone: "warn",
      statusText,
      secondaryText,
      homeActionLabel: "处理配图",
      workbenchActionLabel: hasMissingCards ? `处理配图 (${input.missingCardCount})` : "检查缺图",
      routeAction: hasMissingCards ? "fix-card" : "preflight",
      isVerifiedPush,
      lastVerifiedPushAt,
    });
  }

  // 5. 配图全部确认，可送稿检查（状态胶囊纯文字不带日期，完整送稿时间放悬停提示）
  const fullPushTime = formatFullPushTime(lastVerifiedPushAt);
  if (isVerifiedPush) {
    return withTip(
      {
        key: "ready",
        tone: "done",
        statusText: "已送入草稿箱",
        secondaryText: "",
        homeActionLabel: "继续编辑",
        workbenchActionLabel: "检查并送入草稿箱",
        isVerifiedPush: true,
        lastVerifiedPushAt,
      },
      fullPushTime ? `最近送稿：${fullPushTime}` : "",
    );
  }

  return withTip(
    {
      key: "ready",
      tone: "done",
      statusText: "配图已齐，待送稿检查",
      secondaryText: "",
      homeActionLabel: "检查成稿",
      workbenchActionLabel: "检查并送入草稿箱",
      routeAction: "preflight",
      isVerifiedPush: false,
      lastVerifiedPushAt,
    },
    fullPushTime ? `上次送稿：${fullPushTime}` : "",
  );
}

export function deriveStageFromSummary(item: ArticleSummary): DerivedArticleStage {
  const missingCards =
    item.missingCardCount ??
    Math.max(0, (item.bodyTotal - item.bodyReady) + (1 - item.coverReady) - (item.pendingAdoptCount || 0));
  return deriveArticleStage({
    hasLayout: item.hasLayout ?? item.bodyTotal > 0,
    coverReady: item.coverReady,
    bodyReady: item.bodyReady,
    bodyTotal: item.bodyTotal,
    pendingAdoptCount: item.pendingAdoptCount ?? 0,
    generatingCount: item.generatingCount ?? 0,
    failedCount: item.failedCount ?? 0,
    staleCount: item.staleCount ?? 0,
    missingCardCount: missingCards,
    missingOriginalCount: item.missingOriginalCount ?? 0,
    activeJobStatus: item.activeJobStatus ?? null,
    activeJobStage: item.activeJobStage ?? null,
    activeJobLocked: item.activeJobLocked ?? false,
    latestPushStatus: item.latestPushStatus ?? null,
    lastVerifiedPushAt: item.lastVerifiedPushAt ?? null,
  });
}
