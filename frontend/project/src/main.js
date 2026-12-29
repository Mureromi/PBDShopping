import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import '@/styles/tokens.css'
import '@/styles/global.css'

import App from './App.vue'
import router from './router'
import { setAuthMetaProvider, setSessionMismatchHandler, setUnauthorizedHandler } from '@/api/client'
import { useAuthStore } from '@/stores/auth'

const app = createApp(App)
const pinia = createPinia()

app.use(pinia)
app.use(router)
app.use(ElementPlus)

// 严格从 authStore 提供当前请求会话快照，禁止静默回退共享 localStorage
setAuthMetaProvider(() => {
  const authStore = useAuthStore(pinia)
  return {
    epoch: authStore.sessionEpoch,
    token: authStore.token || '',
    username: authStore.user?.username || authStore.storedUsernameHint || ''
  }
})

// 共享认证被其他标签页变更时，立即中止旧会话请求并切换重新核验
setSessionMismatchHandler(info => {
  const authStore = useAuthStore(pinia)
  authStore.handleSharedAuthMismatch(info)
})

// 统一处理当前身份的明确 401（立即清除受保护内容；导购页保留登录入口，受保护路由跳登录）
setUnauthorizedHandler((_error, meta) => {
  const authStore = useAuthStore(pinia)
  const applied = authStore.handleUnauthorized(meta, '登录已过期或失效，请重新登录')
  if (!applied) return
  const current = router.currentRoute.value
  if (current?.meta?.requiresAuth) {
    router
      .push({ path: '/login', query: { redirect: current.fullPath } })
      .catch(() => {})
  }
})

// 监听跨标签页登录、退出与切换账号，及切回前台时的身份一致性核对
window.addEventListener('storage', event => {
  const authStore = useAuthStore(pinia)
  authStore.syncFromStorageEvent(event)
})

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') {
    const authStore = useAuthStore(pinia)
    authStore.checkSharedAuthConsistency()
  }
})

app.mount('#app')