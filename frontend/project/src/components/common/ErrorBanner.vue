<template>
  <div class="pbd-error-banner" role="alert">
    <div class="error-icon">
      <AppIcon name="alert" :size="18" />
    </div>
    <div class="error-content">
      <div class="error-title">{{ title }}</div>
      <div v-if="message" class="error-msg">{{ message }}</div>
      <div v-if="code || traceId" class="error-meta">
        <span v-if="code">错误码：{{ code }}</span>
        <span v-if="traceId">追踪号：{{ traceId }}</span>
      </div>
    </div>
    <div v-if="retryable || $slots.actions" class="error-actions">
      <slot name="actions">
        <el-button v-if="retryable" size="small" @click="$emit('retry')">
          <AppIcon name="refresh" :size="14" style="margin-right: 4px" />
          重试
        </el-button>
      </slot>
    </div>
  </div>
</template>

<script setup>
import AppIcon from './AppIcon.vue'

defineProps({
  title: { type: String, default: '请求失败' },
  message: { type: String, default: '' },
  code: { type: String, default: '' },
  traceId: { type: String, default: '' },
  retryable: { type: Boolean, default: true }
})

defineEmits(['retry'])
</script>

<style scoped>
.pbd-error-banner {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 14px 16px;
  border-radius: var(--pbd-radius-md);
  background: var(--pbd-danger-soft);
  border: 1px solid var(--pbd-danger-border);
  color: var(--pbd-text);
}

.error-icon {
  color: var(--pbd-danger);
  margin-top: 2px;
}

.error-content {
  flex: 1;
  min-width: 0;
}

.error-title {
  font-size: 14px;
  font-weight: 600;
  color: #991b1b;
}

.error-msg {
  margin-top: 4px;
  font-size: 13px;
  color: var(--pbd-text-secondary);
  word-break: break-word;
}

.error-meta {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12px;
  color: var(--pbd-text-muted);
  font-family: var(--pbd-font-mono);
}

.error-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

@media (max-width: 640px) {
  .pbd-error-banner {
    flex-direction: column;
  }
}
</style>
