<template>
  <div class="order-detail-page">
    <div class="top-nav">
      <button type="button" class="back-btn" @click="goBack">
        <AppIcon name="arrow-left" :size="16" />
        <span>返回我的订单</span>
      </button>
      <el-button
        v-if="authStore.isCustomer && !loading"
        size="small"
        @click="loadOrder"
      >
        <AppIcon name="refresh" :size="14" style="margin-right: 4px" />
        刷新状态
      </el-button>
    </div>

    <section v-if="authStore.isTemporarilyUnavailable" class="panel-card">
      <ErrorBanner
        title="暂时无法验证当前登录状态"
        :message="authStore.authError || '请检查网络连接后重试。'"
        @retry="retryHydrate"
      />
    </section>

    <section v-else-if="authStore.isAuthenticated && !authStore.isCustomer" class="panel-card">
      <EmptyState
        icon="user"
        title="仅买家账号可查看订单详情"
        :description="`您当前登录为${roleLabel}账号。`"
      >
        <router-link to="/products">
          <el-button type="primary">返回商城首页</el-button>
        </router-link>
      </EmptyState>
    </section>

    <section v-else-if="loading" class="panel-card">
      <el-skeleton :rows="8" animated />
    </section>

    <section v-else-if="errorState" class="panel-card">
      <ErrorBanner
        :title="`订单详情加载失败（${errorState.code}）`"
        :message="errorState.message"
        :trace-id="errorState.traceId"
        @retry="loadOrder"
      />
    </section>

    <template v-else-if="order">
      <!-- 状态总览卡 -->
      <section class="panel-card status-hero" :class="`state-${order.status.toLowerCase()}`">
        <div class="sh-top">
          <div class="sh-left">
            <div class="sh-badges">
              <StatusTag :status="order.status" />
              <span v-if="order.is_mock_payment" class="mock-pill">演示订单（非真实扣款）</span>
            </div>
            <h1 class="sh-title">订单号：{{ order.order_no }}</h1>
            <p class="sh-sub">
              商家 #{{ order.merchant_id }} · 下单时间 {{ formatTime(order.created_at) }}
            </p>
          </div>
          <div class="sh-right">
            <span class="sh-total-label">订单总额</span>
            <MoneyText :cents="order.total_cents" size="xl" />
          </div>
        </div>

        <div class="sh-timeline">
          <div class="tl-item">
            <span class="tl-label">创建时间</span>
            <span class="tl-val pbd-tabular">{{ formatTime(order.created_at) }}</span>
          </div>
          <div v-if="order.expires_at" class="tl-item">
            <span class="tl-label">预占有效期</span>
            <span class="tl-val pbd-tabular">{{ formatTime(order.expires_at) }}</span>
          </div>
          <div v-if="order.paid_at" class="tl-item">
            <span class="tl-label">完成时间</span>
            <span class="tl-val pbd-tabular">{{ formatTime(order.paid_at) }}</span>
          </div>
          <div v-if="order.closing_at" class="tl-item">
            <span class="tl-label">关闭时间</span>
            <span class="tl-val pbd-tabular">{{ formatTime(order.closing_at) }}</span>
          </div>
          <div v-if="order.closed_reason" class="tl-item">
            <span class="tl-label">关闭原因</span>
            <span class="tl-val">{{ order.closed_reason }}</span>
          </div>
        </div>

        <div v-if="order.status === 'PENDING'" class="sh-actions">
          <el-popconfirm
            title="确定取消该订单吗？取消后将释放预占库存。"
            confirm-button-text="确定取消"
            cancel-button-text="暂不取消"
            @confirm="handleCancelOrder"
          >
            <template #reference>
              <el-button :loading="cancelling">取消订单</el-button>
            </template>
          </el-popconfirm>

          <el-button
            v-if="isLocalDemo"
            type="primary"
            @click="mockPayVisible = true"
          >
            <AppIcon name="card" :size="15" style="margin-right: 6px" />
            演示模拟支付
          </el-button>
          <span v-else class="non-demo-note">
            当前环境未启用本地模拟支付。
          </span>
        </div>
      </section>

      <!-- 商品明细 -->
      <section class="panel-card">
        <h2 class="section-title">商品明细（{{ order.items.length }} 项）</h2>
        <div class="table-scroll">
          <table class="items-table">
            <thead>
              <tr>
                <th>商品名称</th>
                <th class="num-col">单价</th>
                <th class="num-col">数量</th>
                <th class="num-col">小计</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in order.items" :key="item.order_item_id">
                <td class="item-name-cell">
                  <router-link :to="`/product/${item.product_id}`" class="item-link">
                    {{ item.product_name }}
                  </router-link>
                </td>
                <td class="num-col pbd-tabular" data-label="单价">¥{{ item.unit_price }}</td>
                <td class="num-col pbd-tabular" data-label="数量">{{ item.quantity }}</td>
                <td class="num-col item-subtotal-cell" data-label="小计">
                  <MoneyText :cents="item.line_total_cents" size="sm" />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="table-total">
          <span>应付合计</span>
          <MoneyText :cents="order.total_cents" size="lg" />
        </div>
      </section>

      <!-- 模拟支付记录 -->
      <section class="panel-card">
        <h2 class="section-title">
          付款记录
          <span v-if="order.is_mock_payment" class="sub-tag">演示模拟，非真实交易</span>
        </h2>
        <div v-if="order.payments && order.payments.length > 0" class="payments-list">
          <div v-for="pay in order.payments" :key="pay.payment_no" class="pay-row">
            <div class="pay-left">
              <span class="pay-no">{{ pay.payment_no }}</span>
              <span class="pay-meta">
                渠道：{{ pay.provider === 'mock_pay' ? '本地演示模拟支付' : pay.provider }}
                <template v-if="pay.simulated_outcome"> · 结果：{{ pay.simulated_outcome === 'succeeded' ? '成功' : '失败' }}</template>
              </span>
              <span class="pay-time pbd-tabular">{{ formatTime(pay.created_at) }}</span>
            </div>
            <div class="pay-right">
              <StatusTag
                :tone="pay.status === 'SUCCEEDED' ? 'success' : (pay.status === 'FAILED' ? 'danger' : 'neutral')"
                :label="pay.status"
              />
              <MoneyText :cents="pay.amount_cents" size="sm" />
            </div>
          </div>
        </div>
        <EmptyState
          v-else
          icon="card"
          title="暂无付款记录"
          description="订单完成付款操作后，将在此展示真实流水。"
        />
      </section>

      <!-- 诚实范围提示 -->
      <section class="panel-card note-card">
        <h2 class="section-title">未接入能力说明</h2>
        <p class="note-text">
          当前接口暂未提供<strong>商家名称、商品主图与规格文本、收货地址、物流轨迹、发票与退款售后</strong>；相关区域暂不展示模拟数据。
        </p>
      </section>
    </template>

    <!-- 仅本地演示模式挂载的模拟支付弹窗 -->
    <el-dialog
      v-if="isLocalDemo && order"
      v-model="mockPayVisible"
      title="本地演示模拟支付（不涉及真实扣款）"
      width="min(420px, calc(100vw - 24px))"
      append-to-body
      :close-on-click-modal="!paying"
      :show-close="!paying"
    >
      <div class="mp-body">
        <el-alert
          type="warning"
          show-icon
          :closable="false"
          title="此处仅用于本地演示订单状态流转，不会发起任何真实付款。"
        />
        <div class="mp-summary">
          <div class="mp-row">
            <span>订单号</span>
            <span class="mono-id">{{ order.order_no }}</span>
          </div>
          <div class="mp-row">
            <span>演示金额</span>
            <MoneyText :cents="order.total_cents" size="md" />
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
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { IS_LOCAL_DEMO_MODE, ROLE_META } from '@/utils/constants'
import { navigateWithChunkGuard } from '@/utils/chunkError'
import { extractApiError } from '@/api/client'
import { cancelOrderV1, fetchOrderDetailV1, mockPayOrderV1 } from '@/api/trade'
import AppIcon from '@/components/common/AppIcon.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import MoneyText from '@/components/common/MoneyText.vue'
import StatusTag from '@/components/common/StatusTag.vue'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const isLocalDemo = IS_LOCAL_DEMO_MODE

const order = ref(null)
const loading = ref(true)
const errorState = ref(null)
const cancelling = ref(false)
const mockPayVisible = ref(false)
const paying = ref(false)

const roleLabel = computed(() => ROLE_META[authStore.role]?.label || '非买家')

function formatTime(raw) {
  if (!raw) return '—'
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return String(raw)
  return d.toLocaleString('zh-CN', { hour12: false })
}

async function loadOrder() {
  const refId = String(route.params.orderRef || '')
  if (!refId || !authStore.isCustomer) {
    order.value = null
    loading.value = false
    return
  }
  const snap = authStore.snapshotSession()
  loading.value = true
  errorState.value = null
  try {
    const data = await fetchOrderDetailV1(refId)
    if (!authStore.isSameSession(snap)) return
    order.value = data
  } catch (err) {
    if (!authStore.isSameSession(snap)) return
    const e = extractApiError(err, '获取订单详情失败')
    if (!e.isCanceled) {
      errorState.value = e
    }
  } finally {
    if (authStore.isSameSession(snap)) {
      loading.value = false
    }
  }
}

async function handleCancelOrder() {
  if (!order.value || !authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  cancelling.value = true
  try {
    await cancelOrderV1(order.value.order_id, '买家在订单详情取消')
    if (!authStore.isSameSession(snap)) return
    ElMessage.success('订单已取消，预占库存已释放')
    await loadOrder()
  } catch (err) {
    if (!authStore.isSameSession(snap)) return
    const e = extractApiError(err, '取消订单失败')
    if (!e.isCanceled) {
      ElMessage.error(`${e.message}（${e.code}）`)
    }
  } finally {
    cancelling.value = false
  }
}

async function submitMockPay(outcome) {
  if (!isLocalDemo || !order.value || paying.value || !authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  paying.value = true
  try {
    const res = await mockPayOrderV1(order.value.order_id, {
      simulatedOutcome: outcome
    })
    if (!authStore.isSameSession(snap)) return
    mockPayVisible.value = false
    ElMessage[outcome === 'succeeded' ? 'success' : 'info'](
      res.message || (outcome === 'succeeded' ? '模拟支付成功（演示）' : '已模拟支付失败（演示）')
    )
    await loadOrder()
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

function goBack() {
  navigateWithChunkGuard(router.push({ path: '/orders' }))
}

async function retryHydrate() {
  await authStore.hydrate({ force: true })
  await loadOrder()
}

watch(
  () => route.params.orderRef,
  () => loadOrder()
)

onMounted(() => {
  loadOrder()
})
</script>

<style scoped>
.order-detail-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
  padding-bottom: 24px;
}

.top-nav {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.back-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border-radius: var(--pbd-radius-sm);
  border: 1px solid var(--pbd-border);
  background: var(--pbd-surface);
  color: var(--pbd-text-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.back-btn:hover {
  border-color: var(--pbd-brand-border);
  color: var(--pbd-brand);
}

.panel-card {
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-lg);
  padding: 20px;
  box-shadow: var(--pbd-shadow-xs);
  min-width: 0;
}

.status-hero {
  position: relative;
  overflow: hidden;
}

.status-hero::before {
  content: '';
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  height: 3px;
  background: transparent;
}

.status-hero.state-pending::before {
  background: var(--pbd-warning);
}

.status-hero.state-paid::before {
  background: var(--pbd-success);
}

.sh-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 14px;
}

.sh-left {
  min-width: 0;
  flex: 1;
}

.sh-badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.mock-pill {
  padding: 2px 8px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 500;
  color: var(--pbd-warning);
  background: var(--pbd-warning-soft);
  border: 1px solid var(--pbd-warning-border);
}

.sh-title {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
  color: var(--pbd-text);
  font-family: var(--pbd-font-mono);
  word-break: break-all;
}

.sh-sub {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--pbd-text-muted);
}

.sh-right {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
}

.sh-total-label {
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.sh-timeline {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--pbd-border);
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 10px 16px;
}

.tl-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.tl-label {
  font-size: 11px;
  color: var(--pbd-text-subtle);
}

.tl-val {
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.sh-actions {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--pbd-border);
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.non-demo-note {
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.section-title {
  margin: 0 0 12px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 15px;
  font-weight: 700;
  color: var(--pbd-text);
}

.sub-tag {
  font-size: 11px;
  font-weight: 500;
  color: var(--pbd-warning);
  background: var(--pbd-warning-soft);
  border: 1px solid var(--pbd-warning-border);
  padding: 1px 7px;
  border-radius: 4px;
}

.table-scroll {
  width: 100%;
  overflow-x: auto;
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-sm);
}

.items-table {
  width: 100%;
  min-width: 440px;
  border-collapse: collapse;
  font-size: 13px;
}

.items-table th,
.items-table td {
  padding: 10px 12px;
  border-bottom: 1px solid var(--pbd-border);
  text-align: left;
}

.items-table tr:last-child td {
  border-bottom: none;
}

.items-table th {
  background: var(--pbd-surface-subtle);
  color: var(--pbd-text-muted);
  font-size: 12px;
  font-weight: 600;
}

.items-table .num-col {
  text-align: right;
  white-space: nowrap;
}

.item-link {
  color: var(--pbd-text);
  font-weight: 500;
}

.item-link:hover {
  color: var(--pbd-brand);
}

.table-total {
  margin-top: 12px;
  display: flex;
  align-items: baseline;
  justify-content: flex-end;
  gap: 8px;
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.payments-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.pay-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px;
  border-radius: var(--pbd-radius-md);
  background: var(--pbd-surface-subtle);
  border: 1px solid var(--pbd-border);
}

.pay-left {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.pay-no {
  font-family: var(--pbd-font-mono);
  font-size: 12px;
  font-weight: 600;
  color: var(--pbd-text);
  word-break: break-all;
}

.pay-meta,
.pay-time {
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.pay-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.note-card {
  background: var(--pbd-surface-subtle);
}

.note-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--pbd-text-secondary);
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
  .panel-card {
    padding: 14px;
  }

  .sh-top {
    flex-direction: column;
    gap: 10px;
  }

  .sh-title {
    font-size: 16px;
  }

  .sh-right {
    align-items: flex-start;
  }

  .table-scroll {
    border: none;
    border-radius: 0;
    overflow-x: visible;
  }

  .items-table {
    display: block;
    width: 100%;
    min-width: 0;
  }

  .items-table thead {
    display: none;
  }

  .items-table tbody {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }

  .items-table tr {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px 10px;
    padding: 12px;
    border: 1px solid var(--pbd-border);
    border-radius: var(--pbd-radius-md);
    background: var(--pbd-surface-subtle);
  }

  .items-table td {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: 0;
    border: none;
    text-align: left;
    min-width: 0;
  }

  .items-table td.item-name-cell {
    grid-column: 1 / -1;
    padding-bottom: 8px;
    border-bottom: 1px solid var(--pbd-border);
  }

  .items-table td.num-col {
    text-align: left;
    white-space: normal;
  }

  .items-table td[data-label]::before {
    content: attr(data-label);
    font-size: 11px;
    font-weight: 500;
    color: var(--pbd-text-subtle);
  }

  .items-table td.item-subtotal-cell {
    align-items: flex-end;
    text-align: right;
  }
}
</style>
