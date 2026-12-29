<template>
  <StatusTag :tone="tone" :label="label" />
</template>

<script setup>
import { computed } from 'vue'
import StatusTag from './StatusTag.vue'

const props = defineProps({
  available: { type: Number, default: 0 },
  inStock: { type: Boolean, default: true },
  isActive: { type: Boolean, default: true },
  showCount: { type: Boolean, default: true }
})

const tone = computed(() => {
  if (!props.isActive) return 'neutral'
  if (!props.inStock || props.available <= 0) return 'danger'
  if (props.available <= 5) return 'warning'
  return 'success'
})

const label = computed(() => {
  if (!props.isActive) return '已下架'
  if (!props.inStock || props.available <= 0) return '暂时缺货'
  return props.showCount ? `可售 ${props.available} 件` : '有货'
})
</script>
