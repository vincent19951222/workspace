export type CardType =
  | "cover"
  | "info"
  | "comic"
  | "compare"
  | "flow"
  | "checklist"
  | "scene";

export type VisualMode = "inline" | "standalone";

export type CardState = "pending" | "adopted" | "stale" | "failed";

export type ReadingLayout = "paired" | "zh_then_en";

export type ImageLanguage = "bilingual" | "zh" | "en";

export type SplitImageLanguage = "zh" | "en";

export type OriginalImageEnPolicy = "pending" | "en_screenshot" | "neutral_reuse" | "en_steps";

export type OriginalImageSourceLanguage = "unknown" | "neutral" | "zh_ui";

export type ReasoningEffortMode = "auto" | "none" | "low" | "high" | "max";

export interface AuthState {
  requireTeamAuth: boolean;
  teamAuthenticated: boolean;
  adminConfigured: boolean;
  adminAuthenticated: boolean;
  defaultAuthor: string;
  aiConfigured?: boolean;
  aiTextProfileId?: string;
  aiTextProfileLabel?: string;
  aiTextModel?: string;
  aiImageConfigured?: boolean;
  aiImageModel?: string;
  wechatConfigured?: boolean;
}

export type CardProgressState =
  | "adopted"
  | "pending-adopt"
  | "prompt-queued"
  | "prompt-writing"
  | "generating"
  | "failed"
  | "stale"
  | "pending";

export interface ArticleSummary {
  id: string;
  slug: string;
  revision: number;
  title: string;
  titleEn: string;
  author: string;
  readingLayout?: ReadingLayout;
  status: string;
  coverUrl: string | null;
  coverReady: number;
  coverState?: CardProgressState;
  coverPendingAdopt?: number;
  bodyReady: number;
  bodyTotal: number;
  bodyPendingAdopt?: number;
  pendingAdoptCount?: number;
  generatingCount?: number;
  failedCount?: number;
  staleCount?: number;
  missingCardCount?: number;
  missingOriginalCount?: number;
  hasLayout?: boolean;
  activeJobStatus?: string | null;
  activeJobStage?: string | null;
  activeJobLocked?: boolean;
  latestPushStatus?: string | null;
  latestPushAt?: string | null;
  latestPushRevision?: number | null;
  lastVerifiedPushAt?: string | null;
  updatedAt: string;
}

export interface CardImageGeneration {
  id: string;
  articleId: string;
  cardId: string;
  imageLanguage?: ImageLanguage;
  sharedPlanVersion?: number;
  planVersion: number;
  status: "queued" | "running" | "completed" | "failed" | string;
  model: string;
  size: string;
  refIds: string[];
  assetId: string | null;
  asset: UploadedAsset | null;
  isPendingAdopt: boolean;
  revisedPrompt: string;
  errorCode: string;
  errorMessage: string;
  createdAt: string;
  updatedAt: string;
}

export interface CardVariantItem {
  cardId: string;
  imageLanguage: "zh" | "en";
  sharedPlanVersion: number;
  planVersion: number;
  copyItems: string[][];
  prompt: string;
  ratio: string;
  assetId: string | null;
  imageUrl: string | null;
  origImageUrl: string | null;
  state: CardState;
  updatedAt: string;
  latestGeneration?: CardImageGeneration | null;
}

export interface SplitPromptStatus {
  status: "ready" | "needs_repair" | "manual_conflict";
  needsRepair: boolean;
  manualConflict: boolean;
  reason: string;
  missingLanguages: SplitImageLanguage[];
}

export interface CardItem {
  id: string;
  articleId: string;
  groupId: string | null;
  isCover: boolean;
  cardNumber: number;
  cardType: CardType;
  visualMode?: VisualMode | null;
  name: string;
  summary: string;
  captionZh: string;
  captionEn: string;
  copyItems: string[][];
  factManifest?: Record<string, unknown>;
  refIds: string[];
  ratio: string;
  prompt: string;
  assetId: string | null;
  imageUrl: string | null;
  origImageUrl: string | null;
  state: CardState;
  sourceRevision: number;
  sharedPlanVersion?: number;
  planVersion: number;
  updatedAt: string;
  latestGeneration?: CardImageGeneration | null;
  variants?: {
    zh?: CardVariantItem;
    en?: CardVariantItem;
  };
  splitPromptStatus?: SplitPromptStatus | null;
}

export interface FigureGroup {
  id: string;
  articleId: string;
  sourcePairIds: string[];
  sourceNodes: Record<string, unknown>[];
  afterZh: string;
  afterEn: string;
  cardIds: string[];
  restored: boolean;
}

export interface PushRecord {
  id: string;
  operationId: string;
  articleId: string;
  articleRevision: number;
  stage: "upload_body_images" | "upload_cover" | "add_draft" | "readback" | "done" | string;
  status:
    | "running"
    | "verified"
    | "created_pending_readback"
    | "created_readback_failed"
    | "unknown"
    | "rejected"
    | "failed"
    | "resolved_manual"
    | string;
  wechatMediaId: string;
  readbackStatus: string;
  errorMessage: string;
  createdAt: string;
  updatedAt: string;
}

export interface ArticleDetail {
  id: string;
  slug: string;
  revision: number;
  title: string;
  titleEn: string;
  author: string;
  digest: string;
  readingLayout: ReadingLayout;
  document: Record<string, unknown>;
  coverCardId: string | null;
  status: string;
  createdAt: string;
  updatedAt: string;
  groups: FigureGroup[];
  cards: CardItem[];
  warnings: string[];
  missingImages: { nodeId: string; src: string; caption: string }[];
  snapshotCount: number;
  latestPush: PushRecord | null;
  activeJob: Record<string, unknown> | null;
  latestLayoutSummary?: LatestLayoutSummary | null;
}

export interface PreviewResponse {
  articleId: string;
  revision: number;
  readingLayout?: ReadingLayout;
  html: string;
  htmlBytes: number;
  hasBilingual: boolean;
  roleMap: { nodeId: string; role: "zh" | "en" | "none" }[];
  unresolved: Record<string, unknown>[];
  plainText: string;
}

export interface PreflightIssue {
  kind?:
    | "meta"
    | "job"
    | "cover"
    | "card"
    | "original_image"
    | "original_image_en"
    | "original_image_caption_en"
    | "english_translation_missing"
    | "table_en"
    | "list_en"
    | "size"
    | string;
  field?: string;
  jobId?: string;
  cardId?: string;
  groupId?: string;
  nodeId?: string;
  nodeType?: string;
  cardNumber?: number;
  cardName?: string;
  imageLanguage?: ImageLanguage;
  enPolicy?: OriginalImageEnPolicy | string;
  state?: string;
  hasPendingCandidate?: boolean;
  isGenerating?: boolean;
  latestGenFailed?: boolean;
  hasPrompt?: boolean;
  reason?: string;
  message?: string;
  src?: string;
  [key: string]: unknown;
}

export interface PreflightResponse {
  ready: boolean;
  revision: number;
  readingLayout?: ReadingLayout;
  htmlBytes: number;
  issues: PreflightIssue[];
}

export interface RawInputResponse {
  articleId: string;
  title: string;
  sourceType: string;
  filename: string;
  createdAt: string;
  rawText: string;
  charCount: number;
  lineCount: number;
  warnings: string[];
  missingImages: Array<Record<string, string>>;
}

export interface RecoveryItem {
  targetType: "raw_input" | "snapshot";
  id: string;
  label: string;
  reason: string;
  createdAt: string;
  revision: number;
  title: string;
  titleEn: string;
  document: Record<string, unknown>;
  pairCount: number;
  cardCount: number;
  adoptedCount: number;
}

export interface RecoveryResponse {
  articleId: string;
  currentRevision: number;
  rawInput: RecoveryItem;
  snapshots: RecoveryItem[];
}

export interface CardSuggestionResponse {
  targetId: string;
  cardId?: string;
  imageLanguage?: SplitImageLanguage;
  status?: "suggested" | "unchanged";
  sharedPlanVersion?: number;
  planVersion?: number;
  changeSummary: string;
  replacement: {
    cardType: CardType;
    summary?: string;
    captionZh?: string;
    captionEn?: string;
    ratio: string;
    refIds: string[];
    copyItems: string[][];
    prompt: string;
    splitNeeded: boolean;
  } | null;
  warnings: string[];
}

export interface PrepareSplitPromptsItem {
  cardId: string;
  status: "prepared" | "unchanged";
  sharedPlanVersion: number;
  fingerprint: string;
  zhPlanVersion: number;
  enPlanVersion: number;
}

export interface PrepareSplitPromptsResponse {
  revision: number;
  items: PrepareSplitPromptsItem[];
}

export interface SplitBatchGenerateResponse {
  operationId: string;
  imageLanguage: SplitImageLanguage;
  revision: number;
  queued: Array<{ cardId: string; generationId: string }>;
  skipped: Array<{ cardId: string; reason: "adopted" | "in_flight" | "pending_adopt" | "not_ready" | string }>;
}

export interface TranslatedTableBlock {
  id: string;
  type: "protectedTable";
  sourceHash: string;
  headersEn: string[];
  rowsEn: string[][];
}

export interface TranslatedListBlock {
  id: string;
  type: "bulletList" | "orderedList";
  sourceHash: string;
  start: number | null;
  enItems: string[][];
}

export interface TranslateBlocksResponse {
  revision: number;
  blocks: Array<TranslatedTableBlock | TranslatedListBlock>;
}

export interface OriginalImageResolutionResponse {
  revision: number;
  nodeId: string;
  enPolicy: OriginalImageEnPolicy;
  enAssetId: string | null;
  enSteps: string;
  captionEn: string;
  sourceLanguage?: OriginalImageSourceLanguage;
}

export interface UploadedAsset {
  id: string;
  articleId: string;
  cardId: string | null;
  imageLanguage?: ImageLanguage;
  sharedPlanVersion?: number;
  planVersion: number;
  mimeType: string;
  width: number;
  height: number;
  origSize: number;
  compressedSize: number;
  url: string;
  origUrl: string;
}

export interface AiTextProfileSummary {
  id: string;
  label: string;
  provider: string;
  model: string;
  modelValue?: string;
  baseUrl: string;
  jsonMode: "json_schema" | "json_object" | string;
  reasoningEffort: string;
  timeoutSeconds?: number;
  supportsReasoningEffort: boolean;
  configured: boolean;
  hasApiKey?: boolean;
  apiKeyMasked?: string;
  hasOverride?: boolean;
  isCustom?: boolean;
  active: boolean;
  envHint?: string;
}

export interface AiImageStatusSummary {
  model: string;
  modelValue?: string;
  orchestratorModel: string;
  orchestratorModelValue?: string;
  baseUrl: string;
  baseUrlOverrideValue?: string;
  quality?: "high" | "medium" | "low" | "auto" | string;
  inputFidelity?: "high" | "low" | string;
  timeoutSeconds?: number;
  configured: boolean;
  hasApiKey?: boolean;
  apiKeyMasked?: string;
  hasOverride?: boolean;
  hasCustomApiKey?: boolean;
  independent: boolean;
}

export interface AdminAiStatusSummary {
  provider: string;
  model: string;
  imageModel?: string;
  configured: boolean;
  imageConfigured?: boolean;
  activeProfileId?: string;
  activeProfileLabel?: string;
  activeReasoningEffort?: string;
  profiles?: AiTextProfileSummary[];
  image?: AiImageStatusSummary;
}

export interface AdminWechatStatusSummary {
  accountName: string;
  defaultAuthor: string;
  appId?: string;
  appSecretMasked?: string;
  hasAppSecret?: boolean;
  configured: boolean;
  hasOverride?: boolean;
  hasCustomAppSecret?: boolean;
}

export interface AdminStatusResponse {
  ai: AdminAiStatusSummary;
  wechat: AdminWechatStatusSummary;
  ipAssets: { id: string; label: string; filename: string; ready: boolean; sizeBytes: number }[];
  auth: { teamAuthEnabled: boolean; adminAuthEnabled: boolean };
}

export interface JobChunkStatus {
  chunkId: string;
  label: string;
  status: "pending" | "done" | "failed";
  error: string;
}

export type JobStepState = "pending" | "running" | "done" | "skipped" | "failed" | "cancelled";

export interface JobStepItem {
  id: "import" | "translate" | "plan" | "check" | "review" | "layout" | "cards" | "finish" | string;
  state: JobStepState;
  durationMs: number | null;
  resultText?: string;
  startedAt?: string | null;
  finishedAt?: string | null;
}

export type JobReviewResult =
  | "not_needed"
  | "pending"
  | "running"
  | "kept"
  | "applied"
  | "skipped_budget"
  | "failed_fallback";

export interface JobReviewState {
  attempted: boolean;
  result: JobReviewResult | string;
  triggers?: string[];
  reason?: string;
  startedAt?: string | null;
  finishedAt?: string | null;
}

export interface PacingIssueItem {
  code: string;
  anchorId: string;
  groupId: string | null;
  position?: string;
  message: string;
}

export interface JobDiagnostics {
  totalCjk?: number;
  convertedCjk?: number;
  convertedRatio?: number;
  groupCount?: number;
  plannedBodyCards?: number;
  finalBodyCards?: number;
  splitCount?: number;
}

export interface JobCardProgress {
  cardId: string;
  groupId?: string | null;
  isCover: boolean;
  cardType?: CardType | string;
  visualMode?: VisualMode | null;
  name?: string;
  status: "pending" | "done" | "failed" | "removed" | string;
  error: string;
  startedAt?: string | null;
}

export interface LatestLayoutSummary {
  jobId: string;
  layoutRevision: number | null;
  pacingIssues: PacingIssueItem[];
  review: JobReviewState;
  diagnostics: JobDiagnostics;
  steps: JobStepItem[];
  completedAt: string;
}

export interface JobStatusResponse {
  id: string;
  articleId: string;
  baseRevision: number;
  jobType: string;
  status: "queued" | "running" | "completed" | "partial_failed" | "cancelled";
  invalidated: boolean;
  stage: "translate" | "plan" | "cards" | "done";
  stageNotice?: string;
  planDone?: boolean;
  layoutRevision?: number | null;
  textProfileId?: string;
  textModel?: string;
  sectionsDone: number;
  sectionsTotal: number;
  promptsDone: number;
  promptsTotal: number;
  bodyAdopted: number;
  bodyTotal: number;
  coverReady: number;
  steps?: JobStepItem[];
  elapsedMs?: number;
  stepElapsedMs?: number;
  chunks: JobChunkStatus[];
  cards: Record<string, JobCardProgress>;
  review?: JobReviewState;
  pacingIssues?: PacingIssueItem[];
  diagnostics?: JobDiagnostics;
  fullProseWarnings: string[];
  warnings: string[];
  errorCode: string;
  errorMessage: string;
  updatedAt: string;
}

export interface AdminTestResponse {
  target: "ai" | "wechat";
  profileId?: string;
  testedAt: string;
  ok: boolean;
  stage: string;
  latencyMs: number;
  message: string;
}

export interface AdminPromptInputField {
  name: string;
  desc: string;
}

export interface AdminPromptOutputField {
  name: string;
  type: string;
  desc: string;
}

export interface AdminPromptItem {
  key: string;
  filePath: string;
  group: "stage" | "card_rule";
  stageOrder: number;
  stageBadge: string;
  title: string;
  description: string;
  composeInfo: string;
  cardType: CardType | null;
  inputContract: AdminPromptInputField[];
  outputContract: AdminPromptOutputField[];
  guardrailTips: string[];
  defaultContent: string;
  currentContent: string;
  isCustomized: boolean;
  updatedAt: string;
  note: string;
  historyCount: number;
}

export interface AdminPromptListResponse {
  items: AdminPromptItem[];
  customizedCount: number;
  totalCount: number;
}

export interface AdminPromptHistoryItem {
  id: string;
  promptKey: string;
  action: "update" | "reset" | "rollback" | string;
  content: string;
  note: string;
  createdAt: string;
}

export interface AdminPromptMutationResponse {
  item: AdminPromptItem;
  history: AdminPromptHistoryItem[];
}

export interface DiffOp {
  op: "equal" | "delete" | "insert";
  text: string;
}

export interface DiffRow {
  id: string;
  kind: "heading" | "paragraph" | "code";
  status: "unchanged" | "polished" | "translated" | "converted" | "added" | "removed";
  beforeZh: string;
  beforeEn: string;
  afterZh: string;
  afterEn: string;
  zhDiffOps: DiffOp[];
  convertedTo: {
    groupId: string;
    cards: { id: string; cardNumber: number; name: string; summary: string; state: string }[];
  } | null;
}

export interface ArticleDiffResponse {
  articleId: string;
  revision: number;
  stats: {
    polishedCount: number;
    translatedCount: number;
    convertedParagraphs: number;
    bodyCardCount: number;
    hasCover: boolean;
  };
  titleDiff: {
    before: string;
    after: string;
    afterEn: string;
    changed: boolean;
  };
  rows: DiffRow[];
}
