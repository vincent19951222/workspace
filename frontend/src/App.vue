<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api, ApiError } from "@/api/client";
import { useUiStore } from "@/stores/ui";

const ui = useUiStore();
const teamPasscode = ref("");
const loginError = ref("");

async function submitTeamLogin() {
  if (!teamPasscode.value.trim()) return;
  loginError.value = "";
  try {
    await api.teamLogin(teamPasscode.value.trim());
    teamPasscode.value = "";
    await ui.refreshAuth();
  } catch (e) {
    loginError.value = e instanceof ApiError ? e.message : "团队口令验证失败";
  }
}

onMounted(() => {
  ui.refreshAuth();
});
</script>

<template>
  <div v-if="ui.auth.requireTeamAuth && !ui.auth.teamAuthenticated" class="dot-canvas" style="display: flex; align-items: center; justify-content: center; min-height: 100vh; padding: 24px">
    <div class="diag-card" style="width: 380px; max-width: 100%">
      <div class="row" style="margin-bottom: 12px">
        <img class="logo-mark" src="/assets/logo-ip-128.png" width="28" height="28" alt="HIT 扫地僧" />
        <strong style="font-size: 16px">Hello，HIT扫地僧你来了。</strong>
      </div>
      <p style="margin: 0 0 12px; font-size: 13px; color: var(--muted)">
        请输入团队共享口令进入图文工作台。
      </p>
      <input
        v-model="teamPasscode"
        type="password"
        placeholder="输入团队口令"
        style="width: 100%; height: 36px; padding: 0 10px; border-radius: var(--r-sm); border: 1px solid var(--line-strong); background: var(--paper); margin-bottom: 10px"
        @keyup.enter="submitTeamLogin"
      />
      <p v-if="loginError" style="color: var(--err); font-size: 12.5px; margin: 0 0 10px">{{ loginError }}</p>
      <button type="button" class="primary" style="width: 100%; height: 36px" @click="submitTeamLogin">进入工作台</button>
    </div>
  </div>
  <router-view v-else />
  <div v-if="ui.toastMessage" class="toast-banner" role="status">{{ ui.toastMessage }}</div>
</template>
