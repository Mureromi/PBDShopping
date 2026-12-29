<template>
  <div class="admin-placeholder">
    <ErrorBanner
      v-if="authStore.isTemporarilyUnavailable"
      title="暂时无法验证管理员身份"
      :message="authStore.authError || '后端服务暂时不可用或网络异常，请稍后重试。'"
      @retry="retryAuth"
    />
    <div v-else class="pbd-surface summary-card">
      <div class="card-head">
        <div class="icon-badge">
          <AppIcon :name="iconName" :size="20" />
        </div>
        <div>
          <h2>{{ title }}</h2>
          <p>{{ description }}</p>
        </div>
      </div>

      <el-descriptions :column="1" border size="small" class="identity-desc">
        <el-descriptions-item label="当前账号">{{ authStore.username || '-' }}</el-descriptions-item>
        <el-descriptions-item label="账号角色">管理员（admin）</el-descriptions-item>
        <el-descriptions-item label="会话校验">已通过后端身份校验（/api/v1/auth/me）</el-descriptions-item>
      </el-descriptions>

      <div class="stage-note">
        <StatusTag tone="info" label="P1.1 框架就绪" />
        <span>{{ roadmapNote }}</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import AppIcon from '@/components/common/AppIcon.vue'
import StatusTag from '@/components/common/StatusTag.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const isSearchPage = computed(() => route.path.includes('search-index'))
const iconName = computed(() => (isSearchPage.value ? 'database' : 'shield'))
const title = computed(() => (isSearchPage.value ? '检索引擎状态' : '库存与交易对账'))
const description = computed(() =>
  isSearchPage.value
    ? '管理商品搜索索引健康度与手动重建任务。'
    : '核验全部商品库存平衡状态、订单计数、异常支付事件及超时关单。'
)
const roadmapNote = computed(() =>
  isSearchPage.value
    ? '完整状态面板与索引重建操作将在 P5 阶段接入 /api/v1/search/status 与 rebuild 接口，当前不展示模拟数据。'
    : '完整对账报表与手动关单操作将在 P5 阶段接入 /api/v1/trade/reconcile 接口，当前不展示模拟数据。'
)

async function retryAuth() {
  const me = await authStore.hydrate({ force: true })
  if (!me && !authStore.isTemporarilyUnavailable) {
    router.replace({ path: '/login', query: { redirect: route.fullPath } }).catch(() => {})
  } else if (me && me.role !== 'admin') {
    router.replace('/products').catch(() => {})
  }
}
</script>

<style scoped>
.summary-card {
  padding: 24px;
  max-width: 720px;
}

.card-head {
  display: flex;
  align-items: flex-start;
  gap: 14px;
  margin-bottom: 20px;
}

.icon-badge {
  width: 42px;
  height: 42px;
  border-radius: 10px;
  background: var(--pbd-brand-soft);
  color: var(--pbd-brand);
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.card-head h2 {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
  color: var(--pbd-text);
}

.card-head p {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.identity-desc {
  margin-bottom: 16px;
}

.stage-note {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 13px;
  color: var(--pbd-text-muted);
}
</style>
