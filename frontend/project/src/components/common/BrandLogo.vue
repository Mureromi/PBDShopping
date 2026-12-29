<template>
  <span class="pbd-brand-logo" :class="[`size-${size}`, { inverted }]">
    <span class="brand-mark" aria-hidden="true">拼</span>
    <span v-if="!iconOnly" class="brand-text">
      <strong class="brand-name">{{ name }}</strong>
      <span v-if="subtitle" class="brand-sub">{{ subtitle }}</span>
    </span>
  </span>
</template>

<script setup>
defineProps({
  name: { type: String, default: '拼宝东' },
  subtitle: { type: String, default: '' },
  size: { type: String, default: 'md' }, // sm | md | lg
  inverted: { type: Boolean, default: false },
  iconOnly: { type: Boolean, default: false }
})
</script>

<style scoped>
.pbd-brand-logo {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  line-height: 1.1;
  user-select: none;
}

.brand-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border-radius: 9px;
  background: var(--pbd-brand);
  color: #ffffff;
  font-size: 17px;
  font-weight: 700;
  letter-spacing: -0.02em;
  flex-shrink: 0;
}

.brand-text {
  display: inline-flex;
  flex-direction: column;
  gap: 2px;
}

.brand-name {
  font-size: 18px;
  font-weight: 700;
  color: var(--pbd-text);
  letter-spacing: 0.02em;
}

.brand-sub {
  font-size: 11px;
  color: var(--pbd-text-muted);
  font-weight: 400;
  letter-spacing: 0.01em;
}

.size-sm .brand-mark {
  width: 28px;
  height: 28px;
  font-size: 14px;
  border-radius: 7px;
}

.size-sm .brand-name {
  font-size: 15px;
}

.size-lg .brand-mark {
  width: 42px;
  height: 42px;
  font-size: 21px;
  border-radius: 11px;
}

.size-lg .brand-name {
  font-size: 22px;
}

.inverted .brand-mark {
  background: #ffffff;
  color: var(--pbd-brand);
}

.inverted .brand-name {
  color: #ffffff;
}

.inverted .brand-sub {
  color: rgba(255, 255, 255, 0.8);
}
</style>
