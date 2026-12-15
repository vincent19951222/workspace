<script setup lang="ts">
import { computed } from "vue";
import { ICONS, type IconName } from "@/assets/icons";

const props = defineProps<{ name: IconName }>();
const svg = computed(() => ICONS[props.name] || "");
</script>

<template>
  <span class="icon" v-html="svg" />
</template>
