import { defineStore } from "pinia";
import { ref } from "vue";
import { api, ApiError } from "@/api/client";
import { useUiStore } from "@/stores/ui";
import type { ArticleDetail, CardItem } from "@/types/workbench";

export interface CardSuggestEntry {
  cardId: string;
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
  label: string;
  feedback: string;
  getRevision: () => number;
  onArticleUpdated: (article: ArticleDetail) => void;
  onTriggerGenerate: (card: CardItem, prompt: string) => Promise<void> | void;
}

export const useCardSuggestStore = defineStore("cardSuggest", () => {
  const ui = useUiStore();
  const entries = ref<Record<string, CardSuggestEntry>>({});

  function ensureEntry(cardId: string, label = ""): CardSuggestEntry {
    if (!entries.value[cardId]) {
      entries.value[cardId] = {
        cardId,
        label,
        feedback: "",
        status: "idle",
        startedAt: null,
        changeSummary: "",
        error: "",
        requestToken: 0,
      };
    } else if (label) {
      entries.value[cardId].label = label;
    }
    return entries.value[cardId];
  }

  function getEntry(cardId: string): CardSuggestEntry | undefined {
    return entries.value[cardId];
  }

  function setFeedback(cardId: string, text: string) {
    const entry = ensureEntry(cardId);
    entry.feedback = text;
  }

  async function reviseAndGenerate(opts: ReviseAndGenerateOptions): Promise<boolean> {
    const { articleId, cardId, label, feedback, getRevision, onArticleUpdated, onTriggerGenerate } = opts;
    const entry = ensureEntry(cardId, label);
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
      const res = await api.suggestCard(cardId, trimmed);
      if (entry.requestToken !== token) return false;

      if (!res.replacement || res.replacement.splitNeeded || !String(res.replacement.prompt || "").trim()) {
        entry.status = "scope_warn";
        entry.startedAt = null;
        entry.changeSummary =
          res.changeSummary ||
          (res.replacement?.splitNeeded
            ? "当前卡片信息过载，建议拆图或精简后再改，已保留原方案未覆盖。"
            : "该修改涉及多段或邻卡调整，暂未自动修改。");
        ui.showToast(`${label} 暂未覆盖原方案，请查看修改建议`);
        return false;
      }

      const rep = res.replacement;
      const patchBody = {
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
        await onTriggerGenerate(nextCard, rep.prompt);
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

  function clearNotice(cardId: string) {
    const entry = entries.value[cardId];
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
