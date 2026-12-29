<template>
  <div class="admin-layout">
    <!-- 移动端抽屉遮罩 -->
    <div
      v-if="uiStore.adminSidebarOpen"
      class="sidebar-backdrop"
      @click="uiStore.adminSidebarOpen = false"
    />

    <!-- 侧边栏 -->
    <aside class="admin-sidebar" :class="{ open: uiStore.adminSidebarOpen }">
      <div class="sidebar-header">
        <BrandLogo size="sm" subtitle="平台管理台" />
        <button
          type="button"
          class="sidebar-close-btn"
          aria-label="关闭菜单"
          @click="uiStore.adminSidebarOpen = false"
        >
          <AppIcon name="close" :size="18" />
        </button>
      </div>

      <nav class="sidebar-nav" aria-label="管理员导航">
        <router-link
          to="/admin/reconcile"
          class="sidebar-item"
          :class="{ active: route.path.startsWith('/admin/reconcile') }"
          @click="uiStore.adminSidebarOpen = false"
        >
          <AppIcon name="shield" :size="17" />
          <span>库存与交易对账</span>
        </router-link>
        <router-link
          to="/admin/search-index"
          class="sidebar-item"
          :class="{ active: route.path.startsWith('/admin/search-index') }"
          @click="uiStore.adminSidebarOpen = false"
        >
          <AppIcon name="database" :size="17" />
          <span>检索引擎状态</span>
        </router-link>
      </nav>

      <div class="sidebar-footer">
        <router-link to="/products" class="sidebar-back">
          <AppIcon name="arrow-left" :size="15" />
          <span>返回商城前台</span>
        </router-link>
      </div>
    </aside>

    <!-- 主区域 -->
    <div class="admin-body">
      <header class="admin-topbar">
        <div class="topbar-left">
          <button
            type="button"
            class="menu-btn"
            aria-label="展开菜单"
            @click="uiStore.adminSidebarOpen = true"
          >
            <AppIcon name="menu" :size="20" />
          </button>
          <h1 class="page-title">{{ currentTitle }}</h1>
        </div>
        <div class="topbar-right">
          <span class="admin-badge">
            <AppIcon name="user" :size="14" />
            <span>{{ authStore.username || '管理员' }}</span>
          </span>
          <el-button size="small" @click="handleLogout">
            <AppIcon name="logout" :size="14" style="margin-right: 4px" />
            退出
          </el-button>
        </div>
      </header>

      <main class="admin-content">
        <router-view />
      </main>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { useUiStore } from '@/stores/ui'
import BrandLogo from '@/components/common/BrandLogo.vue'
import AppIcon from '@/components/common/AppIcon.vue'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const uiStore = useUiStore()

const currentTitle = computed(() => route.meta?.title || '平台管理台')

async function handleLogout() {
  await authStore.logout()
  ElMessage.success('已退出管理员登录')
  router.push('/login').catch(() => {})
}
</script>

<style scoped>
.admin-layout {
  min-height: 100vh;
  display: flex;
  background: var(--pbd-bg);
}

.admin-sidebar {
  width: 232px;
  flex-shrink: 0;
  background: var(--pbd-surface);
  border-right: 1px solid var(--pbd-border);
  display: flex;
  flex-direction: column;
}

.sidebar-header {
  height: 60px;
  padding: 0 18px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--pbd-border);
}

.sidebar-close-btn {
  display: none;
  border: none;
  background: transparent;
  color: var(--pbd-text-muted);
  cursor: pointer;
}

.sidebar-nav {
  flex: 1;
  padding: 14px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.sidebar-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border-radius: var(--pbd-radius-md);
  font-size: 14px;
  font-weight: 500;
  color: var(--pbd-text-secondary);
  transition: background-color 0.15s ease, color 0.15s ease;
}

.sidebar-item:hover {
  background: var(--pbd-surface-muted);
  color: var(--pbd-text);
}

.sidebar-item.active {
  background: var(--pbd-brand-soft);
  color: var(--pbd-brand);
}

.sidebar-footer {
  padding: 14px 16px;
  border-top: 1px solid var(--pbd-border);
}

.sidebar-back {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--pbd-text-muted);
}

.sidebar-back:hover {
  color: var(--pbd-brand);
}

.admin-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.admin-topbar {
  height: 60px;
  padding: 0 24px;
  background: var(--pbd-surface);
  border-bottom: 1px solid var(--pbd-border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.topbar-left,
.topbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.topbar-left {
  flex: 1;
}

.topbar-right {
  flex-shrink: 0;
}

.menu-btn {
  display: none;
  width: 34px;
  height: 34px;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-sm);
  background: var(--pbd-surface);
  color: var(--pbd-text);
  cursor: pointer;
  flex-shrink: 0;
}

.page-title {
  margin: 0;
  font-size: 17px;
  font-weight: 600;
  color: var(--pbd-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.admin-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: var(--pbd-radius-pill);
  background: var(--pbd-surface-muted);
  color: var(--pbd-text-secondary);
  font-size: 12px;
  font-weight: 500;
}

.admin-content {
  flex: 1;
  padding: 20px 24px;
  max-width: 1280px;
  width: 100%;
}

.sidebar-backdrop {
  display: none;
}

@media (max-width: 900px) {
  .admin-sidebar {
    position: fixed;
    top: 0;
    left: 0;
    bottom: 0;
    z-index: var(--pbd-z-drawer);
    transform: translateX(-100%);
    transition: transform 0.2s ease;
    box-shadow: var(--pbd-shadow-md);
  }

  .admin-sidebar.open {
    transform: translateX(0);
  }

  .sidebar-close-btn,
  .menu-btn {
    display: inline-flex;
  }

  .sidebar-backdrop {
    display: block;
    position: fixed;
    inset: 0;
    z-index: calc(var(--pbd-z-drawer) - 1);
    background: rgba(17, 24, 39, 0.36);
  }

  .admin-topbar {
    padding: 0 14px;
  }

  .page-title {
    font-size: 15px;
  }

  .admin-content {
    padding: 14px;
  }
}

@media (max-width: 520px) {
  .admin-badge {
    display: none;
  }
}
</style>
