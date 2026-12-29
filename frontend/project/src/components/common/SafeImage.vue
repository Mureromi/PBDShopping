<template>
  <div class="safe-image" :style="{ aspectRatio: ratio }">
    <img
      :src="resolvedSrc"
      :alt="alt"
      :loading="lazy ? 'lazy' : 'eager'"
      class="safe-image-el"
      :class="`fit-${fit}`"
      @error="handleError"
    />
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { formatImageUrl, PLACEHOLDER_PRODUCT_IMAGE } from '@/utils/media'

const props = defineProps({
  src: { type: String, default: '' },
  alt: { type: String, default: '商品图片' },
  ratio: { type: String, default: '1 / 1' },
  fit: { type: String, default: 'contain' }, // contain | cover
  lazy: { type: Boolean, default: true }
})

const broken = ref(false)

watch(
  () => props.src,
  () => {
    broken.value = false
  }
)

const resolvedSrc = computed(() => {
  if (broken.value) return PLACEHOLDER_PRODUCT_IMAGE
  const formatted = formatImageUrl(props.src)
  return formatted || PLACEHOLDER_PRODUCT_IMAGE
})

function handleError() {
  if (!broken.value) broken.value = true
}
</script>

<style scoped>
.safe-image {
  width: 100%;
  background: var(--pbd-surface-subtle);
  border-radius: var(--pbd-radius-md);
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
}

.safe-image-el {
  width: 100%;
  height: 100%;
  display: block;
}

.fit-contain {
  object-fit: contain;
  padding: 6px;
}

.fit-cover {
  object-fit: cover;
}
</style>
