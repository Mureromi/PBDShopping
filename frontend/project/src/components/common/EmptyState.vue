<template>
  <div class="pbd-empty">
    <div class="empty-icon">
      <AppIcon :name="icon" :size="28" :stroke-width="1.5" />
    </div>
    <h3 class="empty-title">{{ title }}</h3>
    <p v-if="description" class="empty-desc">{{ description }}</p>
    <div v-if="$slots.default" class="empty-actions">
      <slot />
    </div>
  </div>
</template>

<script setup>
import AppIcon from './AppIcon.vue'

defineProps({
  icon: { type: String, default: 'info' },
  title: { type: String, default: '暂无内容' },
  description: { type: String, default: '' }
})
</script>

<style scoped>
.pbd-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  padding: 40px 20px;
  color: var(--pbd-text-muted);
}

.empty-icon {
  width: 56px;
  height: 56px;
  border-radius: 50%;
  background: var(--pbd-surface-muted);
  color: var(--pbd-text-subtle);
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 14px;
}

.empty-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--pbd-text);
}

.empty-desc {
  margin: 6px 0 0;
  font-size: 13px;
  max-width: 380px;
  line-height: 1.6;
}

.empty-actions {
  margin-top: 16px;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: center;
}
</style>
