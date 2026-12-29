<template>
  <article
    class="product-card"
    :class="{ 'is-oos': !product.inStock, 'is-compact': compact }"
    role="button"
    tabindex="0"
    :aria-label="`查看商品：${product.productName}`"
    @click="handleSelect"
    @keydown.enter.prevent="handleSelect"
    @keydown.space.prevent="handleSelect"
  >
    <div class="card-media">
      <SafeImage
        :src="firstImage"
        :alt="product.productName"
        ratio="1 / 1"
        fit="contain"
      />
      <StockBadge
        v-if="!product.inStock || product.available <= 5"
        class="media-stock"
        :available="product.available"
        :in-stock="product.inStock"
        :is-active="product.isActive !== false"
        :show-count="false"
      />
    </div>

    <div class="card-body">
      <div class="card-meta">
        <span class="cat-label">{{ product.categoryName || '精选商品' }}</span>
        <span v-if="showId" class="id-label">#{{ product.productId }}</span>
      </div>

      <h3 class="card-title">{{ product.productName }}</h3>

      <p v-if="!compact" class="card-desc">{{ product.description || '品质优选，点击查看商品详情与规格说明' }}</p>

      <div v-if="showEvidence && evidenceLabels.length > 0" class="card-evidence">
        <span
          v-for="(label, idx) in evidenceLabels"
          :key="idx"
          class="evidence-pill"
        >
          {{ label }}
        </span>
      </div>

      <div class="card-footer">
        <MoneyText :amount="product.price" :size="compact ? 'sm' : 'md'" />
        <span class="stock-note pbd-tabular" :class="{ out: !product.inStock }">
          {{ product.inStock ? `可售 ${product.available} 件` : '暂时缺货' }}
        </span>
      </div>
    </div>
  </article>
</template>

<script setup>
import { computed } from 'vue'
import SafeImage from '@/components/common/SafeImage.vue'
import StockBadge from '@/components/common/StockBadge.vue'
import MoneyText from '@/components/common/MoneyText.vue'

const props = defineProps({
  product: { type: Object, required: true },
  compact: { type: Boolean, default: false },
  showEvidence: { type: Boolean, default: false },
  showId: { type: Boolean, default: false }
})

const emit = defineEmits(['select'])

const firstImage = computed(() => {
  const imgs = Array.isArray(props.product.images) ? props.product.images : []
  const valid = imgs.find(img => typeof img === 'string' && img.trim() !== '')
  return valid || ''
})

const evidenceLabels = computed(() => {
  const raw = Array.isArray(props.product.evidence) ? props.product.evidence : []
  const map = {
    name: '匹配名称',
    description: '匹配描述',
    category: '匹配分类',
    spec: '匹配规格',
    semantic: '相关推荐'
  }
  const seen = new Set()
  const out = []
  for (const ev of raw) {
    const label = map[ev?.field] || ''
    if (label && !seen.has(label)) {
      seen.add(label)
      out.push(label)
    }
  }
  return out.slice(0, 2)
})

function handleSelect() {
  emit('select', props.product.productId)
}
</script>

<style scoped>
.product-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-md);
  overflow: hidden;
  cursor: pointer;
  transition: border-color 0.16s ease, box-shadow 0.16s ease, transform 0.16s ease;
}

.product-card:hover {
  border-color: var(--pbd-brand-border);
  box-shadow: var(--pbd-shadow-sm);
  transform: translateY(-2px);
}

.product-card:focus-visible {
  outline: 2px solid var(--pbd-brand);
  outline-offset: 2px;
  border-color: var(--pbd-brand);
  box-shadow: var(--pbd-shadow-sm);
}

.product-card.is-oos .card-media {
  opacity: 0.78;
}

.card-media {
  position: relative;
  width: 100%;
  background: var(--pbd-surface-subtle);
  border-bottom: 1px solid var(--pbd-border);
}

.card-media :deep(.safe-image) {
  border-radius: 0;
  background: #ffffff;
}

.card-media :deep(.fit-contain) {
  padding: 10px;
}

.media-stock {
  position: absolute;
  top: 8px;
  right: 8px;
}

.card-body {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-width: 0;
  padding: 12px 12px 13px;
}

.card-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-bottom: 6px;
  min-width: 0;
}

.cat-label {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  font-weight: 500;
  color: var(--pbd-text-muted);
  background: var(--pbd-surface-muted);
  padding: 2px 7px;
  border-radius: 4px;
}

.id-label {
  font-size: 11px;
  color: var(--pbd-text-subtle);
  font-family: var(--pbd-font-mono);
  flex-shrink: 0;
}

.card-title {
  margin: 0 0 6px;
  font-size: 14px;
  font-weight: 600;
  line-height: 1.42;
  color: var(--pbd-text);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  min-height: calc(14px * 1.42 * 2);
}

.card-desc {
  margin: 0 0 8px;
  font-size: 12px;
  line-height: 1.48;
  color: var(--pbd-text-muted);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.card-evidence {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-bottom: 8px;
}

.evidence-pill {
  font-size: 11px;
  color: var(--pbd-success);
  background: var(--pbd-success-soft);
  border: 1px solid var(--pbd-success-border);
  border-radius: 4px;
  padding: 1px 6px;
  line-height: 1.4;
}

.card-footer {
  margin-top: auto;
  padding-top: 6px;
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
}

.stock-note {
  font-size: 11px;
  color: var(--pbd-text-muted);
  white-space: nowrap;
  flex-shrink: 0;
}

.stock-note.out {
  color: var(--pbd-danger);
}

.product-card.is-compact .card-body {
  padding: 10px;
}

.product-card.is-compact .card-title {
  font-size: 13px;
  min-height: calc(13px * 1.42 * 2);
}

@media (max-width: 639px) {
  .card-media :deep(.fit-contain) {
    padding: 8px;
  }

  .card-body {
    padding: 10px 10px 11px;
  }

  .card-title {
    font-size: 13px;
    min-height: calc(13px * 1.4 * 2);
  }

  .card-desc {
    display: none;
  }

  .card-footer {
    flex-wrap: wrap;
    row-gap: 2px;
  }

  .stock-note {
    font-size: 10.5px;
  }
}
</style>
