import { createRouter, createWebHistory } from 'vue-router'
import { demoRoutes } from '@demo-routes'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { useUiStore } from '@/stores/ui'
import { IS_LOCAL_DEMO_MODE } from '@/utils/constants'
import { isChunkLoadError } from '@/utils/chunkError'
import LoginView from '@/views/LoginView.vue'

const routes = [
  {
    path: '/',
    redirect: '/products'
  },
  {
    path: '/login',
    name: 'Login',
    component: LoginView,
    meta: { title: '登录' }
  },
  {
    path: '/',
    component: () => import('@/layouts/MallLayout.vue'),
    children: [
      {
        path: 'products',
        name: 'Products',
        component: () => import('@/views/Buyer/ProductList.vue'),
        meta: { isDemo: IS_LOCAL_DEMO_MODE, title: '商城首页' }
      },
      {
        path: 'product/:id',
        name: 'ProductDetail',
        component: () => import('@/views/Buyer/ProductDetail.vue'),
        props: true,
        meta: { isDemo: IS_LOCAL_DEMO_MODE, title: '商品详情' }
      },
      {
        path: 'cart',
        name: 'Cart',
        component: () => import('@/views/Buyer/CartView.vue'),
        meta: { requiresAuth: true, isDemo: IS_LOCAL_DEMO_MODE, title: '我的购物车' }
      },
      {
        path: 'checkout',
        name: 'Checkout',
        component: () => import('@/views/Buyer/CheckoutView.vue'),
        meta: { requiresAuth: true, isDemo: IS_LOCAL_DEMO_MODE, title: '确认订单' }
      },
      {
        path: 'orders',
        name: 'Orders',
        component: () => import('@/views/Buyer/OrdersView.vue'),
        meta: { requiresAuth: true, isDemo: IS_LOCAL_DEMO_MODE, title: '我的订单' }
      },
      {
        path: 'orders/:orderRef',
        name: 'OrderDetail',
        component: () => import('@/views/Buyer/OrderDetailView.vue'),
        props: true,
        meta: { requiresAuth: true, isDemo: IS_LOCAL_DEMO_MODE, title: '订单详情' }
      }
    ]
  },
  {
    path: '/admin',
    component: () => import('@/layouts/AdminLayout.vue'),
    meta: { requiresAuth: true, role: 'admin' },
    children: [
      {
        path: '',
        redirect: '/admin/reconcile'
      },
      {
        path: 'reconcile',
        name: 'AdminReconcile',
        component: () => import('@/views/Admin/AdminPlaceholderView.vue'),
        meta: { requiresAuth: true, role: 'admin', title: '库存与交易对账' }
      },
      {
        path: 'search-index',
        name: 'AdminSearchIndex',
        component: () => import('@/views/Admin/AdminPlaceholderView.vue'),
        meta: { requiresAuth: true, role: 'admin', title: '检索引擎状态' }
      }
    ]
  },
  ...demoRoutes,
  {
    path: '/:pathMatch(.*)*',
    name: 'NotFound',
    component: () => import('@/views/NotFoundView.vue'),
    meta: { title: '页面未找到' }
  }
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior(to, from, savedPosition) {
    if (savedPosition) return savedPosition
    if (to.path === from.path) return false
    return { top: 0 }
  }
})

router.beforeEach(async to => {
  const authStore = useAuthStore()
  const uiStore = useUiStore()
  uiStore.closeAllDrawers()

  if (to.meta.requiresAuth) {
    const me = await authStore.hydrate()
    if (!me) {
      // 临时网络故障 / 5xx 不清会话、不误跳登录页
      if (authStore.isTemporarilyUnavailable) {
        return true
      }
      return {
        path: '/login',
        query: { redirect: to.fullPath }
      }
    }
    if (to.meta.role && me.role !== to.meta.role) {
      ElMessage.warning('无权访问该管理页面，已返回商城前台')
      return { path: '/products' }
    }
  } else if (authStore.hasStoredToken && !authStore.hydrated && !authStore.isTemporarilyUnavailable) {
    authStore.hydrate().catch(() => {})
  }

  return true
})

router.afterEach((to, _from, failure) => {
  const title = to.meta?.title ? `${to.meta.title} - 拼宝东商城` : '拼宝东商城'
  document.title = title
  // 仅当导航真正完成且无取消/中止/失败时，清除旧分包错误遮罩
  if (!failure) {
    useUiStore().clearRouteChunkError()
  }
})

// 唯一分包错误写入入口，避免与重试弹窗重复计数；非分包错误继续保持默认上报
router.onError((error, to) => {
  if (isChunkLoadError(error)) {
    useUiStore().recordRouteChunkError({
      message: String(error?.message || ''),
      targetPath: to?.fullPath || ''
    })
  }
})

export default router