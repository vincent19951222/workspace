<script setup lang="ts">
import { computed } from "vue";
import { NodeViewWrapper, type NodeViewProps } from "@tiptap/vue-3";

const props = defineProps<NodeViewProps>();
const headers = computed<string[]>(() => (props.node.attrs.headers as string[]) || []);
const rows = computed<string[][]>(() => (props.node.attrs.rows as string[][]) || []);
</script>

<template>
  <NodeViewWrapper contenteditable="false">
    <div
      style="
        margin: 14px 0;
        border: 1px solid var(--line-strong);
        border-radius: var(--r-md);
        overflow-x: auto;
        background: var(--paper);
      "
    >
      <div
        style="
          padding: 5px 10px;
          font-size: 11.5px;
          color: var(--muted);
          background: var(--subtle);
          border-bottom: 1px solid var(--line);
        "
      >
        受保护表格（保持原结构，不参与整段转图）
      </div>
      <table style="width: 100%; border-collapse: collapse; font-size: 13px">
        <thead>
          <tr>
            <th
              v-for="(h, i) in headers"
              :key="i"
              style="padding: 8px 10px; text-align: left; border-bottom: 1px solid var(--line-strong); background: var(--subtle)"
            >
              {{ h }}
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(r, ri) in rows" :key="ri">
            <td
              v-for="(cell, ci) in r"
              :key="ci"
              style="padding: 8px 10px; border-bottom: 1px solid var(--line)"
            >
              {{ cell }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </NodeViewWrapper>
</template>
