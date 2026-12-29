<template>
  <div class="orders-page">
    <header class="page-head">
      <div class="head-left">
        <h1 class="page-title">
          <AppIcon name="orders" :size="20" />
          <span>我的订单</span>
        </h1>
        <p class="page-sub">查看订单状态、商品明细与付款记录，支持按状态筛选。</p>
      </div>
      <div class="head-actions">
        <router-link to="/cart" class="head-link">
          <AppIcon name="bag" :size="15" />
          <span>购物车</span>
        </router-link>
        <el-button
          v-if="authStore.isCustomer"
          size="small"
          :loading="loading"
          @click="loadOrders"
        >
          <AppIcon name="refresh" :size="14" style="margin-right: 4px" />
          刷新
        </el-button>
      </div>
    </header>

    <!-- 身份暂时不可验证 -->
    <section v-if="authStore.isTemporarilyUnavailable" class="panel-card">
      <ErrorBanner
        title="暂时无法验证当前登录状态"
        :message="authStore.authError || '请检查网络连接后重试。'"
        @retry="retryHydrate"
      />
    </section>

    <!-- 非买家身份 -->
    <section v-else-if="authStore.isAuthenticated && !authStore.isCustomer" class="panel-card">
      <EmptyState
        icon="user"
        title="仅买家账号可查看个人订单"
        :description="`您当前登录为${roleLabel}账号，请切换为买家账号查看订单。`"
      >
        <router-link to="/products">
          <el-button type="primary">返回商城首页</el-button>
        </router-link>
      </EmptyState>
    </section>

    <template v-else>
      <!-- 若有未核实提交记录，提示买家前往核实 -->
      <div v-if="uncertainCount > 0" class="uncertain-banner" role="alert">
        <div class="ub-text">
          <AppIcon name="alert" :size="16" />
          <span>您有 {{ uncertainCount }} 笔待核实的订单提交记录，系统不会自动重复下单。</span>
        </div>
        <router-link to="/checkout">
          <el-button size="small" type="primary">前往核实</el-button>
        </router-link>
      </div>

      <!-- 状态筛选条 -->
      <section class="filter-strip" aria-label="按订单状态筛选">
        <div class="filter-tabs" role="tablist">
          <button
            v-for="tab in statusTabs"
            :key="tab.value"
            type="button"
            role="tab"
            :aria-selected="activeStatus === tab.value"
            class="status-tab"
            :class="{ active: activeStatus === tab.value }"
            @click="activeStatus = tab.value"
          >
            <span>{{ tab.label }}</span>
            <span class="tab-count pbd-tabular">{{ tabCount(tab.value) }}</span>
          </button>
        </div>
        <span v-if="orders.length >= ORDER_FETCH_LIMIT" class="limit-note">
          当前最多读取最近 {{ ORDER_FETCH_LIMIT }} 条订单
        </span>
      </section>

      <ErrorBanner
        v-if="errorState"
        :title="`订单加载失败（${errorState.code}）`"
        :message="errorState.message"
        :trace-id="errorState.traceId"
        @retry="loadOrders"
      />

      <section v-if="loading" class="panel-card">
        <el-skeleton :rows="6" animated />
      </section>

      <section v-else-if="filteredOrders.length === 0 && !errorState" class="panel-card">
        <EmptyState
          icon="orders"
          :title="activeStatus === 'ALL' ? '暂无订单记录' : '当前筛选状态下暂无订单'"
          :description="activeStatus === 'ALL' ? '挑选商品并提交订单后，可在此查看状态与明细。' : '可以切换至「全部」查看其他状态的订单。'"
        >
          <el-button v-if="activeStatus !== 'ALL'" @click="activeStatus = 'ALL'">查看全部订单</el-button>
          <router-link to="/products">
            <el-button type="primary">去逛逛商城</el-button>
          </router-link>
        </EmptyState>
      </section>

      <div v-else class="orders-list">
        <article
          v-for="order in filteredOrders"
          :key="order.order_id"
          class="order-card"
        >
          <div class="oc-header">
            <div class="oc-head-left">
              <span class="oc-order-no">订单号：{{ order.order_no }}</span>
              <span class="oc-merchant">
                <AppIcon name="store" :size="14" />
                商家 #{{ order.merchant_id }}
              </span>
              <span class="oc-time pbd-tabular">{{ formatTime(order.created_at) }}</span>
            </div>
            <div class="oc-head-right">
              <span v-if="order.is_mock_payment" class="mock-pill">演示订单</span>
              <StatusTag :status="order.status" />
            </div>
          </div>

          <div class="oc-items">
            <div v-for="item in order.items" :key="item.order_item_id" class="oc-item-row">
              <div class="oc-item-name">{{ item.product_name }}</div>
              <div class="oc-item-right pbd-tabular">
                <span class="oc-item-unit">¥{{ item.unit_price }} × {{ item.quantity }}</span>
                <MoneyText :cents="item.line_total_cents" size="sm" />
              </div>
            </div>
          </div>

          <div v-if="order.status === 'PENDING' && order.expires_at" class="oc-hint">
            <AppIcon name="clock" :size="14" />
            <span class="pbd-tabular">预占有效期至：{{ formatTime(order.expires_at) }}（超时将自动关闭并释放库存）</span>
          </div>
          <div v-else-if="order.closed_reason" class="oc-hint muted">
            <span>关闭原因：{{ order.closed_reason }}</span>
          </div>

          <div class="oc-footer">
            <div class="oc-total">
              <span class="oc-total-label">订单总额</span>
              <MoneyText :cents="order.total_cents" size="lg" />
            </div>

            <div class="oc-actions">
              <router-link :to="`/orders/${encodeURIComponent(order.order_no)}`">
                <el-button size="small">查看详情</el-button>
              </router-link>

              <el-popconfirm
                v-if="order.status === 'PENDING'"
                title="确定取消该待支付订单吗？取消后将释放预占库存。"
                confirm-button-text="确定取消"
                cancel-button-text="暂不取消"
                @confirm="handleCancelOrder(order)"
              >
                <template #reference>
                  <el-button size="small" :loading="busyOrderId === order.order_id">
                    取消订单
                  </el-button>
                </template>
              </el-popconfirm>

              <el-button
                v-if="isLocalDemo && order.status === 'PENDING'"
                type="primary"
                size="small"
                @click="openMockPayDialog(order)"
              >
                演示模拟支付
              </el-button>
            </div>
          </div>
        </article>
      </div>

      <p class="honest-note">
        说明：当前订单接口暂不含商家名称、商品主图、规格文本、收货地址、物流轨迹及售后退款；页面仅展示真实返回字段，不生成模拟内容。
      </p>
    </template>

    <!-- 仅本地演示模式挂载的模拟支付弹窗 -->
    <el-dialog
      v-if="isLocalDemo"
      v-model="mockPayVisible"
      title="本地演示模拟支付（不涉及真实扣款）"
      width="min(420px, calc(100vw - 24px))"
      append-to-body
      :close-on-click-modal="!paying"
      :show-close="!paying"
    >
      <div v-if="mockPayOrder" class="mp-body">
        <el-alert
          type="warning"
          show-icon
          :closable="false"
          title="此处仅用于本地演示订单状态流转，不会发起任何真实付款。"
        />
        <div class="mp-summary">
          <div class="mp-row">
            <span>订单号</span>
            <span class="mono-id">{{ mockPayOrder.order_no }}</span>
          </div>
          <div class="mp-row">
            <span>演示金额</span>
            <MoneyText :cents="mockPayOrder.total_cents" size="md" />
          </div>
        </div>
      </div>
      <template #footer>
        <div class="mp-footer">
          <el-button :disabled="paying" @click="mockPayVisible = false">关闭</el-button>
          <el-button :loading="paying" @click="submitMockPay('failed')">模拟支付失败</el-button>
          <el-button type="primary" :loading="paying" @click="submitMockPay('succeeded')">
            模拟支付成功
          </el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { IS_LOCAL_DEMO_MODE, ROLE_META } from '@/utils/constants'
import { extractApiError } from '@/api/client'
import { cancelOrderV1, fetchOrdersV1, mockPayOrderV1 } from '@/api/trade'
import { listUncertainIntents } from '@/utils/orderGuard'
import AppIcon from '@/components/common/AppIcon.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import MoneyText from '@/components/common/MoneyText.vue'
import StatusTag from '@/components/common/StatusTag.vue'

const ORDER_FETCH_LIMIT = 100

const statusTabs = [
  { value: 'ALL', label: '全部' },
  { value: 'PENDING', label: '待支付' },
  { value: 'PAID', label: '已支付' },
  { value: 'CANCELLED', label: '已取消' },
  { value: 'CLOSED_TIMEOUT', label: '超时关闭' }
]

const authStore = useAuthStore()
const isLocalDemo = IS_LOCAL_DEMO_MODE

const orders = ref([])
const activeStatus = ref('ALL')
const loading = ref(false)
const errorState = ref(null)
const busyOrderId = ref(null)
const uncertainCount = ref(0)

const mockPayVisible = ref(false)
const mockPayOrder = ref(null)
const paying = ref(false)

const roleLabel = computed(() => ROLE_META[authStore.role]?.label || '非买家')

const filteredOrders = computed(() => {
  if (activeStatus.value === 'ALL') return orders.value
  return orders.value.filter(o => o.status === activeStatus.value)
})

function tabCount(status) {
  if (status === 'ALL') return orders.value.length
  return orders.value.filter(o => o.status === status).length
}

function formatTime(raw) {
  if (!raw) return '—'
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return String(raw)
  return d.toLocaleString('zh-CN', { hour12: false })
}

async function loadOrders() {
  if (!authStore.isCustomer) {
    orders.value = []
    uncertainCount.value = 0
    return
  }
  const snap = authStore.snapshotSession()
  uncertainCount.value = listUncertainIntents(snap.username).length
  loading.value = true
  errorState.value = null
  try {
    const data = await fetchOrdersV1(ORDER_FETCH_LIMIT)
    if (!authStore.isSameSession(snap)) return
    orders.value = Array.isArray(data) ? data : []
  } catch (err) {
    if (!authStore.isSameSession(snap)) return
    const e = extractApiError(err, '获取订单列表失败')
    if (!e.isCanceled) {
      errorState.value = e
    }
  } finally {
    if (authStore.isSameSession(snap)) {
      loading.value = false
    }
  }
}

async function handleCancelOrder(order) {
  if (!order || !authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  busyOrderId.value = order.order_id
  try {
    await cancelOrderV1(order.order_id, '买家在订单列表取消')
    if (!authStore.isSameSession(snap)) return
    ElMessage.success('订单已取消，预占库存已释放')
    await loadOrders()
  } catch (err) {
    if (!authStore.isSameSession(snap)) return
    const e = extractApiError(err, '取消订单失败')
    if (!e.isCanceled) {
      ElMessage.error(`${e.message}（${e.code}）`)
    }
  } finally {
    busyOrderId.value = null
  }
}

function openMockPayDialog(order) {
  if (!isLocalDemo || !order) return
  mockPayOrder.value = order
  mockPayVisible.value = true
}

async function submitMockPay(outcome) {
  if (!isLocalDemo || !mockPayOrder.value || paying.value || !authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  paying.value = true
  try {
    const res = await mockPayOrderV1(mockPayOrder.value.order_id, {
      simulatedOutcome: outcome
    })
    if (!authStore.isSameSession(snap)) return
    mockPayVisible.value = false
    ElMessage[outcome === 'succeeded' ? 'success' : 'info'](
      res.message || (outcome === 'succeeded' ? '模拟支付成功（演示）' : '已模拟支付失败（演示）')
    )
    await loadOrders()
  } catch (err) {
    if (!authStore.isSameSession(snap)) return
    const e = extractApiError(err, '模拟支付操作失败')
    if (!e.isCanceled) {
      ElMessage.error(`${e.message}（${e.code}）`)
    }
  } finally {
    paying.value = false
  }
}

async function retryHydrate() {
  await authStore.hydrate({ force: true })
  await loadOrders()
}

onMounted(() => {
  loadOrders()
})
</script>

<style scoped>
.orders-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
  padding-bottom: 24px;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

.page-title {
  margin: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 20px;
  font-weight: 700;
  color: var(--pbd-text);
}

.page-sub {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--pbd-text-muted);
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.head-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 6px 12px;
  border-radius: var(--pbd-radius-sm);
  border: 1px solid var(--pbd-border);
  background: var(--pbd-surface);
  color: var(--pbd-text-secondary);
  font-size: 13px;
  font-weight: 500;
}

.head-link:hover {
  border-color: var(--pbd-brand-border);
  color: var(--pbd-brand);
}

.panel-card,
.order-card,
.filter-strip {
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-lg);
  box-shadow: var(--pbd-shadow-xs);
  min-width: 0;
}

.panel-card {
  padding: 20px;
}

.uncertain-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px 16px;
  background: var(--pbd-warning-soft);
  border: 1px solid var(--pbd-warning-border);
  border-radius: var(--pbd-radius-md);
}

.ub-text {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--pbd-warning);
  font-weight: 500;
}

.filter-strip {
  padding: 10px 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  overflow-x: auto;
}

.filter-tabs {
  display: flex;
  gap: 8px;
  flex-wrap: nowrap;
}

.status-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 13px;
  border-radius: var(--pbd-radius-pill);
  border: 1px solid var(--pbd-border);
  background: var(--pbd-surface-subtle);
  color: var(--pbd-text-secondary);
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
}

.status-tab:hover {
  border-color: var(--pbd-brand-border);
  color: var(--pbd-brand);
}

.status-tab.active {
  background: var(--pbd-brand);
  border-color: var(--pbd-brand);
  color: #ffffff;
}

.tab-count {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: var(--pbd-radius-pill);
  background: var(--pbd-surface-muted);
  color: var(--pbd-text-muted);
}

.status-tab.active .tab-count {
  background: rgba(255, 255, 255, 0.22);
  color: #ffffff;
}

.limit-note {
  font-size: 12px;
  color: var(--pbd-text-muted);
  white-space: nowrap;
}

.orders-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.order-card {
  overflow: hidden;
}

.oc-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 14px;
  padding: 12px 16px;
  background: var(--pbd-surface-subtle);
  border-bottom: 1px solid var(--pbd-border);
}

.oc-head-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 14px;
  min-width: 0;
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.oc-order-no {
  font-family: var(--pbd-font-mono);
  color: var(--pbd-text);
  font-weight: 600;
  word-break: break-all;
}

.oc-merchant {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--pbd-text-secondary);
}

.oc-head-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.mock-pill {
  padding: 2px 7px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 500;
  color: var(--pbd-warning);
  background: var(--pbd-warning-soft);
  border: 1px solid var(--pbd-warning-border);
  white-space: nowrap;
}

.oc-items {
  padding: 12px 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.oc-item-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}

.oc-item-name {
  font-size: 14px;
  color: var(--pbd-text);
  font-weight: 500;
  min-width: 0;
  word-break: break-word;
}

.oc-item-right {
  display: flex;
  align-items: baseline;
  gap: 10px;
  white-space: nowrap;
  flex-shrink: 0;
}

.oc-item-unit {
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.oc-hint {
  margin: 0 16px 10px;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 10px;
  border-radius: var(--pbd-radius-sm);
  background: var(--pbd-warning-soft);
  color: var(--pbd-warning);
  font-size: 12px;
}

.oc-hint.muted {
  background: var(--pbd-surface-muted);
  color: var(--pbd-text-secondary);
}

.oc-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px 16px;
  border-top: 1px solid var(--pbd-border);
}

.oc-total {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.oc-total-label {
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.oc-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.honest-note {
  margin: 0;
  font-size: 12px;
  color: var(--pbd-text-muted);
  line-height: 1.6;
}

.mp-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.mp-summary {
  background: var(--pbd-surface-subtle);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-md);
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.mp-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.mono-id {
  font-family: var(--pbd-font-mono);
  font-size: 12px;
  word-break: break-all;
}

.mp-footer {
  display: flex;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
}

@media (max-width: 639px) {
  .filter-strip {
    overflow-x: visible;
    padding: 10px 12px;
  }

  .filter-tabs {
    flex-wrap: wrap;
    width: 100%;
    gap: 8px;
  }

  .status-tab {
    padding: 6px 11px;
  }

  .limit-note {
    white-space: normal;
  }

  .oc-header,
  .oc-items,
  .oc-footer {
    padding: 10px 12px;
  }

  .oc-hint {
    margin: 0 12px 10px;
  }

  .oc-item-row {
    flex-direction: column;
    gap: 2px;
  }

  .oc-item-right {
    align-self: flex-end;
  }

  .oc-actions {
    width: 100%;
    justify-content: flex-end;
  }
}
</style>
