<template>
  <span class="pbd-status-tag" :class="`tone-${resolvedTone}`">
    <slot>{{ resolvedLabel }}</slot>
  </span>
</template>

<script setup>
import { computed } from 'vue'
import { getOrderStatusMeta } from '@/utils/constants'

const props = defineProps({
  status: { type: String, default: '' },
  tone: { type: String, default: '' }, // success | warning | danger | info | brand | neutral
  label: { type: String, default: '' }
})

const meta = computed(() => (props.status ? getOrderStatusMeta(props.status) : null))
const resolvedLabel = computed(() => props.label || meta.value?.label || '')
const resolvedTone = computed(() => props.tone || meta.value?.type || 'neutral')
</script>

<style scoped>
.pbd-status-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: var(--pbd-radius-sm);
  font-size: 12px;
  font-weight: 500;
  line-height: 1.5;
  white-space: nowrap;
  border: 1px solid transparent;
}

.tone-success {
  color: var(--pbd-success);
  background: var(--pbd-success-soft);
  border-color: var(--pbd-success-border);
}

.tone-warning {
  color: var(--pbd-warning);
  background: var(--pbd-warning-soft);
  border-color: var(--pbd-warning-border);
}

.tone-danger {
  color: var(--pbd-danger);
  background: var(--pbd-danger-soft);
  border-color: var(--pbd-danger-border);
}

.tone-info {
  color: var(--pbd-info);
  background: var(--pbd-info-soft);
  border-color: var(--pbd-info-border);
}

.tone-brand {
  color: var(--pbd-brand);
  background: var(--pbd-brand-soft);
  border-color: var(--pbd-brand-border);
}

.tone-neutral {
  color: var(--pbd-text-secondary);
  background: var(--pbd-surface-muted);
  border-color: var(--pbd-border);
}
</style>
