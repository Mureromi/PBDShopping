<template>
  <!-- 活跃分包加载错误弹窗 -->
  <div v-if="uiStore.routeChunkError" class="chunk-error-overlay" role="alertdialog" aria-modal="true">
    <div class="chunk-error-card">
      <div class="chunk-icon">
        <AppIcon name="alert" :size="26" />
      </div>
      <h2>页面资源加载失败</h2>
      <p class="chunk-desc">
        可能因版本更新或网络波动导致当前页面脚本未能载入。请点击重试，或刷新页面获取最新资源。
      </p>
      <p v-if="(uiStore.routeChunkError.attempts || 1) > 1" class="chunk-retry-note">
        已尝试加载 {{ uiStore.routeChunkError.attempts }} 次，仍未成功，请确认网络或服务状态后重试。
      </p>
      <div v-if="uiStore.routeChunkError.targetPath" class="chunk-meta">
        目标页面：<code>{{ uiStore.routeChunkError.targetPath }}</code>
      </div>
      <div class="chunk-actions">
        <el-button type="primary" :loading="uiStore.routeChunkError.retrying" @click="retryNavigation">重试加载</el-button>
        <el-button @click="reloadPage">刷新页面</el-button>
        <el-button text @click="dismissError">关闭</el-button>
      </div>
    </div>
  </div>

  <!-- 首次直访分包失败并关闭弹窗后，提供非白屏恢复入口 -->
  <div v-else-if="isColdLoadEmpty" class="cold-load-fallback" role="region" aria-label="页面恢复入口">
    <div class="chunk-error-card">
      <div class="chunk-icon">
        <AppIcon name="alert" :size="26" />
      </div>
      <h2>当前页面尚未完成加载</h2>
      <p class="chunk-desc">
        首次访问时资源未能成功载入。您可以重新加载当前目标页面，或返回商城首页继续浏览。
      </p>
      <div v-if="lastFailedTarget" class="chunk-meta">
        目标页面：<code>{{ lastFailedTarget }}</code>
      </div>
      <div class="chunk-actions">
        <el-button type="primary" @click="retryFromFallback">重新加载</el-button>
        <el-button @click="goHome">返回商城首页</el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { isNavigationFailure, NavigationFailureType, useRoute, useRouter } from 'vue-router'
import { useUiStore } from '@/stores/ui'
import { isChunkLoadError } from '@/utils/chunkError'
import AppIcon from './AppIcon.vue'

const route = useRoute()
const router = useRouter()
const uiStore = useUiStore()
const lastFailedTarget = ref('')

watch(
  () => uiStore.routeChunkError?.targetPath,
  val => {
    if (val) lastFailedTarget.value = val
  },
  { immediate: true }
)

const isColdLoadEmpty = computed(() => Boolean(lastFailedTarget.value) && route.matched.length === 0)

async function retryNavigation() {
  const ctx = uiStore.startRouteRetry()
  if (!ctx) return
  try {
    const failure = await router.push(ctx.targetPath)
    // 若用户已在重试期间切换到新页面并产生新错误，忽略本次旧重试结果
    if (uiStore.routeChunkError && uiStore.routeChunkError.seq !== ctx.seq) {
      return
    }
    if (isNavigationFailure(failure)) {
      if (
        isNavigationFailure(failure, NavigationFailureType.duplicated) &&
        route.matched.length > 0 &&
        route.fullPath === ctx.targetPath
      ) {
        uiStore.clearRouteChunkError(ctx.seq)
      }
      // aborted / cancelled 不覆盖或误删其他页面的错误状态
      return
    }
    uiStore.clearRouteChunkError(ctx.seq)
  } catch (err) {
    // 分包加载错误已由 router.onError 统一记录并递增 attempts，此处不再重复计数
    if (isChunkLoadError(err)) {
      return
    }
    if (uiStore.routeChunkError?.seq === ctx.seq) {
      uiStore.clearRouteChunkError(ctx.seq)
    }
    throw err
  } finally {
    uiStore.finishRouteRetry(ctx.seq)
  }
}

function dismissError() {
  if (uiStore.routeChunkError?.targetPath) {
    lastFailedTarget.value = uiStore.routeChunkError.targetPath
  }
  uiStore.clearRouteChunkError()
}

function reloadPage() {
  const target = uiStore.routeChunkError?.targetPath || lastFailedTarget.value
  uiStore.clearRouteChunkError()
  if (target) {
    window.location.assign(target)
  } else {
    window.location.reload()
  }
}

async function retryFromFallback() {
  const target = lastFailedTarget.value || window.location.pathname + window.location.search
  if (!target) {
    window.location.reload()
    return
  }
  try {
    await router.push(target)
  } catch (err) {
    if (!isChunkLoadError(err)) throw err
  }
}

function goHome() {
  lastFailedTarget.value = ''
  uiStore.clearRouteChunkError()
  router.push('/products').catch(err => {
    if (!isChunkLoadError(err)) throw err
  })
}
</script>

<style scoped>
.chunk-error-overlay {
  position: fixed;
  inset: 0;
  z-index: 200;
  background: rgba(17, 24, 39, 0.45);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}

.cold-load-fallback {
  min-height: 100vh;
  background: var(--pbd-bg);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}

.chunk-error-card {
  width: 100%;
  max-width: 420px;
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-lg);
  padding: 28px 24px;
  text-align: center;
  box-shadow: var(--pbd-shadow-md);
}

.chunk-icon {
  width: 52px;
  height: 52px;
  border-radius: 50%;
  background: var(--pbd-brand-soft);
  color: var(--pbd-brand);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 12px;
}

.chunk-error-card h2 {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
  color: var(--pbd-text);
}

.chunk-desc {
  margin: 10px 0 0;
  font-size: 13px;
  color: var(--pbd-text-secondary);
  line-height: 1.6;
}

.chunk-retry-note {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--pbd-warning);
  font-weight: 500;
}

.chunk-meta {
  margin-top: 12px;
  padding: 8px 10px;
  border-radius: var(--pbd-radius-sm);
  background: var(--pbd-surface-subtle);
  border: 1px solid var(--pbd-border);
  font-size: 12px;
  color: var(--pbd-text-muted);
  word-break: break-all;
}

.chunk-actions {
  margin-top: 20px;
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
}
</style>
