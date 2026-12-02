<script setup>
import { ArrowDown, ArrowRight, Goblet, Link, RefreshLeft } from '@element-plus/icons-vue'
import DOMPurify from 'dompurify'
import { ElButton } from 'element-plus'
import MarkdownIt from 'markdown-it'
import { computed } from 'vue'

const props = defineProps({
  turn: { type: Object, required: true },
  latest: { type: Boolean, required: true },
  pending: { type: Boolean, required: true },
})

defineEmits(['ask', 'retry', 'new-conversation'])

const markdown = new MarkdownIt({ html: false, breaks: true })
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3 })
const statusLabels = { empty: '暂无结果', clarification: '需要补充', not_ready: '功能尚未就绪', error: '查询异常' }
const colors = { red: '红葡萄酒', white: '白葡萄酒', rose: '桃红葡萄酒' }
const sweetness = { dry: '干型', semi_dry: '半干型', semi_sweet: '半甜型', sweet: '甜型' }
const evidenceForms = { collector_summary: '采集摘要', search_snippet: '检索摘要', public_web: '公开网页', unknown: '资料形式未标注' }
const answer = computed(() => props.turn.result?.answer)
const isProductList = computed(() => answer.value?.intent === 'filter' && answer.value?.status === 'ok')
const sources = computed(() =>
  (answer.value?.sources ?? []).map((source) => ({ ...source, href: sourceHref(source.url) })),
)
const body = computed(() =>
  DOMPurify.sanitize(markdown.render(answer.value?.text ?? ''), {
    ALLOWED_TAGS: ['p', 'br', 'strong', 'em', 'ul', 'ol', 'li', 'blockquote', 'pre', 'code', 'hr', 'h1', 'h2', 'h3', 'h4'],
    ALLOWED_ATTR: ['start'],
  }),
)

function productType(product) {
  if (product.sweetness === 'dry' && product.color === 'red') return '干红'
  if (product.sweetness === 'dry' && product.color === 'white') return '干白'
  return [colors[product.color], sweetness[product.sweetness]].filter(Boolean).join(' · ')
}

function productVintage(product) {
  if (product.vintage_status === 'specified' && product.vintage != null) {
    return product.record_scope === 'specific_variant' ? `${product.vintage} 年` : `记录年份 ${product.vintage}`
  }
  return product.vintage_status === 'non_vintage' ? 'NV' : ''
}

function sourceHref(url) {
  try {
    const parsed = new URL(url)
    return ['http:', 'https:'].includes(parsed.protocol) ? parsed.href : null
  } catch {
    return null
  }
}
</script>

<template>
  <article class="turn">
    <div class="user-message">{{ turn.question }}</div>
    <div class="assistant">
      <span class="assistant-avatar" aria-hidden="true"><Goblet /></span>
      <div class="answer-card" :aria-busy="!turn.failure && !answer">
        <div class="answer-heading">
          <strong>问答助手</strong>
          <span v-if="turn.failure" class="answer-status">请求未完成</span>
          <span v-else-if="statusLabels[answer?.status]" class="answer-status">
            {{ statusLabels[answer.status] }}
          </span>
        </div>

        <div v-if="turn.failure" class="answer-feedback">
          <p role="alert">{{ turn.failure.message }}</p>
          <ElButton
            v-if="turn.failure.code === 'conversation_expired'"
            plain
            @click="$emit('new-conversation')"
          >
            新建对话
          </ElButton>
          <ElButton v-else plain :icon="RefreshLeft" @click="$emit('retry')">重试本轮</ElButton>
        </div>

        <div v-else-if="!answer" class="answer-loading" role="status">
          <span class="loading-dots" aria-hidden="true"><i></i><i></i><i></i></span>
          正在查询资料…
        </div>

        <template v-else>
          <div v-if="isProductList" class="product-results">
            <div class="product-results-heading">
              <h2>符合条件的酒款</h2>
              <span>本轮 {{ answer.products.length }} 款</span>
            </div>
            <ol class="products" aria-label="符合条件的酒款">
              <li v-for="(product, index) in answer.products" :key="product.product_id" class="product">
                <div class="product-top">
                  <span class="product-index">第 {{ index + 1 }} 款</span>
                  <span v-if="productType(product)" class="product-type">{{ productType(product) }}</span>
                </div>
                <h3>{{ product.name }}</h3>
                <p class="product-winery">{{ product.winery_name }}</p>
                <ul class="product-specs">
                  <li v-if="productVintage(product)">{{ productVintage(product) }}</li>
                  <li v-if="product.volume_ml">{{ number.format(product.volume_ml) }} mL</li>
                  <li v-if="product.alcohol_pct_vol != null">{{ number.format(product.alcohol_pct_vol) }}% vol</li>
                  <li v-for="grape in product.grape_varieties" :key="grape.entity_id">
                    {{ grape.name }}<template v-if="grape.proportion_pct != null"> {{ number.format(grape.proportion_pct) }}%</template>
                  </li>
                </ul>
                <div class="product-price">
                  <template v-if="product.eligible_price">
                    <strong>¥{{ number.format(product.eligible_price.amount_min) }}</strong>
                    <span>已核验单瓶报价</span>
                  </template>
                  <template v-else-if="product.display_price">
                    <strong>¥{{ number.format(product.display_price.amount) }}</strong>
                    <span>生成展示价，非实时零售价</span>
                  </template>
                  <span v-else>价格未核验</span>
                </div>
              </li>
            </ol>
          </div>
          <div v-else class="answer-prose" v-html="body"></div>

          <ul v-if="answer.notices.length" class="answer-notices">
            <li v-for="notice in answer.notices" :key="notice">{{ notice }}</li>
          </ul>

          <details v-if="sources.length" class="answer-sources">
            <summary>
              <Link aria-hidden="true" />
              <span>资料来源 · {{ sources.length }}</span>
              <ArrowDown class="source-chevron" aria-hidden="true" />
            </summary>
            <ul>
              <li v-for="source in sources" :key="source.source_id">
                <span class="source-id">{{ source.source_id }}</span>
                <div>
                  <a v-if="source.href" :href="source.href" target="_blank" rel="noopener noreferrer">{{ source.title }}</a>
                  <span v-else>{{ source.title }}</span>
                  <small class="source-form">{{ evidenceForms[source.evidence_form] ?? source.evidence_form }}</small>
                  <small v-if="source.retrieved_at" class="source-form">检索于 {{ source.retrieved_at }}</small>
                </div>
              </li>
            </ul>
          </details>

          <div v-if="latest && (turn.result.has_more || isProductList)" class="follow-ups" aria-label="继续提问">
            <ElButton
              v-if="turn.result.has_more"
              plain
              :disabled="pending"
              @click="$emit('ask', '下一页')"
            >
              继续列出 <ArrowRight aria-hidden="true" />
            </ElButton>
            <ElButton v-if="isProductList" plain :disabled="pending" @click="$emit('ask', '第一款多少钱？')">第一款多少钱？</ElButton>
          </div>
        </template>
      </div>
    </div>
  </article>
</template>
