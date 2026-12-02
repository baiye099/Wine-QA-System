<script setup>
import { ChatLineRound, Goblet, Plus } from '@element-plus/icons-vue'
import { ElButton } from 'element-plus'
import { computed } from 'vue'

const props = defineProps({
  turns: { type: Array, required: true },
  pending: { type: Boolean, default: false },
})

defineEmits(['new-conversation', 'jump-to-turn'])

const recentTurns = computed(() => props.turns.slice(-5).reverse())
</script>

<template>
  <div class="rail">
    <div class="brand">
      <span class="brand-mark" aria-hidden="true"><Goblet /></span>
      <div>
        <div class="brand-name">宁夏葡萄酒</div>
        <div class="brand-description">智能问答系统</div>
      </div>
    </div>

    <ElButton class="new-conversation" :icon="Plus" :disabled="pending" @click="$emit('new-conversation')">
      新建对话
    </ElButton>

    <nav v-if="recentTurns.length" class="rail-history" aria-label="本轮提问">
      <div class="rail-heading">本轮提问</div>
      <button
        v-for="turn in recentTurns"
        :key="turn.id"
        class="history-link"
        type="button"
        :title="turn.question"
        @click="$emit('jump-to-turn', turn.id)"
      >
        <ChatLineRound aria-hidden="true" />
        <span>{{ turn.question }}</span>
      </button>
    </nav>

    <div class="rail-footer">
      <p class="rail-tagline">葡萄酒之旅，从这里开始</p>
    </div>
  </div>
</template>
