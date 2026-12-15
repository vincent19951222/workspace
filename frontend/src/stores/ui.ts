import { defineStore } from "pinia";
import { ref } from "vue";
import { api } from "@/api/client";
import type { AuthState } from "@/types/workbench";

export const useUiStore = defineStore("ui", () => {
  const sysDark = window.matchMedia("(prefers-color-scheme: dark)");
  const savedTheme = localStorage.getItem("hitWorkbenchTheme") as "light" | "dark" | null;
  const theme = ref<"light" | "dark">(savedTheme || (sysDark.matches ? "dark" : "light"));
  const toastMessage = ref("");
  let toastTimer: number | undefined;

  const auth = ref<AuthState>({
    requireTeamAuth: false,
    teamAuthenticated: true,
    adminConfigured: false,
    adminAuthenticated: false,
    defaultAuthor: "瑞见 HIT",
  });

  function applyTheme() {
    document.documentElement.dataset.theme = theme.value;
  }

  function toggleTheme() {
    theme.value = theme.value === "dark" ? "light" : "dark";
    localStorage.setItem("hitWorkbenchTheme", theme.value);
    applyTheme();
  }

  function showToast(msg: string) {
    toastMessage.value = msg;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      toastMessage.value = "";
    }, 3400);
  }

  async function refreshAuth() {
    try {
      auth.value = await api.authMe();
    } catch {
      // ignore initial offline error
    }
  }

  applyTheme();

  return { theme, toastMessage, auth, toggleTheme, showToast, refreshAuth };
});
