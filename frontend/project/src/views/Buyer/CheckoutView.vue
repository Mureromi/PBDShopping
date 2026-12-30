<template>
  <div class="checkout-page">
    <div class="top-nav">
      <button type="button" class="back-btn" @click="goBackToCart">
        <AppIcon name="arrow-left" :size="16" />
        <span>返回购物车修改</span>
      </button>
      <router-link to="/orders" class="nav-orders-link">
        <AppIcon name="orders" :size="15" />
        <span>我的订单</span>
      </router-link>
    </div>

    <header class="page-head">
      <h1 class="page-title">确认订单</h1>
      <p class="page-sub">请核对以下商品价格、数量与可售库存，确认提交后将为您预占库存。</p>
    </header>

    <!-- 身份暂时不可验证 -->
    <section v-if="authStore.isTemporarilyUnavailable" class="panel-card">
      <ErrorBanner
        title="暂时无法验证当前登录状态"
        :message="authStore.authError || '请检查网络连接后重试；未确认的订单记录已保留。'"
        @retry="retryHydrate"
      />
    </section>

    <!-- 非买家身份 -->
    <section v-else-if="authStore.isAuthenticated && !authStore.isCustomer" class="panel-card">
      <EmptyState
        icon="user"
        title="仅买家账号可确认订单"
        :description="`您当前登录为${roleLabel}账号，请切换为买家账号后操作。`"
      >
        <router-link to="/products">
          <el-button type="primary">返回商城首页</el-button>
        </router-link>
      </EmptyState>
    </section>

    <template v-else>
      <!-- 未确认提交恢复提示（断网/超时后绝不自动重复下单） -->
      <section v-if="uncertainIntents.length > 0" class="uncertain-card" role="alert">
        <div class="uncertain-head">
          <AppIcon name="alert" :size="18" />
          <strong>检测到 {{ uncertainIntents.length }} 笔待核实的订单提交</strong>
        </div>
        <p class="uncertain-desc">
          此前提交时网络响应中断，系统不会自动重复下单。您可以手动按原请求核实结果或忽略该记录。
        </p>
        <div v-for="intent in uncertainIntents" :key="intent.fingerprint" class="uncertain-item">
          <div class="uncertain-meta">
            <span class="pbd-tabular">金额：¥{{ ((intent.expectedTotalCents || 0) / 100).toFixed(2) }}</span>
            <span class="mono-id">请求键：{{ maskKey(intent.idemKey) }}</span>
          </div>
          <div class="uncertain-actions">
            <el-button
              size="small"
              type="primary"
              :loading="recoveringKey === intent.idemKey"
              @click="recoverUncertainIntent(intent)"
            >
              按原单核实
            </el-button>
            <el-button size="small" @click="dismissUncertainIntent(intent)">
              移除提示
            </el-button>
          </div>
        </div>
      </section>

      <!-- 未携带商品参数 -->
      <section v-if="cartItemIds.length === 0" class="panel-card">
        <EmptyState
          icon="bag"
          title="尚未选择待结算商品"
          description="请先在购物车中勾选同一商家的有货商品，再进入订单确认页。"
        >
          <el-button type="primary" @click="goBackToCart">返回购物车</el-button>
        </EmptyState>
      </section>

      <!-- 加载骨架 -->
      <section v-else-if="loading" class="panel-card">
        <el-skeleton :rows="7" animated />
      </section>

      <!-- 核价失败 -->
      <section v-else-if="errorState" class="panel-card">
        <ErrorBanner
          :title="`订单核价失败（${errorState.code}）`"
          :message="errorState.message"
          :trace-id="errorState.traceId"
          @retry="loadPreview"
        >
          <template #actions>
            <el-button type="primary" size="small" @click="loadPreview">重新核价</el-button>
            <el-button size="small" @click="goBackToCart">返回购物车</el-button>
          </template>
        </ErrorBanner>
      </section>

      <!-- 确认主内容 -->
      <template v-else-if="preview">
        <div v-if="submitError" class="submit-alert-wrap">
          <el-alert
            :title="submitError"
            type="error"
            show-icon
            :closable="false"
          />
          <div class="submit-alert-actions">
            <el-button size="small" type="primary" @click="loadPreview">重新核价</el-button>
            <el-button size="small" @click="goBackToCart">返回购物车修改</el-button>
          </div>
        </div>

        <el-alert
          v-if="preview.merchant_conflict"
          type="warning"
          show-icon
          :closable="false"
          title="当前勾选商品来自多个商家，每次仅支持提交同一商家的订单，请返回购物车重新选择。"
        />

        <el-alert
          v-else-if="preview.issues && preview.issues.length > 0"
          type="warning"
          show-icon
          :closable="false"
          :title="`部分商品存在校验提示：${preview.issues.join('；')}`"
        />

        <div class="checkout-grid">
          <!-- 左侧：商品明细与未开放字段说明 -->
          <div class="checkout-main">
            <section class="panel-card">
              <div class="section-head">
                <h2 class="section-title">
                  <AppIcon name="store" :size="16" />
                  <span>{{ merchantDisplayName }}</span>
                </h2>
                <StatusTag
                  :tone="preview.can_submit ? 'success' : 'warning'"
                  :label="preview.can_submit ? '价格与库存已核对' : '需调整后提交'"
                />
              </div>

              <div class="items-list">
                <article
                  v-for="item in resolvedPreviewItems"
                  :key="item.cart_item_id"
                  class="ck-item"
                  :class="{ 'has-issue': !item.ok }"
                >
                  <div class="ck-item-info">
                    <div class="ck-item-name">{{ item.product_name }}</div>
                    <div class="ck-item-meta">
                      <StatusTag
                        :tone="item.selected_options ? 'neutral' : 'neutral'"
                        :label="item.selected_options ? `规格：${item.selected_options}` : '默认规格'"
                      />
                      <span class="meta-stock pbd-tabular">可售 {{ item.available }} 件</span>
                      <StatusTag v-if="!item.is_active" tone="danger" label="已下架" />
                      <StatusTag v-else-if="!item.ok" tone="warning" :label="item.issue || '需核对'" />
                    </div>
                  </div>
                  <div class="ck-item-nums">
                    <div class="ck-unit-qty pbd-tabular">
                      <MoneyText :cents="item.unit_price_cents" size="sm" muted />
                      <span>× {{ item.quantity }}</span>
                    </div>
                    <MoneyText :cents="item.line_total_cents" size="md" />
                  </div>
                </article>
              </div>
            </section>

            <!-- 诚实说明：当前后端尚不支持的地址/配送/优惠券/发票 -->
            <section class="panel-card info-note-card">
              <h2 class="note-title">
                <AppIcon name="info" :size="16" />
                <span>结算信息说明</span>
              </h2>
              <p class="note-text">
                当前版本聚焦商品核价、库存预占与订单流转；<strong>收货地址、配送方式、优惠券及发票</strong>接口暂未接入，页面不展示模拟数据。
              </p>
              <p v-if="isLocalDemo" class="note-text demo-note">
                当前为本地演示环境，提交订单后可在订单详情中使用「模拟支付演示」，不涉及任何真实扣款。
              </p>
            </section>
          </div>

          <!-- 右侧：金额与提交栏 -->
          <aside class="checkout-aside">
            <section class="panel-card summary-card">
              <h2 class="summary-title">订单金额汇总</h2>

              <div class="sum-row">
                <span>商品件数</span>
                <span class="pbd-tabular">{{ preview.total_quantity }} 件</span>
              </div>
              <div class="sum-row">
                <span>商品总额</span>
                <MoneyText :cents="preview.total_cents" size="md" />
              </div>
              <div class="sum-row">
                <span>库存预占时长</span>
                <span class="pbd-tabular">{{ lockDurationText }}</span>
              </div>
              <div class="sum-row muted-row">
                <span>运费 / 优惠</span>
                <span>当前接口未接入</span>
              </div>

              <div class="sum-divider" />

              <div class="sum-total-row">
                <span>应付总额</span>
                <MoneyText :cents="preview.total_cents" size="xl" />
              </div>

              <div class="sum-actions">
                <el-button
                  type="primary"
                  size="large"
                  class="submit-btn"
                  :loading="submitting"
                  :disabled="!preview.can_submit || preview.merchant_conflict || submitting || !isFreshSnapshot"
                  @click="handleSubmitOrder"
                >
                  提交订单
                </el-button>
                <el-button size="large" class="back-secondary-btn" @click="goBackToCart">
                  返回购物车核对
                </el-button>
              </div>
            </section>
          </aside>
        </div>
      </template>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { useCartStore } from '@/stores/cart'
import { IS_LOCAL_DEMO_MODE, ROLE_META } from '@/utils/constants'
import { navigateWithChunkGuard } from '@/utils/chunkError'
import { extractApiError } from '@/api/client'
import { createOrderV1, previewOrderV1 } from '@/api/trade'
import {
  buildCartItemIdentity,
  buildIntentFingerprint,
  listUncertainIntents,
  makeIdemKey,
  readPendingIntentMap,
  removePendingIntent,
  resolvePreviewItemsWithOptions,
  toExpectedOrderItems,
  writePendingIntentMap
} from '@/utils/orderGuard'
import AppIcon from '@/components/common/AppIcon.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import MoneyText from '@/components/common/MoneyText.vue'
import StatusTag from '@/components/common/StatusTag.vue'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const cartStore = useCartStore()
const isLocalDemo = IS_LOCAL_DEMO_MODE

const loading = ref(false)
const submitting = ref(false)
const recoveringKey = ref('')
const errorState = ref(null)
const submitError = ref('')
const preview = ref(null)
const isFreshSnapshot = ref(false)
const cartIdentitySnap = ref({}) // cart_item_id -> { identity, selected_options, merchant_name }
const uncertainIntents = ref([])

const roleLabel = computed(() => ROLE_META[authStore.role]?.label || '非买家')

const cartItemIds = computed(() => {
  const raw = String(route.query.items || '')
  if (!raw) return []
  const ids = raw
    .split(',')
    .map(s => Number(s.trim()))
    .filter(n => Number.isInteger(n) && n > 0)
  return Array.from(new Set(ids))
})

const resolvedPreviewItems = computed(() =>
  resolvePreviewItemsWithOptions(preview.value?.items || [], cartIdentitySnap.value)
)

const merchantDisplayName = computed(() => {
  if (!preview.value) return '待核对商家'
  if (preview.value.merchant_conflict) return '存在多家商家'
  const firstId = resolvedPreviewItems.value[0]?.cart_item_id
  const cachedName = firstId ? cartIdentitySnap.value[String(firstId)]?.merchant_name : ''
  if (cachedName) return cachedName
  return preview.value.merchant_id ? `商家 #${preview.value.merchant_id}` : '商家待确认'
})

const lockDurationText = computed(() => {
  const sec = Number(preview.value?.ttl_seconds || 0)
  if (!sec) return '以系统为准'
  return sec >= 60 ? `${Math.round(sec / 60)} 分钟` : `${sec} 秒`
})

function maskKey(k) {
  const s = String(k || '')
  if (s.length <= 10) return s || '—'
  return `${s.slice(0, 7)}…${s.slice(-4)}`
}

function refreshUncertainList() {
  uncertainIntents.value = authStore.isCustomer ? listUncertainIntents(authStore.username) : []
}

async function loadPreview() {
  if (!authStore.isCustomer || cartItemIds.value.length === 0) {
    preview.value = null
    return
  }
  const snap = authStore.snapshotSession()
  loading.value = true
  errorState.value = null
  submitError.value = ''
  isFreshSnapshot.value = false

  try {
    const cartData = await cartStore.fetchCart({ force: true })
    if (!authStore.isSameSession(snap)) return
    const snapMap = {}
    for (const item of cartData?.items || []) {
      snapMap[String(item.cart_item_id)] = {
        identity: buildCartItemIdentity(item),
        selected_options: item.selected_options || '',
        item_token: item.item_token || '',
        merchant_name: item.merchant_name || ''
      }
    }
    const pv = await previewOrderV1(cartItemIds.value)
    if (!authStore.isSameSession(snap)) return

    // 校验核价行与购物车快照一致（含 item_token，避免行 ID 复用混入旧核价）
    const validIdentity = (pv.items || []).every(pi => {
      const live = snapMap[String(pi.cart_item_id)]
      if (!live) return false
      const [cid, pid] = live.identity.split('|')
      const tokenOk = !pi.item_token || !live.item_token || String(pi.item_token) === String(live.item_token)
      return Number(cid) === Number(pi.cart_item_id) && Number(pid) === Number(pi.product_id) && tokenOk
    })
    cartIdentitySnap.value = snapMap
    preview.value = pv
    isFreshSnapshot.value = validIdentity
    if (!validIdentity) {
      submitError.value = '购物车商品刚刚发生变动，请点击「重新核价」或返回购物车确认。'
    }
  } catch (err) {
    if (!authStore.isSameSession(snap)) return
    const e = extractApiError(err, '获取核价信息失败')
    if (!e.isCanceled) {
      errorState.value = e
    }
  } finally {
    if (authStore.isSameSession(snap)) {
      loading.value = false
    }
  }
}

async function handleSubmitOrder() {
  if (!preview.value || !preview.value.can_submit || submitting.value || !isFreshSnapshot.value) return
  if (!authStore.ensureWriteAllowed()) return

  const snap = authStore.snapshotSession()
  const itemsWithOptions = resolvedPreviewItems.value
  const totalCents = Number(preview.value.total_cents)
  const fingerprint = buildIntentFingerprint(itemsWithOptions, totalCents)
  const pendingMap = readPendingIntentMap(snap.username)
  const existing = pendingMap[fingerprint]
  const idemKey = existing?.idemKey || makeIdemKey()
  const expectedItems = toExpectedOrderItems(itemsWithOptions, { includeSelectedOptions: true })

  pendingMap[fingerprint] = {
    idemKey,
    cartItemIds: cartItemIds.value,
    expectedTotalCents: totalCents,
    expectedItems,
    uncertain: false,
    createdAt: Date.now()
  }
  writePendingIntentMap(snap.username, pendingMap)

  submitting.value = true
  submitError.value = ''

  try {
    const res = await createOrderV1({
      cartItemIds: cartItemIds.value,
      expectedTotalCents: totalCents,
      expectedItems,
      idempotencyKey: idemKey
    })
    if (!authStore.isSameSession(snap)) return
    removePendingIntent(snap.username, fingerprint)
    refreshUncertainList()
    await cartStore.fetchCart({ force: true, preserveError: true }).catch(() => {})
    ElMessage.success(res.idempotent_replay ? '已找回原提交订单，未重复下单' : '订单提交成功，已为您预占库存')
    navigateWithChunkGuard(router.push({ path: `/orders/${encodeURIComponent(res.order.order_no)}` }))
  } catch (err) {
    if (!authStore.isSameSession(snap)) return
    const e = extractApiError(err, '订单提交失败')
    if (e.isCanceled) return

    if (e.isUnavailable || e.status >= 500 || e.status === 0) {
      const updated = readPendingIntentMap(snap.username)
      if (updated[fingerprint]) {
        updated[fingerprint].uncertain = true
        writePendingIntentMap(snap.username, updated)
      }
      refreshUncertainList()
      submitError.value = `${e.message}。请求状态待核实，系统已保留原请求记录，请勿盲目重复新建。`
      return
    }

    // 明确的业务校验失败（如价格/商品变动），清理待定记录并要求重新核价
    removePendingIntent(snap.username, fingerprint)
    refreshUncertainList()
    isFreshSnapshot.value = false
    submitError.value = `${e.message}（${e.code}），请点击「重新核价」或返回购物车重新选择。`
  } finally {
    if (authStore.isSameSession(snap)) {
      submitting.value = false
    }
  }
}

async function recoverUncertainIntent(intent) {
  if (!intent || recoveringKey.value || !authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  recoveringKey.value = intent.idemKey
  try {
    const res = await createOrderV1({
      cartItemIds: intent.cartItemIds,
      expectedTotalCents: intent.expectedTotalCents,
      expectedItems: intent.expectedItems,
      idempotencyKey: intent.idemKey
    })
    if (!authStore.isSameSession(snap)) return
    removePendingIntent(snap.username, intent.fingerprint)
    refreshUncertainList()
    await cartStore.fetchCart({ force: true, preserveError: true }).catch(() => {})
    ElMessage.success(res.idempotent_replay ? '已恢复原订单记录' : '订单已确认创建')
    navigateWithChunkGuard(router.push({ path: `/orders/${encodeURIComponent(res.order.order_no)}` }))
  } catch (err) {
    if (!authStore.isSameSession(snap)) return
    const e = extractApiError(err, '核实订单失败')
    if (!e.isCanceled) {
      ElMessage.warning(`${e.message}（${e.code}）`)
    }
  } finally {
    recoveringKey.value = ''
  }
}

function dismissUncertainIntent(intent) {
  removePendingIntent(authStore.username, intent.fingerprint)
  refreshUncertainList()
}

function goBackToCart() {
  navigateWithChunkGuard(router.push({ path: '/cart' }))
}

async function retryHydrate() {
  await authStore.hydrate({ force: true })
  if (authStore.isCustomer) {
    refreshUncertainList()
    await loadPreview()
  }
}

watch(
  () => route.query.items,
  () => {
    loadPreview()
  }
)

onMounted(async () => {
  refreshUncertainList()
  await loadPreview()
})
</script>

<style scoped>
.checkout-page {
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
  gap: 12px;
}

.back-btn,
.nav-orders-link {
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
  white-space: nowrap;
}

.back-btn:hover,
.nav-orders-link:hover {
  border-color: var(--pbd-brand-border);
  color: var(--pbd-brand);
}

.page-title {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--pbd-text);
}

.page-sub {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--pbd-text-muted);
}

.panel-card {
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-lg);
  padding: 18px;
  box-shadow: var(--pbd-shadow-xs);
  min-width: 0;
}

.uncertain-card {
  background: var(--pbd-warning-soft);
  border: 1px solid var(--pbd-warning-border);
  border-radius: var(--pbd-radius-lg);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.uncertain-head {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--pbd-warning);
  font-size: 14px;
}

.uncertain-desc {
  margin: 0;
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.uncertain-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 12px;
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-warning-border);
  border-radius: var(--pbd-radius-sm);
}

.uncertain-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 13px;
  color: var(--pbd-text);
}

.mono-id {
  font-family: var(--pbd-font-mono);
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.uncertain-actions {
  display: flex;
  gap: 8px;
}

.submit-alert-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.submit-alert-actions {
  display: flex;
  gap: 8px;
}

.checkout-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 320px;
  gap: 16px;
  align-items: start;
}

.checkout-main {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--pbd-border);
}

.section-title {
  margin: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 15px;
  font-weight: 700;
  color: var(--pbd-text);
}

.items-list {
  display: flex;
  flex-direction: column;
}

.ck-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 0;
  border-bottom: 1px solid var(--pbd-border);
}

.ck-item:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

.ck-item.has-issue {
  background: var(--pbd-warning-soft);
  margin: 0 -18px;
  padding: 14px 18px;
}

.ck-item-info {
  flex: 1;
  min-width: 0;
}

.ck-item-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--pbd-text);
  line-height: 1.4;
  word-break: break-word;
}

.ck-item-meta {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.meta-stock {
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.ck-item-nums {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 4px;
  flex-shrink: 0;
}

.ck-unit-qty {
  display: flex;
  align-items: baseline;
  gap: 6px;
  font-size: 12px;
  color: var(--pbd-text-secondary);
}

.info-note-card {
  background: var(--pbd-surface-subtle);
}

.note-title {
  margin: 0 0 8px;
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  font-weight: 600;
  color: var(--pbd-text);
}

.note-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--pbd-text-secondary);
}

.note-text.demo-note {
  margin-top: 6px;
  color: var(--pbd-warning);
}

.summary-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.summary-title {
  margin: 0 0 4px;
  font-size: 15px;
  font-weight: 700;
  color: var(--pbd-text);
}

.sum-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.sum-row.muted-row {
  color: var(--pbd-text-subtle);
  font-size: 12px;
}

.sum-divider {
  height: 1px;
  background: var(--pbd-border);
  margin: 4px 0;
}

.sum-total-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  font-size: 14px;
  font-weight: 600;
  color: var(--pbd-text);
}

.sum-actions {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.submit-btn,
.back-secondary-btn {
  width: 100%;
  margin-left: 0;
}

@media (max-width: 900px) {
  .checkout-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 639px) {
  .panel-card {
    padding: 14px;
  }

  .ck-item {
    flex-direction: column;
    align-items: stretch;
    gap: 10px;
  }

  .ck-item-nums {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
  }

  .ck-item.has-issue {
    margin: 0 -14px;
    padding: 14px;
  }
}
</style>
