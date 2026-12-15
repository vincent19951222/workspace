import { createRouter, createWebHistory } from "vue-router";
import HomeView from "@/views/HomeView.vue";
import WorkbenchView from "@/views/WorkbenchView.vue";
import AdminStatusView from "@/views/AdminStatusView.vue";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", name: "home", component: HomeView },
    { path: "/articles/:id", name: "workbench", component: WorkbenchView },
    { path: "/status", alias: "/admin", name: "status", component: AdminStatusView },
    { path: "/:pathMatch(.*)*", redirect: "/" },
  ],
});
