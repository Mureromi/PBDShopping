<template>
  <div class="mall-layout">
    <!-- 顶部极简工具条 -->
    <div class="utility-bar">
      <div class="pbd-container utility-inner">
        <div class="utility-left">
          <span class="utility-tagline">拼宝东 · 品质严选，智能好物</span>
          <span v-if="isLocalDemo" class="demo-pill">本地模拟交易环境</span>
        </div>
        <div class="utility-right">
          <template v-if="authStore.isAuthenticated">
            <router-link v-if="authStore.isAdmin" to="/admin" class="utility-link">
              管理后台
            </router-link>
            <span class="utility-user">
              <span class="user-initial">{{ userInitial }}</span>
              <span class="user-name">{{ authStore.username }}</span>
            </span>
            <button type="button" class="utility-btn" @click="handleLogout">退出登录</button>
          </template>
          <template v-else-if="authStore.isTemporarilyUnavailable">
            <span class="utility-warn">暂时无法验证身份</span>
            <button type="button" class="utility-btn" @click="retryHydrate">重试</button>
          </template>
          <template v-else>
            <router-link to="/login" class="utility-link primary">请登录</router-link>
          </template>
        </div>
      </div>
    </div>

    <!-- 主吸顶导航头 -->
    <header class="mall-header">
      <div class="pbd-container header-inner">
        <router-link to="/products" class="brand-link" aria-label="返回拼宝东商城首页">
          <BrandLogo subtitle="智能严选商城" />
        </router-link>

        <nav class="desktop-nav" aria-label="商城主导航">
          <router-link to="/products" class="nav-link" :class="{ active: isProductsActive }">
            <AppIcon name="grid" :size="16" />
            <span>全部商品</span>
          </router-link>
          <router-link
            v-if="isLocalDemo"
            to="/assistant"
            class="nav-link ai-link"
            :class="{ active: route.path.startsWith('/assistant') }"
          >
            <AppIcon name="spark" :size="16" />
            <span>AI 导购</span>
          </router-link>
          <router-link
            to="/orders"
            class="nav-link"
            :class="{ active: route.path.startsWith('/orders') }"
          >
            <AppIcon name="orders" :size="16" />
            <span>我的订单</span>
          </router-link>
          <router-link
            v-if="authStore.isAdmin"
            to="/admin"
            class="nav-link"
            :class="{ active: route.path.startsWith('/admin') }"
          >
            <AppIcon name="shield" :size="16" />
            <span>管理台</span>
          </router-link>
        </nav>

        <div class="header-actions">
          <router-link
            to="/cart"
            class="action-btn"
            :class="{ active: route.path.startsWith('/cart') || route.path.startsWith('/checkout') }"
            aria-label="我的购物车"
          >
            <span class="action-icon-wrap">
              <AppIcon name="cart" :size="19" />
              <span v-if="authStore.isCustomer && cartStore.totalQuantity > 0" class="cart-badge pbd-tabular">
                {{ cartStore.totalQuantity > 99 ? '99+' : cartStore.totalQuantity }}
              </span>
            </span>
            <span class="action-label">购物袋</span>
          </router-link>

          <router-link
            v-if="!authStore.isAuthenticated"
            :to="{ path: '/login', query: { redirect: route.fullPath } }"
            class="mobile-login-btn"
          >
            登录
          </router-link>
          <button
            v-else
            type="button"
            class="mobile-icon-btn"
            aria-label="退出登录"
            @click="handleLogout"
          >
            <AppIcon name="logout" :size="19" />
          </button>
        </div>
      </div>
    </header>

    <!-- 主内容区 -->
    <main class="mall-main">
      <div class="pbd-container">
        <router-view />
      </div>
    </main>

    <!-- 精简页脚（无虚假链接） -->
    <footer class="mall-footer">
      <div class="pbd-container footer-inner">
        <div class="footer-brand">
          <BrandLogo size="sm" />
          <span class="footer-note">
            {{ isLocalDemo ? '当前为本地离线演示环境，交易为模拟操作，不涉及真实扣款。' : '拼宝东商城 · 专注品质选品与清晰购物体验。' }}
          </span>
        </div>
        <div class="footer-copy">© 2026 拼宝东商城</div>
      </div>
    </footer>

    <!-- 移动端固定底栏（预留安全区） -->
    <nav class="mobile-bottom-nav" aria-label="移动端底部导航">
      <router-link to="/products" class="bottom-tab" :class="{ active: isProductsActive }">
        <AppIcon name="home" :size="20" />
        <span>商城</span>
      </router-link>
      <router-link
        v-if="isLocalDemo"
        to="/assistant"
        class="bottom-tab"
        :class="{ active: route.path.startsWith('/assistant') }"
      >
        <AppIcon name="spark" :size="20" />
        <span>AI 导购</span>
      </router-link>
      <router-link
        to="/cart"
        class="bottom-tab"
        :class="{ active: route.path.startsWith('/cart') || route.path.startsWith('/checkout') }"
      >
        <span class="bottom-icon-wrap">
          <AppIcon name="cart" :size="20" />
          <span v-if="authStore.isCustomer && cartStore.totalQuantity > 0" class="mobile-cart-badge pbd-tabular">
            {{ cartStore.totalQuantity > 99 ? '99+' : cartStore.totalQuantity }}
          </span>
        </span>
        <span>购物袋</span>
      </router-link>
      <router-link
        :to="authStore.isAuthenticated ? (authStore.isAdmin ? '/admin' : '/orders') : '/login'"
        class="bottom-tab"
        :class="{ active: route.path.startsWith('/orders') || route.path.startsWith('/admin') || route.path === '/login' }"
      >
        <AppIcon :name="authStore.isAdmin ? 'shield' : (authStore.isAuthenticated ? 'orders' : 'user')" :size="20" />
        <span>{{ authStore.isAdmin ? '管理台' : (authStore.isAuthenticated ? '订单' : '登录') }}</span>
      </router-link>
    </nav>
  </div>
</template>

<script setup>
import { computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { useCartStore } from '@/stores/cart'
import { IS_LOCAL_DEMO_MODE } from '@/utils/constants'
import BrandLogo from '@/components/common/BrandLogo.vue'
import AppIcon from '@/components/common/AppIcon.vue'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const cartStore = useCartStore()
const isLocalDemo = IS_LOCAL_DEMO_MODE

const isProductsActive = computed(
  () => route.path === '/' || route.path.startsWith('/products') || route.path.startsWith('/product/')
)

const userInitial = computed(() => {
  const name = authStore.username || ''
  return name ? name.slice(0, 1).toUpperCase() : 'U'
})

async function handleLogout() {
  await authStore.logout()
  ElMessage.success('已退出登录')
  router.push('/login').catch(() => {})
}

async function retryHydrate() {
  await authStore.hydrate({ force: true })
}

onMounted(() => {
  if (authStore.hasStoredToken && !authStore.hydrated && !authStore.isTemporarilyUnavailable) {
    authStore.hydrate()
  }
})
</script>

<style scoped>
.mall-layout {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  background: var(--pbd-bg);
}

.utility-bar {
  height: 32px;
  background: var(--pbd-surface-subtle);
  border-bottom: 1px solid var(--pbd-border);
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.utility-inner {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.utility-left,
.utility-right {
  display: flex;
  align-items: center;
  gap: 14px;
  min-width: 0;
}

.demo-pill {
  padding: 1px 8px;
  border-radius: var(--pbd-radius-pill);
  background: var(--pbd-warning-soft);
  border: 1px solid var(--pbd-warning-border);
  color: var(--pbd-warning);
  font-size: 11px;
  font-weight: 500;
  white-space: nowrap;
}

.utility-warn {
  color: var(--pbd-warning);
  font-weight: 500;
  white-space: nowrap;
}

.utility-link {
  color: var(--pbd-text-secondary);
  transition: color 0.15s ease;
  white-space: nowrap;
}

.utility-link:hover,
.utility-link.primary {
  color: var(--pbd-brand);
  font-weight: 500;
}

.utility-user {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--pbd-text);
  max-width: 180px;
}

.user-initial {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--pbd-brand-soft);
  color: var(--pbd-brand);
  font-size: 11px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.user-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.utility-btn {
  border: none;
  background: transparent;
  padding: 0;
  font-size: 12px;
  color: var(--pbd-text-muted);
  cursor: pointer;
  white-space: nowrap;
}

.utility-btn:hover {
  color: var(--pbd-brand);
}

.mall-header {
  position: sticky;
  top: 0;
  z-index: var(--pbd-z-sticky);
  background: var(--pbd-surface);
  border-bottom: 1px solid var(--pbd-border);
}

.header-inner {
  height: 68px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
}

.brand-link {
  flex-shrink: 0;
}

.desktop-nav {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1;
}

.nav-link {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 8px 14px;
  border-radius: var(--pbd-radius-md);
  font-size: 14px;
  font-weight: 500;
  color: var(--pbd-text-secondary);
  transition: background-color 0.15s ease, color 0.15s ease;
  white-space: nowrap;
}

.nav-link:hover {
  background: var(--pbd-surface-muted);
  color: var(--pbd-text);
}

.nav-link.active {
  background: var(--pbd-brand-soft);
  color: var(--pbd-brand);
}

.nav-link.ai-link {
  border: 1px solid var(--pbd-brand-border);
  color: var(--pbd-brand);
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

.action-btn {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 7px 14px;
  border-radius: var(--pbd-radius-md);
  border: 1px solid var(--pbd-border);
  background: var(--pbd-surface);
  color: var(--pbd-text);
  font-size: 13px;
  font-weight: 500;
  transition: border-color 0.15s ease, color 0.15s ease;
  white-space: nowrap;
}

.action-btn:hover,
.action-btn.active {
  border-color: var(--pbd-brand-border);
  background: var(--pbd-brand-soft);
  color: var(--pbd-brand);
}

.action-icon-wrap {
  position: relative;
  display: inline-flex;
}

.cart-badge {
  position: absolute;
  top: -7px;
  right: -9px;
  min-width: 17px;
  height: 17px;
  padding: 0 4px;
  border-radius: var(--pbd-radius-pill);
  background: var(--pbd-brand);
  color: #ffffff;
  font-size: 10px;
  font-weight: 700;
  line-height: 17px;
  text-align: center;
}

.mobile-login-btn,
.mobile-icon-btn {
  display: none;
}

.mall-main {
  flex: 1;
  padding: 20px 0 36px;
}

.mall-footer {
  background: var(--pbd-surface);
  border-top: 1px solid var(--pbd-border);
  padding: 20px 0;
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.footer-inner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.footer-brand {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.footer-note {
  color: var(--pbd-text-muted);
}

.mobile-bottom-nav {
  display: none;
}

@media (max-width: 768px) {
  .utility-bar {
    display: none;
  }

  .header-inner {
    height: 56px;
    gap: 10px;
  }

  .desktop-nav,
  .action-btn {
    display: none;
  }

  .mobile-login-btn {
    display: inline-flex;
    align-items: center;
    padding: 5px 12px;
    border-radius: var(--pbd-radius-sm);
    background: var(--pbd-brand);
    color: #ffffff;
    font-size: 13px;
    font-weight: 500;
  }

  .mobile-icon-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 34px;
    height: 34px;
    border-radius: var(--pbd-radius-sm);
    border: 1px solid var(--pbd-border);
    background: var(--pbd-surface);
    color: var(--pbd-text-secondary);
    cursor: pointer;
  }

  .mall-main {
    padding: 12px 0 calc(72px + env(safe-area-inset-bottom, 0px));
  }

  .mall-footer {
    display: none;
  }

  .mobile-bottom-nav {
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: var(--pbd-z-bottom-nav);
    display: flex;
    align-items: stretch;
    justify-content: space-around;
    height: calc(56px + env(safe-area-inset-bottom, 0px));
    padding-bottom: env(safe-area-inset-bottom, 0px);
    background: var(--pbd-surface);
    border-top: 1px solid var(--pbd-border);
  }

  .bottom-tab {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 3px;
    font-size: 11px;
    color: var(--pbd-text-muted);
    font-weight: 500;
  }

  .bottom-tab.active {
    color: var(--pbd-brand);
  }

  .bottom-icon-wrap {
    position: relative;
    display: inline-flex;
  }

  .mobile-cart-badge {
    position: absolute;
    top: -5px;
    right: -8px;
    min-width: 15px;
    height: 15px;
    padding: 0 3px;
    border-radius: var(--pbd-radius-pill);
    background: var(--pbd-brand);
    color: #ffffff;
    font-size: 9px;
    font-weight: 700;
    line-height: 15px;
    text-align: center;
  }
}
</style>
