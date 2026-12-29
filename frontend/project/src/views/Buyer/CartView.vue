<template>
  <div class="cart-page">
    <header class="page-head">
      <div class="head-left">
        <h1 class="page-title">
          <AppIcon name="bag" :size="20" />
          <span>我的购物车</span>
        </h1>
        <p class="page-sub">按商家分组展示实时价格与可售库存，每次支持提交同一商家商品。</p>
      </div>
      <div class="head-actions">
        <router-link to="/orders" class="head-link">
          <AppIcon name="orders" :size="15" />
          <span>我的订单</span>
        </router-link>
        <el-button
          v-if="authStore.isCustomer"
          size="small"
          :loading="cartStore.loading"
          @click="refreshCart"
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

    <!-- 非买家角色提示 -->
    <section v-else-if="authStore.isAuthenticated && !authStore.isCustomer" class="panel-card">
      <EmptyState
        icon="user"
        title="当前身份暂不支持购物车"
        :description="`您当前登录为${roleLabel}账号，仅买家账号可管理购物车与提交订单。`"
      >
        <router-link to="/products">
          <el-button type="primary">返回商城首页</el-button>
        </router-link>
      </EmptyState>
    </section>

    <!-- 正常买家购物车视图 -->
    <template v-else>
      <ErrorBanner
        v-if="cartStore.error"
        class="cart-error"
        title="购物车数据同步失败"
        :message="cartStore.error"
        @retry="refreshCart"
      />

      <!-- 首次加载骨架 -->
      <section v-if="initialLoading" class="panel-card">
        <el-skeleton :rows="6" animated />
      </section>

      <!-- 空购物车 -->
      <section v-else-if="cartStore.items.length === 0" class="panel-card">
        <EmptyState
          icon="bag"
          title="购物车还是空的"
          description="浏览商品并经二次确认加入后，可在此按商家分组勾选结算。"
        >
          <router-link to="/products">
            <el-button type="primary">去逛逛商城</el-button>
          </router-link>
          <router-link v-if="isLocalDemo" to="/assistant">
            <el-button>去 AI 导购选购</el-button>
          </router-link>
        </EmptyState>
      </section>

      <!-- 商家分组列表 -->
      <template v-else>
        <div v-if="switchNotice" class="switch-notice" role="status">
          <AppIcon name="info" :size="15" />
          <span>{{ switchNotice }}</span>
        </div>

        <div class="groups-wrap">
          <section
            v-for="group in cartStore.groupedByMerchant"
            :key="String(group.merchantId)"
            class="merchant-card"
            :class="{ 'is-selected-group': activeMerchantId !== null && String(activeMerchantId) === String(group.merchantId) }"
          >
            <div class="group-header">
              <label class="group-check">
                <el-checkbox
                  :model-value="isGroupAllSelected(group)"
                  :indeterminate="isGroupIndeterminate(group)"
                  :disabled="!hasSelectableItems(group)"
                  @change="val => toggleGroupSelection(group, val)"
                />
                <AppIcon name="store" :size="16" class="store-icon" />
                <span class="merchant-name">{{ group.merchantName }}</span>
                <StatusTag
                  v-if="group.merchantId !== null && group.merchantId !== undefined"
                  tone="neutral"
                  :label="`${group.items.length} 件商品`"
                />
              </label>

              <span
                v-if="activeMerchantId !== null && String(activeMerchantId) !== String(group.merchantId)"
                class="single-merchant-hint"
              >
                单独结算组
              </span>
            </div>

            <div class="group-items">
              <article
                v-for="item in group.items"
                :key="item.cart_item_id"
                class="cart-row"
                :class="{ 'is-disabled': !canSelectItem(item) }"
              >
                <div class="row-check">
                  <el-checkbox
                    :model-value="isItemSelected(item)"
                    :disabled="!canSelectItem(item)"
                    :aria-label="`选择商品：${item.name}`"
                    @change="val => toggleItemSelection(item, val)"
                  />
                </div>

                <router-link
                  :to="`/product/${item.product_id}`"
                  class="row-thumb"
                  :aria-label="`查看 ${item.name}`"
                >
                  <SafeImage
                    :src="firstImage(item.images)"
                    :alt="item.name"
                    ratio="1 / 1"
                    fit="contain"
                  />
                </router-link>

                <div class="row-main">
                  <div class="row-title-block">
                    <router-link :to="`/product/${item.product_id}`" class="row-title">
                      {{ item.name }}
                    </router-link>
                    <div class="row-tags">
                      <StatusTag
                        v-if="item.selected_options"
                        tone="neutral"
                        :label="`规格：${item.selected_options}`"
                      />
                      <StatusTag
                        v-else
                        tone="neutral"
                        label="默认规格"
                      />
                      <StockBadge
                        :available="item.available"
                        :in-stock="item.in_stock"
                        :is-active="item.is_active"
                        :show-count="true"
                      />
                    </div>
                    <p v-if="item.warning" class="row-warning">
                      <AppIcon name="alert" :size="13" />
                      <span>{{ item.warning }}</span>
                    </p>
                  </div>

                  <div class="row-metrics">
                    <div class="metric-unit">
                      <span class="metric-label">单价</span>
                      <MoneyText :cents="item.unit_price_cents" size="sm" muted />
                    </div>

                    <div class="metric-qty">
                      <el-input-number
                        :model-value="item.quantity"
                        :min="1"
                        :max="Math.max(1, Math.min(99, item.available || 1))"
                        size="small"
                        :disabled="!item.is_active || !item.in_stock || isRowBusy(item.cart_item_id)"
                        aria-label="修改购买数量"
                        @change="val => handleQtyChange(item, val)"
                      />
                    </div>

                    <div class="metric-subtotal">
                      <span class="metric-label">小计</span>
                      <MoneyText :cents="item.line_total_cents" size="md" />
                    </div>

                    <div class="metric-del">
                      <el-popconfirm
                        title="确定移除这件商品吗？"
                        confirm-button-text="移除"
                        cancel-button-text="取消"
                        @confirm="handleDeleteItem(item)"
                      >
                        <template #reference>
                          <button
                            type="button"
                            class="del-btn"
                            :disabled="isRowBusy(item.cart_item_id)"
                            :aria-label="`移除 ${item.name}`"
                          >
                            移除
                          </button>
                        </template>
                      </el-popconfirm>
                    </div>
                  </div>
                </div>
              </article>
            </div>

            <div class="group-footer">
              <span class="group-footer-note">本组小计（已选）</span>
              <MoneyText :cents="groupSelectedCents(group)" size="md" :muted="groupSelectedCents(group) === 0" />
            </div>
          </section>
        </div>

        <!-- 诚实范围提示 -->
        <p class="honest-note">
          提示：当前购物车按实时价格与库存计算，不含优惠券、运费及收货地址；提交后将在确认页完成价格核对与库存预占。
        </p>

        <!-- 吸底结算栏（移动端自动避让底栏，绝不遮挡内容） -->
        <div class="checkout-bar" role="region" aria-label="购物车结算摘要">
          <div class="cb-left">
            <span class="cb-label">
              已选 <strong class="pbd-tabular">{{ selectedQuantity }}</strong> 件
              <template v-if="activeMerchantName"> · {{ activeMerchantName }}</template>
            </span>
            <button
              v-if="selectedIds.length > 0"
              type="button"
              class="cb-clear-btn"
              @click="clearSelection"
            >
              清空选择
            </button>
          </div>
          <div class="cb-right">
            <div class="cb-total">
              <span class="cb-total-label">合计</span>
              <MoneyText :cents="selectedTotalCents" size="lg" />
            </div>
            <el-button
              type="primary"
              size="large"
              class="cb-submit-btn"
              :disabled="selectedIds.length === 0 || cartStore.loading"
              @click="goToCheckout"
            >
              去确认订单（{{ selectedIds.length }}）
            </el-button>
          </div>
        </div>
      </template>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { useCartStore } from '@/stores/cart'
import { IS_LOCAL_DEMO_MODE, ROLE_META } from '@/utils/constants'
import { navigateWithChunkGuard } from '@/utils/chunkError'
import { buildCartItemIdentity } from '@/utils/orderGuard'
import { extractApiError } from '@/api/client'
import AppIcon from '@/components/common/AppIcon.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import MoneyText from '@/components/common/MoneyText.vue'
import SafeImage from '@/components/common/SafeImage.vue'
import StatusTag from '@/components/common/StatusTag.vue'
import StockBadge from '@/components/common/StockBadge.vue'

const router = useRouter()
const authStore = useAuthStore()
const cartStore = useCartStore()
const isLocalDemo = IS_LOCAL_DEMO_MODE

const initialLoading = ref(true)
// Map<cart_item_id, compositeIdentity> 防止同 ID 替换商品或规格后误带入旧勾选
const selectedMap = ref(new Map())
const busyItemIds = ref(new Set())
const switchNotice = ref('')

const roleLabel = computed(() => ROLE_META[authStore.role]?.label || '非买家')

function firstImage(images) {
  if (!Array.isArray(images)) return ''
  return images.find(img => typeof img === 'string' && img.trim() !== '') || ''
}

function canSelectItem(item) {
  return Boolean(item && item.is_active && item.in_stock && item.available >= item.quantity && item.available > 0)
}

function isRowBusy(cartItemId) {
  return busyItemIds.value.has(cartItemId)
}

function isItemSelected(item) {
  if (!item) return false
  return selectedMap.value.get(item.cart_item_id) === buildCartItemIdentity(item)
}

const selectedItems = computed(() =>
  cartStore.items.filter(item => isItemSelected(item) && canSelectItem(item))
)

const selectedIds = computed(() => selectedItems.value.map(i => i.cart_item_id))

const selectedQuantity = computed(() =>
  selectedItems.value.reduce((sum, i) => sum + Number(i.quantity || 0), 0)
)

const selectedTotalCents = computed(() =>
  selectedItems.value.reduce((sum, i) => sum + Number(i.line_total_cents || 0), 0)
)

const activeMerchantId = computed(() => {
  if (selectedItems.value.length === 0) return null
  return selectedItems.value[0].merchant_id ?? null
})

const activeMerchantName = computed(() => {
  if (selectedItems.value.length === 0) return ''
  const first = selectedItems.value[0]
  return first.merchant_name || (first.merchant_id ? `商家 #${first.merchant_id}` : '')
})

function hasSelectableItems(group) {
  return group.items.some(canSelectItem)
}

function isGroupAllSelected(group) {
  const selectable = group.items.filter(canSelectItem)
  return selectable.length > 0 && selectable.every(isItemSelected)
}

function isGroupIndeterminate(group) {
  const selectable = group.items.filter(canSelectItem)
  const count = selectable.filter(isItemSelected).length
  return count > 0 && count < selectable.length
}

function groupSelectedCents(group) {
  return group.items
    .filter(isItemSelected)
    .reduce((sum, i) => sum + Number(i.line_total_cents || 0), 0)
}

function syncSelectionWithCart() {
  const next = new Map()
  for (const item of cartStore.items) {
    const id = item.cart_item_id
    if (selectedMap.value.has(id)) {
      const prevIdentity = selectedMap.value.get(id)
      if (prevIdentity === buildCartItemIdentity(item) && canSelectItem(item)) {
        next.set(id, prevIdentity)
      }
    }
  }
  selectedMap.value = next
}

function toggleItemSelection(item, checked) {
  if (!canSelectItem(item)) return
  const next = new Map(selectedMap.value)
  if (!checked) {
    next.delete(item.cart_item_id)
    selectedMap.value = next
    switchNotice.value = ''
    return
  }
  if (
    activeMerchantId.value !== null &&
    String(activeMerchantId.value) !== String(item.merchant_id)
  ) {
    next.clear()
    switchNotice.value = `每次仅支持提交同一商家的商品，已切换至「${item.merchant_name || `商家 #${item.merchant_id}`}」。`
  } else {
    switchNotice.value = ''
  }
  next.set(item.cart_item_id, buildCartItemIdentity(item))
  selectedMap.value = next
}

function toggleGroupSelection(group, checked) {
  const selectable = group.items.filter(canSelectItem)
  if (selectable.length === 0) return
  const next = new Map()
  if (checked) {
    if (
      activeMerchantId.value !== null &&
      String(activeMerchantId.value) !== String(group.merchantId)
    ) {
      switchNotice.value = `每次仅支持提交同一商家的商品，已切换至「${group.merchantName}」。`
    } else {
      switchNotice.value = ''
    }
    for (const item of selectable) {
      next.set(item.cart_item_id, buildCartItemIdentity(item))
    }
  } else {
    switchNotice.value = ''
  }
  selectedMap.value = next
}

function clearSelection() {
  selectedMap.value = new Map()
  switchNotice.value = ''
}

function setRowBusy(cartItemId, busy) {
  const next = new Set(busyItemIds.value)
  if (busy) next.add(cartItemId)
  else next.delete(cartItemId)
  busyItemIds.value = next
}

async function handleQtyChange(item, nextQty) {
  const qty = Number(nextQty)
  if (!Number.isInteger(qty) || qty < 1 || qty === item.quantity) return
  setRowBusy(item.cart_item_id, true)
  try {
    await cartStore.updateQuantity(item.cart_item_id, qty)
    syncSelectionWithCart()
  } catch (err) {
    const e = extractApiError(err, '修改数量失败')
    if (!e.isCanceled) {
      ElMessage.error(`${e.message}（${e.code}）`)
      await cartStore.fetchCart({ force: true, preserveError: true }).catch(() => {})
    }
  } finally {
    setRowBusy(item.cart_item_id, false)
  }
}

async function handleDeleteItem(item) {
  setRowBusy(item.cart_item_id, true)
  try {
    await cartStore.removeItem(item.cart_item_id)
    const next = new Map(selectedMap.value)
    next.delete(item.cart_item_id)
    selectedMap.value = next
    ElMessage.success('已从购物车移除')
  } catch (err) {
    const e = extractApiError(err, '移除商品失败')
    if (!e.isCanceled) {
      ElMessage.error(`${e.message}（${e.code}）`)
      await cartStore.fetchCart({ force: true, preserveError: true }).catch(() => {})
    }
  } finally {
    setRowBusy(item.cart_item_id, false)
  }
}

async function refreshCart() {
  if (!authStore.isCustomer) return
  try {
    await cartStore.fetchCart({ force: true })
    syncSelectionWithCart()
  } catch (_) {
    // 错误已写入 cartStore.error
  }
}

async function retryHydrate() {
  await authStore.hydrate({ force: true })
  if (authStore.isCustomer) {
    await refreshCart()
  }
}

function goToCheckout() {
  if (selectedIds.value.length === 0) return
  navigateWithChunkGuard(
    router.push({
      path: '/checkout',
      query: { items: selectedIds.value.join(',') }
    })
  )
}

watch(
  () => cartStore.summaryVersion,
  () => syncSelectionWithCart()
)

onMounted(async () => {
  initialLoading.value = true
  try {
    if (authStore.isCustomer) {
      await cartStore.fetchCart({ force: true })
      syncSelectionWithCart()
    }
  } catch (_) {
    // 错误态由 ErrorBanner 展示
  } finally {
    initialLoading.value = false
  }
})
</script>

<style scoped>
.cart-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
  padding-bottom: 16px;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

.head-left {
  min-width: 0;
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
  flex-shrink: 0;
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
  white-space: nowrap;
}

.head-link:hover {
  border-color: var(--pbd-brand-border);
  color: var(--pbd-brand);
}

.panel-card,
.merchant-card {
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-lg);
  box-shadow: var(--pbd-shadow-xs);
  min-width: 0;
}

.panel-card {
  padding: 20px;
}

.cart-error {
  margin: 0;
}

.switch-notice {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  border-radius: var(--pbd-radius-md);
  background: var(--pbd-info-soft);
  border: 1px solid var(--pbd-info-border);
  color: var(--pbd-info);
  font-size: 13px;
}

.groups-wrap {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.merchant-card.is-selected-group {
  border-color: var(--pbd-brand-border);
}

.group-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--pbd-border);
  background: var(--pbd-surface-subtle);
  border-radius: var(--pbd-radius-lg) var(--pbd-radius-lg) 0 0;
}

.group-check {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  min-width: 0;
}

.store-icon {
  color: var(--pbd-text-secondary);
}

.merchant-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--pbd-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.single-merchant-hint {
  font-size: 12px;
  color: var(--pbd-text-muted);
  white-space: nowrap;
  flex-shrink: 0;
}

.group-items {
  display: flex;
  flex-direction: column;
}

.cart-row {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 16px;
  border-bottom: 1px solid var(--pbd-border);
  min-width: 0;
}

.cart-row:last-child {
  border-bottom: none;
}

.cart-row.is-disabled {
  background: var(--pbd-surface-subtle);
  opacity: 0.85;
}

.row-check {
  flex-shrink: 0;
}

.row-thumb {
  width: 76px;
  height: 76px;
  flex-shrink: 0;
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-sm);
  overflow: hidden;
  background: #ffffff;
}

.row-thumb :deep(.safe-image) {
  background: #ffffff;
  border-radius: 0;
}

.row-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.row-title-block {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.row-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--pbd-text);
  line-height: 1.4;
  word-break: break-word;
}

.row-title:hover {
  color: var(--pbd-brand);
}

.row-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.row-warning {
  margin: 0;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--pbd-warning);
}

.row-metrics {
  display: flex;
  align-items: center;
  gap: 18px;
  flex-shrink: 0;
}

.metric-unit,
.metric-subtotal {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
  min-width: 72px;
}

.metric-label {
  font-size: 11px;
  color: var(--pbd-text-subtle);
}

.del-btn {
  border: none;
  background: transparent;
  color: var(--pbd-text-muted);
  font-size: 13px;
  padding: 6px 8px;
  border-radius: var(--pbd-radius-sm);
  cursor: pointer;
  white-space: nowrap;
}

.del-btn:hover:not(:disabled) {
  color: var(--pbd-danger);
  background: var(--pbd-danger-soft);
}

.del-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.group-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding: 10px 16px;
  border-top: 1px solid var(--pbd-border);
  background: var(--pbd-surface-subtle);
  border-radius: 0 0 var(--pbd-radius-lg) var(--pbd-radius-lg);
}

.group-footer-note {
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.honest-note {
  margin: 0;
  font-size: 12px;
  color: var(--pbd-text-muted);
  line-height: 1.6;
}

.checkout-bar {
  position: sticky;
  bottom: 12px;
  z-index: 25;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding: 14px 18px;
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border-strong);
  border-radius: var(--pbd-radius-lg);
  box-shadow: var(--pbd-shadow-sm);
}

.cb-left {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.cb-clear-btn {
  border: none;
  background: transparent;
  padding: 2px 6px;
  color: var(--pbd-text-muted);
  font-size: 12px;
  cursor: pointer;
  text-decoration: underline;
}

.cb-clear-btn:hover {
  color: var(--pbd-brand);
}

.cb-right {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-left: auto;
}

.cb-total {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.cb-total-label {
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.cb-submit-btn {
  min-width: 156px;
  font-weight: 600;
}

@media (max-width: 900px) {
  .row-main {
    flex-direction: column;
    align-items: stretch;
    gap: 12px;
  }

  .row-metrics {
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 10px;
  }

  .metric-unit,
  .metric-subtotal {
    align-items: flex-start;
    min-width: 0;
  }
}

@media (max-width: 768px) {
  .cart-page {
    padding-bottom: 132px;
  }

  .checkout-bar {
    position: fixed;
    left: 0;
    right: 0;
    bottom: calc(56px + env(safe-area-inset-bottom, 0px));
    border-radius: 0;
    border-left: none;
    border-right: none;
    padding: 10px 12px;
    gap: 8px;
  }

  .cb-submit-btn {
    min-width: 132px;
    height: 38px;
    font-size: 13px;
  }
}

@media (max-width: 639px) {
  .page-title {
    font-size: 18px;
  }

  .cart-row {
    align-items: flex-start;
    gap: 10px;
    padding: 12px;
  }

  .row-thumb {
    width: 64px;
    height: 64px;
  }

  .group-header {
    padding: 10px 12px;
  }

  .cb-left {
    width: 100%;
    justify-content: space-between;
    font-size: 12px;
  }

  .cb-right {
    width: 100%;
    justify-content: space-between;
  }
}
</style>
