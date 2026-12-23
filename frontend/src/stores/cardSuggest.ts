import { defineStore } from "pinia";
import { ref } from "vue";
import { api, ApiError } from "@/api/client";
import { useUiStore } from "@/stores/ui";
import type { ArticleDetail, CardItem, ImageLanguage, SplitImageLanguage } from "@/types/workbench";

export interface CardSuggestEntry {
  key: string;
  cardId: string;
  imageLanguage: ImageLanguage;
  label: string;
  feedback: string;
  status: "idle" | "revising" | "scope_warn" | "error";
  startedAt: number | null;
  changeSummary: string;
  error: string;
  requestToken: number;
}

export interface ReviseAndGenerateOptions {
  articleId: string;
  cardId: string;
  imageLanguage?: ImageLanguage;
  sharedPlanVersion?: number;
  planVersion?: number;
  label: string;
  feedback: string;
  getRevision: () => number;
  onArticleUpdated: (article: ArticleDetail) => void;
  onTriggerGenerate: (card: CardItem, prompt: string, imageLanguage?: ImageLanguage) => Promise<void> | void;
}

function makeKey(cardId: string, imageLanguage: ImageLanguage = "bilingual"): string {
  return `${cardId}:${imageLanguage}`;
}

export const useCardSuggestStore = defineStore("cardSuggest", () => {
  const ui = useUiStore();
  const entries = ref<Record<string, CardSuggestEntry>>({});

  function ensureEntry(cardId: string, imageLanguage: ImageLanguage = "bilingual", label = ""): CardSuggestEntry {
    const key = makeKey(cardId, imageLanguage);
    if (!entries.value[key]) {
      entries.value[key] = {
        key,
        cardId,
        imageLanguage,
        label,
        feedback: "",
        status: "idle",
        startedAt: null,
        changeSummary: "",
        error: "",
        requestToken: 0,
      };
    } else if (label) {
      entries.value[key].label = label;
    }
    return entries.value[key];
  }

  function getEntry(cardId: string, imageLanguage: ImageLanguage = "bilingual"): CardSuggestEntry | undefined {
    return entries.value[makeKey(cardId, imageLanguage)];
  }

  function setFeedback(cardId: string, text: string, imageLanguage: ImageLanguage = "bilingual") {
    const entry = ensureEntry(cardId, imageLanguage);
    entry.feedback = text;
  }

  async function reviseAndGenerate(opts: ReviseAndGenerateOptions): Promise<boolean> {
    const {
      articleId,
      cardId,
      imageLanguage = "bilingual",
      sharedPlanVersion,
      planVersion,
      label,
      feedback,
      getRevision,
      onArticleUpdated,
      onTriggerGenerate,
    } = opts;
    const isSplitVariant = imageLanguage === "zh" || imageLanguage === "en";
    const entry = ensureEntry(cardId, imageLanguage, label);
    const trimmed = feedback.trim();
    if (!trimmed) {
      entry.error = "请先填写想修改的地方，再点击生成。";
      entry.status = "error";
      ui.showToast("请先填写修改意见");
      return false;
    }
    if (entry.status === "revising") {
      return false;
    }

    const token = entry.requestToken + 1;
    entry.requestToken = token;
    entry.feedback = trimmed;
    entry.error = "";
    entry.changeSummary = "";
    entry.status = "revising";
    entry.startedAt = Date.now();

    try {
      const res = await api.suggestCard(
        cardId,
        trimmed,
        isSplitVariant
          ? {
              imageLanguage: imageLanguage as SplitImageLanguage,
              sharedPlanVersion,
              planVersion,
            }
          : undefined,
      );
      if (entry.requestToken !== token) return false;

      if (
        res.status === "unchanged" ||
        !res.replacement ||
        res.replacement.splitNeeded ||
        !String(res.replacement.prompt || "").trim()
      ) {
        entry.status = "scope_warn";
        entry.startedAt = null;
        entry.changeSummary =
          res.changeSummary ||
          (res.replacement?.splitNeeded
            ? "当前卡片信息过载，建议拆图或精简后再改，已保留原方案未覆盖。"
            : "该修改涉及共享事实、多段或邻卡调整，暂未自动修改。");
        ui.showToast(`${label} 暂未覆盖原方案，请查看修改建议`);
        return false;
      }

      const rep = res.replacement;
      const patchBody: Record<string, unknown> = isSplitVariant
        ? {
            imageLanguage,
            copyItems: rep.copyItems,
            prompt: rep.prompt,
          }
        : {
            cardType: rep.cardType,
            summary: rep.summary,
            captionZh: rep.captionZh,
            captionEn: rep.captionEn,
            copyItems: rep.copyItems,
            ratio: rep.ratio,
            refIds: rep.refIds,
            prompt: rep.prompt,
          };

      let updated: ArticleDetail;
      try {
        updated = await api.updateCard(cardId, { revision: getRevision(), ...patchBody });
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) {
          // 改方案期间若正文自动保存推高了 revision，拉取最新 revision 重试一次
          const latest = await api.getArticle(articleId);
          updated = await api.updateCard(cardId, { revision: latest.revision, ...patchBody });
        } else {
          throw e;
        }
      }

      if (entry.requestToken !== token) return false;
      onArticleUpdated(updated);

      entry.status = "idle";
      entry.startedAt = null;
      entry.changeSummary = res.changeSummary || "";
      entry.feedback = "";
      entry.error = "";

      const nextCard = updated.cards.find((c) => c.id === cardId);
      if (ui.auth.aiImageConfigured && nextCard) {
        ui.showToast(`${label} 方案已更新，正在重新生图…`);
        await onTriggerGenerate(nextCard, rep.prompt, imageLanguage);
      } else {
        ui.showToast(`${label} 提示词已更新`);
      }
      return true;
    } catch (e) {
      if (entry.requestToken !== token) return false;
      const msg = e instanceof ApiError ? e.message : "改图失败，请稍后重试";
      entry.status = "error";
      entry.startedAt = null;
      entry.error = msg;
      ui.showToast(`${label} 改图失败：${msg}`);
      return false;
    }
  }

  function clearNotice(cardId: string, imageLanguage: ImageLanguage = "bilingual") {
    const entry = entries.value[makeKey(cardId, imageLanguage)];
    if (!entry) return;
    entry.error = "";
    entry.changeSummary = "";
    if (entry.status !== "revising") {
      entry.status = "idle";
    }
  }

  return {
    entries,
    getEntry,
    setFeedback,
    reviseAndGenerate,
    clearNotice,
  };
});
