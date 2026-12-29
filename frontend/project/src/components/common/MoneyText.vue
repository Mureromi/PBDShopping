<template>
  <span class="pbd-money pbd-tabular" :class="[`size-${size}`, { muted }]">
    <span class="currency">¥</span><span class="integer">{{ parts.int }}</span><span class="decimal">.{{ parts.dec }}</span>
  </span>
</template>

<script setup>
import { computed } from 'vue'
import { formatYuan, formatYuanFromCents } from '@/utils/money'

const props = defineProps({
  amount: { type: [String, Number], default: null },
  cents: { type: Number, default: null },
  size: { type: String, default: 'md' }, // sm | md | lg | xl
  muted: { type: Boolean, default: false }
})

const parts = computed(() => {
  const formatted =
    props.cents !== null && props.cents !== undefined
      ? formatYuanFromCents(props.cents, { withSymbol: false })
      : formatYuan(props.amount ?? 0, { withSymbol: false })
  const [int, dec = '00'] = formatted.split('.')
  return { int, dec }
})
</script>

<style scoped>
.pbd-money {
  display: inline-flex;
  align-items: baseline;
  color: var(--pbd-brand);
  font-weight: 700;
  white-space: nowrap;
  letter-spacing: -0.01em;
}

.pbd-money.muted {
  color: var(--pbd-text-secondary);
  font-weight: 600;
}

.currency {
  font-size: 0.78em;
  margin-right: 1px;
}

.decimal {
  font-size: 0.82em;
}

.size-sm {
  font-size: 13px;
}

.size-md {
  font-size: 16px;
}

.size-lg {
  font-size: 20px;
}

.size-xl {
  font-size: 26px;
}
</style>
