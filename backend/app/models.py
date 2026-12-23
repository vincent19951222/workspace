"""API 请求与响应 Pydantic 模型定义。"""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field


CardType = Literal["cover", "info", "comic", "compare", "flow", "checklist", "scene"]
VisualMode = Literal["inline", "standalone"]
CardState = Literal["pending", "adopted", "stale", "failed"]
ReadingLayout = Literal["paired", "zh_then_en"]
ImageLanguage = Literal["bilingual", "zh", "en"]
SplitImageLanguage = Literal["zh", "en"]
OriginalImageEnPolicy = Literal["pending", "en_screenshot", "neutral_reuse", "en_steps"]
OriginalImageSourceLanguage = Literal["unknown", "neutral", "zh_ui"]


class AuthLoginRequest(BaseModel):
    passcode: str = Field(min_length=1, max_length=256)


class ArticleCreateTextRequest(BaseModel):
    text: str = Field(min_length=1)
    title: str | None = None
    author: str | None = None
    filename: str = ""
    sourceType: Literal["text", "md"] = "md"
    readingLayout: ReadingLayout | None = None


class ArticleUpdateRequest(BaseModel):
    revision: int = Field(ge=1)
    title: str | None = None
    titleEn: str | None = None
    author: str | None = None
    digest: str | None = None
    readingLayout: ReadingLayout | None = None
    document: dict[str, Any] | None = None
    snapshotReason: str | None = None
    forceSnapshot: bool = False


class GroupCreateRequest(BaseModel):
    revision: int = Field(ge=1)
    pairIds: list[str] = Field(min_length=1)
    cardType: Literal["auto", "info", "comic", "compare", "flow", "checklist", "scene"] = "auto"
    note: str = ""
    cards: list[dict[str, Any]] | None = None
    afterZh: str = ""
    afterEn: str = ""


class GroupRestoreRequest(BaseModel):
    revision: int = Field(ge=1)


class CardUpdateRequest(BaseModel):
    revision: int = Field(ge=1)
    imageLanguage: ImageLanguage | None = None
    cardType: CardType | None = None
    visualMode: VisualMode | None = None
    name: str | None = None
    summary: str | None = None
    captionZh: str | None = None
    captionEn: str | None = None
    copyItems: list[list[str]] | None = None
    refIds: list[str] | None = None
    ratio: str | None = None
    prompt: str | None = None
    adoptAssetId: str | None = None
    confirmStaleImage: bool = False


class CardSuggestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feedback: str = Field(min_length=1, max_length=2000)
    imageLanguage: SplitImageLanguage | None = None
    sharedPlanVersion: int | None = Field(default=None, ge=1)
    planVersion: int | None = Field(default=None, ge=1)


class PrepareSplitPromptsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    cardIds: list[str] = Field(min_length=1)


class SplitBatchGenerateImagesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    operationId: str = Field(min_length=4, max_length=128)
    imageLanguage: SplitImageLanguage
    cardIds: list[str] = Field(min_length=1)


class TranslateBlocksRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    blockIds: list[str] = Field(min_length=1)


class CardGenerateImageRequest(BaseModel):
    prompt: str | None = Field(default=None, max_length=20000)
    imageLanguage: ImageLanguage | None = None


class ArticleBatchGenerateImagesRequest(BaseModel):
    imageLanguage: ImageLanguage | None = None


class OriginalImageEnPolicyRequest(BaseModel):
    revision: int = Field(ge=1)
    enPolicy: OriginalImageEnPolicy
    enSteps: str = Field(default="", max_length=10000)
    captionEn: str | None = Field(default=None, max_length=500)
    sourceLanguage: OriginalImageSourceLanguage | None = None
    confirmNeutral: bool | None = None


class RestoreRequest(BaseModel):
    revision: int = Field(ge=1)
    targetType: Literal["raw_input", "snapshot"]
    snapshotId: str | None = None


class SnapshotCreateRequest(BaseModel):
    revision: int = Field(ge=1)
    reason: str = Field(default="手动记录恢复点", max_length=80)


class DraftPushRequest(BaseModel):
    revision: int = Field(ge=1)
    operationId: str = Field(min_length=4, max_length=128)


class JobRetryRequest(BaseModel):
    targetType: Literal["chunk", "card"] | None = None
    targetId: str | None = None


class AdminTestRequest(BaseModel):
    target: Literal["ai", "wechat"]
    profileId: str | None = Field(default=None, max_length=64)


class AdminAiModelUpdateRequest(BaseModel):
    profileId: str = Field(min_length=1, max_length=64)
    reasoningEffort: Literal["auto", "none", "low", "high", "max"] | None = None


class AdminAiProfileCreateRequest(BaseModel):
    label: str = Field(min_length=1, max_length=64)
    provider: Literal["openai-responses", "deepseek-responses"] = "openai-responses"
    baseUrl: str = Field(min_length=1, max_length=512)
    model: str = Field(min_length=1, max_length=128)
    apiKey: str = Field(min_length=1, max_length=512)
    jsonMode: Literal["json_schema", "json_object"] | None = None
    reasoningEffort: Literal["auto", "none", "low", "high", "max"] | None = None
    timeoutSeconds: float | None = Field(default=None, ge=5, le=600)
    activate: bool = False


class AdminAiProfileConfigRequest(BaseModel):
    label: str | None = Field(default=None, max_length=64)
    baseUrl: str | None = Field(default=None, max_length=512)
    model: str | None = Field(default=None, max_length=128)
    apiKey: str | None = Field(default=None, max_length=512)
    clearApiKey: bool = False
    jsonMode: Literal["json_schema", "json_object"] | None = None
    reasoningEffort: Literal["auto", "none", "low", "high", "max"] | None = None
    timeoutSeconds: float | None = Field(default=None, ge=5, le=600)
    activate: bool = False


class AdminAiImageConfigRequest(BaseModel):
    baseUrl: str | None = Field(default=None, max_length=512)
    orchestratorModel: str | None = Field(default=None, max_length=128)
    imageModel: str | None = Field(default=None, max_length=128)
    apiKey: str | None = Field(default=None, max_length=512)
    clearApiKey: bool = False
    quality: Literal["high", "medium", "low", "auto"] | None = None
    inputFidelity: Literal["high", "low"] | None = None
    timeoutSeconds: float | None = Field(default=None, ge=10, le=600)


class AdminWechatConfigRequest(BaseModel):
    accountName: str | None = Field(default=None, max_length=64)
    defaultAuthor: str | None = Field(default=None, max_length=64)
    appId: str | None = Field(default=None, max_length=128)
    appSecret: str | None = Field(default=None, max_length=256)
    clearAppSecret: bool = False


class AdminPromptUpdateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=20000)
    note: str = Field(default="", max_length=200)


class AdminPromptRollbackRequest(BaseModel):
    historyId: str = Field(min_length=1, max_length=64)
