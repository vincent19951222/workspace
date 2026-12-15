<script setup lang="ts">
import { ref } from "vue";

defineProps<{
  pairIds: string[];
  previewLines: { zh: string; en: string }[];
  busy: boolean;
}>();

const emit = defineEmits<{
  close: [];
  confirm: [payload: { cardType: string; note: string }];
}>();

const cardType = ref("auto");
const note = ref("");
</script>

<template>
  <div class="modal-backdrop" @click.self="emit('close')">
    <div class="modal-panel" role="dialog" aria-label="整段转为配图">
      <div class="row modal-title-row">
        <h2>整段转为配图</h2>
        <i class="spacer" />
        <button type="button" class="close" aria-label="关闭" @click="emit('close')">×</button>
      </div>

      <div
        style="
          padding: 9px 12px;
          border-radius: var(--r-sm);
          background: var(--soft);
          border: 1px solid var(--soft-border);
          color: var(--green);
          font-size: 13px;
          margin-bottom: 12px;
        "
      >
        已自动扩展为完整范围：<strong>已选 {{ pairIds.length }} 组中英段落</strong>（取消不会改动稿件）
      </div>

      <div
        style="
          max-height: 180px;
          overflow-y: auto;
          padding: 10px 12px;
          border-radius: var(--r-sm);
          background: var(--subtle);
          border: 1px solid var(--line);
          margin-bottom: 12px;
          font-size: 13px;
        "
      >
        <div v-for="(line, idx) in previewLines" :key="idx" style="margin-bottom: 8px">
          <div>{{ line.zh }}</div>
          <div v-if="line.en" style="color: var(--muted); font-size: 12.5px; margin-top: 2px">{{ line.en }}</div>
        </div>
      </div>

      <label style="display: block; font-size: 13px; margin-bottom: 10px">
        <span style="display: block; margin-bottom: 4px; color: var(--ink-2)">图型</span>
        <select
          v-model="cardType"
          style="
            width: 100%;
            height: 34px;
            padding: 0 10px;
            border-radius: var(--r-sm);
            border: 1px solid var(--line-strong);
            background: var(--paper);
          "
        >
          <option value="auto">自动判断（默认 2:3 知识卡）</option>
          <option value="info">双语知识卡（2:3 竖版）</option>
          <option value="comic">四格竖排漫画（1024×2320）</option>
          <option value="compare">对错/方案对比图</option>
          <option value="flow">排查流程图</option>
          <option value="checklist">口袋速查卡</option>
          <option value="scene">医院现场场景图</option>
        </select>
      </label>

      <label style="display: block; font-size: 13px; margin-bottom: 14px">
        <span style="display: block; margin-bottom: 4px; color: var(--ink-2)">补充意见（可选）</span>
        <textarea
          v-model="note"
          class="pop-textarea"
          placeholder="例如：用小机器人拿放大镜指向中间空位"
        />
      </label>

      <div class="row">
        <i class="spacer" />
        <button type="button" class="ghost" @click="emit('close')">取消</button>
        <button
          type="button"
          class="primary"
          :disabled="busy"
          @click="emit('confirm', { cardType, note })"
        >
          确认转为配图
        </button>
      </div>
    </div>
  </div>
</template>
