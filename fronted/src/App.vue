<script setup>
import { Expand, QuestionFilled, Top, TopRight } from '@element-plus/icons-vue'
import { ElButton, ElDialog, ElDrawer, ElInput } from 'element-plus'
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { askQuestion, createConversation, getHealth } from './api'
import AnswerTurn from './components/AnswerTurn.vue'
import Sidebar from './components/Sidebar.vue'
import { topics } from './topics'

const turns = ref([])
const draft = ref('')
const conversationId = ref(null)
const pending = ref(false)
const health = ref('checking')
const showGuide = ref(false)
const showNavigation = ref(false)
const stage = ref(null)
const composerInput = ref(null)
const latest = computed(() => turns.value.at(-1))
const canSend = computed(() => Boolean(draft.value.trim()) && !pending.value && !latest.value?.failure)

async function refreshHealth() {
  try {
    health.value = (await getHealth()).backend
  } catch {
    health.value = 'unavailable'
  }
}

function focusComposer() {
  nextTick(() => composerInput.value?.focus())
}

function jumpToTurn(id) {
  showNavigation.value = false
  nextTick(() => {
    const item = document.getElementById(`turn-${id}`)
    if (!item || !stage.value) return
    const offset = item.getBoundingClientRect().top - stage.value.getBoundingClientRect().top
    stage.value.scrollTop += offset - 24
  })
}

function newConversation() {
  if (pending.value) return
  turns.value = []
  conversationId.value = null
  draft.value = ''
  showNavigation.value = false
  nextTick(() => {
    if (stage.value) stage.value.scrollTop = 0
  })
  focusComposer()
}

async function requestAnswer(turn) {
  pending.value = true
  turn.failure = null
  try {
    if (!conversationId.value) {
      conversationId.value = (await createConversation()).conversation_id
    }
    turn.result = await askQuestion(conversationId.value, turn.id, turn.question)
    if (health.value === 'unavailable') void refreshHealth()
  } catch (error) {
    turn.failure = { code: error.code, message: error.message }
    if (error.code === 'unreachable') health.value = 'unavailable'
  } finally {
    pending.value = false
  }
}

function submitQuestion(question) {
  const trimmed = question.trim()
  if (!trimmed || trimmed.length > 2000 || pending.value || latest.value?.failure) return
  draft.value = ''
  const turn = reactive({ id: crypto.randomUUID(), question: trimmed, result: null, failure: null })
  turns.value.push(turn)
  jumpToTurn(turn.id)
  void requestAnswer(turn)
}

function handleEnter(event) {
  if (event.shiftKey || event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  if (canSend.value) submitQuestion(draft.value)
}

function retryLatest() {
  if (latest.value?.failure && !pending.value) void requestAnswer(latest.value)
}

onMounted(refreshHealth)
</script>

<template>
  <div class="app-shell">
    <aside class="desktop-rail" aria-label="问答导航">
      <Sidebar
        :turns="turns"
        :pending="pending"
        @new-conversation="newConversation"
        @jump-to-turn="jumpToTurn"
      />
    </aside>

    <div class="workspace">
      <header class="topbar">
        <div class="topbar-inner">
          <div class="workspace-label">
            <ElButton
              class="open-navigation"
              :icon="Expand"
              aria-label="打开问答导航"
              @click="showNavigation = true"
            />
            <span>问答工作台</span>
          </div>
          <ElButton class="guide-button" :icon="QuestionFilled" @click="showGuide = true">使用指南</ElButton>
        </div>
      </header>

      <main ref="stage" class="stage" aria-label="问答内容">
        <div v-if="!turns.length" class="welcome content-width">
          <section class="hero" aria-labelledby="hero-title">
            <div class="hero-copy">
              <div class="hero-region">宁夏 · 贺兰山东麓</div>
              <h1 id="hero-title">宁夏葡萄酒智能问答</h1>
              <p>查询酒庄、挑选酒款，探索葡萄酒知识。</p>
            </div>
          </section>

          <section class="quick-start" aria-labelledby="quick-title">
            <h2 id="quick-title">快速提问</h2>
            <div class="prompt-grid">
              <button
                v-for="topic in topics"
                :key="topic.id"
                class="prompt"
                type="button"
                @click="submitQuestion(topic.question)"
              >
                <span class="prompt-icon" aria-hidden="true"><component :is="topic.icon" /></span>
                <span class="prompt-copy">
                  <strong>{{ topic.title }}</strong>
                  <span>{{ topic.question }}</span>
                </span>
                <TopRight class="prompt-arrow" aria-hidden="true" />
              </button>
            </div>
          </section>
        </div>

        <div v-else class="turn-list content-width" aria-label="本轮对话">
          <AnswerTurn
            v-for="turn in turns"
            :id="`turn-${turn.id}`"
            :key="turn.id"
            :turn="turn"
            :latest="latest?.id === turn.id"
            :pending="pending"
            @ask="submitQuestion"
            @retry="retryLatest"
            @new-conversation="newConversation"
          />
        </div>
      </main>

      <footer class="dock">
        <div class="content-width">
          <form class="composer" @submit.prevent="canSend && submitQuestion(draft)">
            <ElInput
              ref="composerInput"
              v-model="draft"
              type="textarea"
              :autosize="{ minRows: 2, maxRows: 4 }"
              :maxlength="2000"
              aria-label="输入你的葡萄酒问题"
              :placeholder="turns.length ? '继续追问，例如“第一款多少钱？”' : '输入问题，例如“300 元以下的干红”'"
              @keydown.enter="handleEnter"
            />
            <div class="composer-actions">
              <span class="composer-keys">Enter 发送<span> · </span>Shift + Enter 换行</span>
              <ElButton
                class="send-button"
                type="primary"
                native-type="submit"
                :disabled="!canSend"
                :icon="Top"
              >
                发送
              </ElButton>
            </div>
          </form>
        </div>
      </footer>
    </div>

    <ElDrawer
      v-model="showNavigation"
      class="mobile-rail-drawer"
      title="问答导航"
      direction="ltr"
      size="min(284px, 85vw)"
      :with-header="false"
      append-to-body
    >
      <Sidebar
        :turns="turns"
        :pending="pending"
        @new-conversation="newConversation"
        @jump-to-turn="jumpToTurn"
      />
    </ElDrawer>

    <ElDialog v-model="showGuide" class="guide-dialog" title="使用指南" width="min(520px, calc(100vw - 32px))">
      <ul class="guide-list">
        <li><strong>查资料</strong><span>输入酒庄或酒款名称，回答下方可展开查看资料来源。</span></li>
        <li><strong>按条件选酒</strong><span>在问题里说明预算、容量或品种，例如“300 元以下的干红”。</span></li>
        <li><strong>连续追问</strong><span>可以说“继续列出”或“第二款多少钱”，新建对话会清空当前上下文。</span></li>
        <li v-if="health === 'demo'"><strong>离线演示</strong><span>支持已收录的酒庄和产品资料，语义知识问答需要连接相应服务。</span></li>
      </ul>
      <template #footer><ElButton type="primary" @click="showGuide = false">关闭指南</ElButton></template>
    </ElDialog>
  </div>
</template>
