import { defineStore } from 'pinia'
import { ref } from 'vue'

export const useUiStore = defineStore('ui', () => {
  const mobileMenuOpen = ref(false)
  const adminSidebarOpen = ref(false)
  // 统一路由分包错误状态：{ seq, message, targetPath, attempts, retrying }
  const routeChunkError = ref(null)
  let chunkErrorSeq = 0

  function recordRouteChunkError({ message = '', targetPath = '' } = {}) {
    const prev = routeChunkError.value
    const resolvedTarget = targetPath || prev?.targetPath || ''
    const isSameTarget = Boolean(prev && prev.targetPath === resolvedTarget)
    chunkErrorSeq += 1
    routeChunkError.value = {
      seq: chunkErrorSeq,
      message: String(message || ''),
      targetPath: resolvedTarget,
      attempts: isSameTarget ? (prev.attempts || 0) + 1 : 1,
      retrying: false
    }
    return routeChunkError.value
  }

  function startRouteRetry() {
    const current = routeChunkError.value
    if (!current || current.retrying) return null
    routeChunkError.value = {
      ...current,
      retrying: true
    }
    return {
      seq: current.seq,
      targetPath: current.targetPath || '/'
    }
  }

  function finishRouteRetry(expectedSeq) {
    const current = routeChunkError.value
    if (!current || current.seq !== expectedSeq) return
    routeChunkError.value = {
      ...current,
      retrying: false
    }
  }

  function clearRouteChunkError(expectedSeq = null) {
    if (expectedSeq !== null && routeChunkError.value?.seq !== expectedSeq) {
      return false
    }
    routeChunkError.value = null
    return true
  }

  function toggleMobileMenu() {
    mobileMenuOpen.value = !mobileMenuOpen.value
  }

  function closeAllDrawers() {
    mobileMenuOpen.value = false
    adminSidebarOpen.value = false
  }

  return {
    mobileMenuOpen,
    adminSidebarOpen,
    routeChunkError,
    recordRouteChunkError,
    startRouteRetry,
    finishRouteRetry,
    clearRouteChunkError,
    toggleMobileMenu,
    closeAllDrawers
  }
})
