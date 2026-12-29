<template>
  <div class="product-detail">
    <!-- 顶部面包屑与返回导航 -->
    <div class="detail-nav">
      <button type="button" class="back-btn" @click="goBack">
        <AppIcon name="arrow-left" :size="16" />
        <span>返回商品列表</span>
      </button>
      <div v-if="!loading && !errorState && product.id" class="breadcrumb-trail">
        <span class="crumb-cat">{{ product.categoryName || '商品分类' }}</span>
        <span class="crumb-sep">/</span>
        <span class="crumb-current">{{ product.name }}</span>
      </div>
    </div>

    <!-- 加载态 -->
    <div v-if="loading" class="state-card">
      <div class="detail-skeleton">
        <el-skeleton animated>
          <template #template>
            <el-skeleton-item variant="image" style="width: 100%; aspect-ratio: 1 / 1; border-radius: 8px" />
          </template>
        </el-skeleton>
        <el-skeleton :rows="7" animated />
      </div>
    </div>

    <!-- 错误态（支持手动重试） -->
    <div v-else-if="errorState" class="state-card">
      <ErrorBanner
        :title="`商品加载失败（${errorState.code}）`"
        :message="errorState.message"
        :trace-id="errorState.traceId"
        @retry="fetchProductDetail(route.params.id)"
      >
        <template #actions>
          <el-button type="primary" size="small" @click="fetchProductDetail(route.params.id)">
            重试
          </el-button>
          <el-button size="small" @click="goBack">返回列表</el-button>
        </template>
      </ErrorBanner>
    </div>

    <!-- 商品主信息区 -->
    <template v-else>
      <section class="detail-card">
        <!-- 左侧 1:1 contain 图片区 -->
        <div class="media-panel">
          <div class="media-stage">
            <SafeImage
              :src="activeImageUrl"
              :alt="product.name"
              ratio="1 / 1"
              fit="contain"
              :lazy="false"
            />
          </div>

          <div v-if="formattedImages.length > 1" class="thumb-strip" role="tablist" aria-label="商品图片缩略图">
            <button
              v-for="(img, idx) in formattedImages"
              :key="idx"
              type="button"
              class="thumb-btn"
              :class="{ active: idx === activeImageIndex }"
              :aria-label="`查看第 ${idx + 1} 张图片`"
              :aria-selected="idx === activeImageIndex"
              @click="activeImageIndex = idx"
            >
              <SafeImage :src="img" :alt="`${product.name} 缩略图 ${idx + 1}`" ratio="1 / 1" fit="contain" />
            </button>
          </div>
        </div>

        <!-- 右侧商品信息与购买操作 -->
        <div class="info-panel">
          <div class="badge-row">
            <StatusTag tone="neutral" :label="product.categoryName || '未分类'" />
            <StockBadge
              :available="product.available"
              :in-stock="product.inStock"
              :is-active="product.isActive"
              :show-count="true"
            />
            <span class="meta-id">商品编号 #{{ product.id }}</span>
          </div>

          <h1 class="detail-title">{{ product.name }}</h1>

          <div class="price-box">
            <div class="price-row">
              <span class="price-label">销售价</span>
              <MoneyText :amount="product.price" size="xl" />
            </div>
            <div class="stock-meta-row pbd-tabular">
              <span>当前可售 <strong>{{ product.available }}</strong> 件</span>
              <span v-if="product.reserved > 0" class="meta-dot">·</span>
              <span v-if="product.reserved > 0">预占中 {{ product.reserved }} 件</span>
              <span v-if="product.merchantId" class="meta-dot">·</span>
              <span v-if="product.merchantId">商家编号 #{{ product.merchantId }}</span>
            </div>
          </div>

          <!-- 购买数量与加购操作 -->
          <div class="purchase-box">
            <div class="qty-row">
              <span class="field-label">购买数量</span>
              <el-input-number
                v-model="quantity"
                :min="1"
                :max="maxSelectableQty"
                :disabled="!canPurchase || creatingPreview"
                controls-position="right"
              />
              <span v-if="product.isActive && product.inStock" class="qty-hint">
                （单次最多可选 {{ maxSelectableQty }} 件）
              </span>
            </div>

            <div class="action-group">
              <template v-if="authStore.isTemporarilyUnavailable">
                <el-button type="primary" size="large" @click="retryHydrate">
                  重新验证登录状态
                </el-button>
              </template>
              <template v-else-if="!authStore.isAuthenticated">
                <el-button
                  type="primary"
                  size="large"
                  class="primary-action-btn"
                  @click="goToLogin"
                >
                  <AppIcon name="user" :size="16" style="margin-right: 6px" />
                  登录后加入购物车
                </el-button>
              </template>
              <template v-else-if="authStore.isCustomer">
                <el-button
                  type="primary"
                  size="large"
                  class="primary-action-btn"
                  :disabled="!canPurchase"
                  :loading="creatingPreview"
                  @click="openConfirmPreview"
                >
                  <AppIcon name="cart" :size="16" style="margin-right: 6px" />
                  {{ purchaseButtonLabel }}
                </el-button>
              </template>
              <template v-else>
                <el-button size="large" disabled class="primary-action-btn">
                  仅买家账号可加入购物车
                </el-button>
              </template>

              <router-link
                v-if="isLocalDemo"
                to="/assistant"
                class="secondary-link-btn"
              >
                <AppIcon name="spark" :size="16" />
                <span>去 AI 导购选购</span>
              </router-link>
            </div>

            <el-alert
              v-if="authStore.isTemporarilyUnavailable"
              class="inline-notice"
              type="warning"
              show-icon
              :closable="false"
              title="暂时无法验证当前登录状态，恢复连接后可继续加购。"
            />
            <el-alert
              v-else-if="authStore.isAuthenticated && !authStore.isCustomer"
              class="inline-notice"
              type="info"
              show-icon
              :closable="false"
              :title="`当前登录身份为${currentRoleLabel}，仅买家账号支持加购与下单操作。`"
            />
            <el-alert
              v-else-if="!product.isActive"
              class="inline-notice"
              type="warning"
              show-icon
              :closable="false"
              title="该商品已下架，暂不支持加入购物车。"
            />
            <p v-else class="confirm-note">
              <AppIcon name="check-circle" :size="14" />
              <span>点击加入购物车后将实时核对价格与库存，经您二次确认后生效。</span>
            </p>
          </div>

          <div class="service-strip">
            <div class="service-item">
              <AppIcon name="package" :size="15" />
              <span>实时可售库存</span>
            </div>
            <div class="service-item">
              <AppIcon name="check-circle" :size="15" />
              <span>加购二次确认</span>
            </div>
            <div class="service-item">
              <AppIcon name="truck" :size="15" />
              <span>物流追踪待后续开放</span>
            </div>
          </div>
        </div>
      </section>

      <!-- 商品详情、规格、评价与配送（诚实空态，无虚假数据） -->
      <section class="detail-body-card">
        <div class="content-block">
          <h2 class="block-title">商品简介</h2>
          <p class="desc-text">{{ product.description || '暂无详情描述。' }}</p>
        </div>

        <div class="block-divider" />

        <div class="content-block">
          <h2 class="block-title">核实规格参数</h2>
          <div v-if="product.specs.length > 0" class="specs-table-scroll">
            <table class="specs-table">
              <thead>
                <tr>
                  <th class="col-key">属性</th>
                  <th class="col-val">参数值</th>
                  <th class="col-status">核验状态</th>
                  <th class="col-src">来源说明</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(row, idx) in product.specs" :key="`${row.key}-${idx}`">
                  <td class="col-key">{{ row.key }}</td>
                  <td class="col-val">{{ row.value }}</td>
                  <td class="col-status">
                    <StatusTag
                      :tone="row.verified ? 'success' : 'neutral'"
                      :label="row.verified ? '已核实' : '待核实'"
                    />
                  </td>
                  <td class="col-src">{{ row.source_note || '—' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <EmptyState
            v-else
            icon="info"
            title="暂无结构化规格参数"
            description="该商品暂未录入可核验的结构化规格信息。"
          />
        </div>

        <div class="block-divider" />

        <div class="content-block">
          <h2 class="block-title">商品评价与物流服务</h2>
          <div class="honest-grid">
            <div class="honest-box">
              <div class="honest-head">
                <AppIcon name="message" :size="16" />
                <span>商品评价</span>
              </div>
              <p class="honest-text">
                当前版本暂未接入评价接口，页面不展示模拟评价内容，后续阶段将按真实数据开放。
              </p>
            </div>
            <div class="honest-box">
              <div class="honest-head">
                <AppIcon name="truck" :size="16" />
                <span>配送与物流</span>
              </div>
              <p class="honest-text">
                当前为商品选品与模拟交易阶段，暂未接入承运商与物流轨迹查询接口。
              </p>
            </div>
          </div>
        </div>
      </section>
    </template>

    <!-- 正式二次确认加购弹窗（复用真实 M5.3 cart confirmations API） -->
    <el-dialog
      v-model="previewDialogVisible"
      title="确认加入购物车"
      width="min(460px, calc(100vw - 24px))"
      :close-on-click-modal="!confirmingAdd"
      :close-on-press-escape="!confirmingAdd"
      :show-close="!confirmingAdd"
      append-to-body
      class="confirm-add-dialog"
      @close="handleDialogClosed"
    >
      <div v-if="activePreview" class="pv-body">
        <div class="pv-product">
          <div class="pv-thumb">
            <SafeImage :src="activeImageUrl" :alt="activePreview.product_name" ratio="1 / 1" fit="contain" />
          </div>
          <div class="pv-product-info">
            <div class="pv-name">{{ activePreview.product_name }}</div>
            <div class="pv-meta">
              <MoneyText :amount="activePreview.unit_price" size="md" />
              <span class="pv-qty">× {{ activePreview.quantity }}</span>
            </div>
          </div>
        </div>

        <div class="pv-summary">
          <div class="pv-row">
            <span>本次金额小计</span>
            <MoneyText :amount="activePreview.line_total" size="md" />
          </div>
          <div class="pv-row">
            <span>实时可售库存</span>
            <span class="pbd-tabular">{{ activePreview.available }} 件</span>
          </div>
          <div class="pv-row">
            <span>购物袋数量变化</span>
            <span class="pbd-tabular">
              {{ activePreview.current_cart_quantity }} 件 → <strong>{{ activePreview.projected_cart_quantity }} 件</strong>
            </span>
          </div>
          <div v-if="activePreview.expires_at" class="pv-row">
            <span>确认有效期至</span>
            <span class="pbd-tabular">{{ formatExpiryTime(activePreview.expires_at) }}</span>
          </div>
          <div class="pv-row">
            <span>确认单号</span>
            <span class="pv-token">{{ maskToken(activePreview.confirmation_token) }}</span>
          </div>
        </div>

        <el-alert
          v-if="previewFeedback"
          :title="previewFeedback"
          :type="previewFeedbackType"
          show-icon
          :closable="false"
          class="pv-alert"
        />
      </div>

      <template #footer>
        <div class="pv-footer">
          <el-button
            :disabled="confirmingAdd"
            @click="handleCancelClick"
          >
            {{ activePreview && activePreview.status === 'CONSUMED' ? '留在当前页' : '取消' }}
          </el-button>

          <router-link
            v-if="activePreview && activePreview.status === 'CONSUMED'"
            to="/cart"
            class="pv-goto-cart"
            @click="previewDialogVisible = false"
          >
            前往购物袋结算
          </router-link>

          <el-button
            v-else-if="activePreview && activePreview.status !== 'PENDING'"
            type="primary"
            :loading="creatingPreview"
            @click="refreshPreviewAfterStale"
          >
            重新核价并确认
          </el-button>

          <el-button
            v-else-if="activePreview"
            type="primary"
            :loading="confirmingAdd"
            @click="handleConfirmAdd"
          >
            确认加入购物车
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
import { useCartStore } from '@/stores/cart'
import { IS_LOCAL_DEMO_MODE, ROLE_META } from '@/utils/constants'
import { navigateWithChunkGuard } from '@/utils/chunkError'
import { extractApiError } from '@/api/client'
import { fetchProductDetailV1 } from '@/api/catalog'
import AppIcon from '@/components/common/AppIcon.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import MoneyText from '@/components/common/MoneyText.vue'
import SafeImage from '@/components/common/SafeImage.vue'
import StatusTag from '@/components/common/StatusTag.vue'
import StockBadge from '@/components/common/StockBadge.vue'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const cartStore = useCartStore()
const isLocalDemo = IS_LOCAL_DEMO_MODE

const loading = ref(true)
const errorState = ref(null)
const quantity = ref(1)
const activeImageIndex = ref(0)
let detailRequestSeq = 0

const creatingPreview = ref(false)
const confirmingAdd = ref(false)
const previewDialogVisible = ref(false)
const activePreview = ref(null)
const previewFeedback = ref('')
const previewFeedbackType = ref('info')
let previewSessionSnap = null
let handledCancelOnClose = false

const product = ref({
  id: '',
  name: '',
  categoryName: '',
  merchantId: null,
  price: '0.00',
  images: [],
  description: '',
  available: 0,
  reserved: 0,
  isActive: true,
  inStock: false,
  version: 0,
  specs: []
})

const formattedImages = computed(() =>
  (product.value.images || []).filter(img => typeof img === 'string' && img.trim() !== '')
)

const activeImageUrl = computed(() => {
  if (formattedImages.value.length === 0) return ''
  return formattedImages.value[activeImageIndex.value] || formattedImages.value[0]
})

const maxSelectableQty = computed(() => {
  const avail = Number(product.value.available) || 0
  return Math.max(1, Math.min(99, avail))
})

const canPurchase = computed(() =>
  Boolean(product.value.id && product.value.isActive && product.value.inStock && product.value.available > 0)
)

const purchaseButtonLabel = computed(() => {
  if (!product.value.isActive) return '商品已下架'
  if (!product.value.inStock || product.value.available <= 0) return '暂时缺货'
  return '加入购物车'
})

const currentRoleLabel = computed(() => ROLE_META[authStore.role]?.label || '非买家')

function maskToken(token) {
  const s = String(token || '')
  if (s.length <= 12) return s ? `${s.slice(0, 4)}…` : '—'
  return `${s.slice(0, 8)}…${s.slice(-4)}`
}

function formatExpiryTime(raw) {
  if (!raw) return ''
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return String(raw)
  return date.toLocaleTimeString('zh-CN', { hour12: false })
}

async function fetchProductDetail(id, { silent = false } = {}) {
  if (!id) {
    errorState.value = { code: 'INVALID_ID', message: '无效的商品编号', traceId: '' }
    loading.value = false
    return
  }

  const seq = ++detailRequestSeq
  if (!silent) {
    loading.value = true
    errorState.value = null
  }

  try {
    const apiData = await fetchProductDetailV1(id)
    if (seq !== detailRequestSeq) return
    product.value = {
      id: apiData.product_id,
      name: apiData.product_name,
      categoryName: apiData.category_name || '',
      merchantId: apiData.merchant_id ?? null,
      price: apiData.price,
      description: apiData.description || '',
      images: Array.isArray(apiData.images) ? apiData.images : [],
      available: Number(apiData.available ?? 0),
      reserved: Number(apiData.reserved ?? 0),
      isActive: apiData.is_active !== false,
      inStock: Boolean(apiData.in_stock),
      version: Number(apiData.version ?? 0),
      specs: Array.isArray(apiData.specs) ? apiData.specs : []
    }
    if (activeImageIndex.value >= formattedImages.value.length) {
      activeImageIndex.value = 0
    }
    if (quantity.value > maxSelectableQty.value) {
      quantity.value = maxSelectableQty.value
    }
  } catch (error) {
    if (seq !== detailRequestSeq) return
    if (!silent) {
      errorState.value = extractApiError(error, '商品加载失败')
    }
  } finally {
    if (seq === detailRequestSeq && !silent) {
      loading.value = false
    }
  }
}

function goBack() {
  navigateWithChunkGuard(router.push({ path: '/products', query: route.query }))
}

function goToLogin() {
  navigateWithChunkGuard(
    router.push({
      path: '/login',
      query: { redirect: route.fullPath }
    })
  )
}

async function retryHydrate() {
  await authStore.hydrate({ force: true })
}

async function openConfirmPreview() {
  if (!canPurchase.value || creatingPreview.value) return
  if (!authStore.ensureWriteAllowed()) {
    if (!authStore.isAuthenticated) {
      ElMessage.warning('请先登录买家账号后再加入购物车')
      goToLogin()
    }
    return
  }
  const snap = authStore.snapshotSession()
  creatingPreview.value = true
  previewFeedback.value = ''
  previewFeedbackType.value = 'info'
  handledCancelOnClose = false

  try {
    const pv = await cartStore.createPreview({
      productId: product.value.id,
      quantity: quantity.value
    })
    if (!authStore.isSameSession(snap)) return
    previewSessionSnap = snap
    activePreview.value = { ...pv }
    previewDialogVisible.value = true
  } catch (err) {
    if (!authStore.isSameSession(snap)) return
    const e = extractApiError(err, '创建加购确认单失败')
    if (e.isCanceled) return
    ElMessage.error(`${e.message}（${e.code}）`)
    if (['OUT_OF_STOCK', 'PRODUCT_DELISTED', 'PRICE_CHANGED'].includes(e.code)) {
      await fetchProductDetail(product.value.id, { silent: true })
    }
  } finally {
    creatingPreview.value = false
  }
}

async function handleConfirmAdd() {
  if (!activePreview.value || confirmingAdd.value) return
  if (!authStore.ensureWriteAllowed() || !authStore.isSameSession(previewSessionSnap)) {
    previewFeedback.value = '登录状态已变化，请关闭弹窗后重新操作'
    previewFeedbackType.value = 'warning'
    return
  }
  const snap = previewSessionSnap
  confirmingAdd.value = true
  previewFeedback.value = ''

  try {
    const res = await cartStore.confirmAdd(activePreview.value.confirmation_token)
    if (!res || !authStore.isSameSession(snap)) return
    activePreview.value.status = res.status
    if (res.status === 'CONSUMED') {
      previewFeedback.value = res.idempotent_replay
        ? `幂等保护生效：${res.message}（购物袋当前共 ${res.final_quantity} 件）`
        : `${res.message || '已加入购物车'}（购物袋当前共 ${res.final_quantity} 件）`
      previewFeedbackType.value = res.idempotent_replay ? 'info' : 'success'
      ElMessage.success(res.idempotent_replay ? '该确认单已处理过，未重复加购' : '已加入购物车')
      await fetchProductDetail(product.value.id, { silent: true })
    } else {
      previewFeedback.value = res.message || `当前状态：${res.status}，请重新核价`
      previewFeedbackType.value = 'warning'
      await fetchProductDetail(product.value.id, { silent: true })
    }
  } catch (err) {
    if (!authStore.isSameSession(snap)) return
    const e = extractApiError(err, '确认加购失败')
    if (e.isCanceled) return
    previewFeedback.value = `${e.message}（${e.code}）`
    previewFeedbackType.value = 'error'
    if (e.code === 'PREVIEW_EXPIRED') activePreview.value.status = 'EXPIRED'
    if (e.code === 'PREVIEW_CANCELLED') activePreview.value.status = 'CANCELLED'
    if (['PRICE_CHANGED', 'OUT_OF_STOCK', 'PRODUCT_DELISTED'].includes(e.code)) {
      activePreview.value.status = 'REJECTED'
      await fetchProductDetail(product.value.id, { silent: true })
    }
  } finally {
    confirmingAdd.value = false
  }
}

async function cancelPendingPreviewBestEffort(preview, snap) {
  if (!preview || preview.status !== 'PENDING' || !preview.confirmation_token) return
  if (snap && !authStore.isSameSession(snap)) return
  try {
    await cartStore.cancelPreview(preview.confirmation_token)
  } catch (_) {
    // 取消失败不阻塞用户关闭弹窗
  }
}

async function handleCancelClick() {
  if (activePreview.value && activePreview.value.status === 'PENDING' && !handledCancelOnClose) {
    handledCancelOnClose = true
    await cancelPendingPreviewBestEffort(activePreview.value, previewSessionSnap)
  }
  previewDialogVisible.value = false
}

async function handleDialogClosed() {
  if (previewDialogVisible.value) return
  if (activePreview.value && activePreview.value.status === 'PENDING' && !handledCancelOnClose) {
    handledCancelOnClose = true
    await cancelPendingPreviewBestEffort(activePreview.value, previewSessionSnap)
  }
  activePreview.value = null
  previewFeedback.value = ''
  previewSessionSnap = null
}

async function refreshPreviewAfterStale() {
  previewDialogVisible.value = false
  await fetchProductDetail(product.value.id, { silent: true })
  if (canPurchase.value) {
    await openConfirmPreview()
  }
}

onMounted(() => {
  fetchProductDetail(route.params.id)
})

watch(
  () => route.params.id,
  (newId) => {
    quantity.value = 1
    activeImageIndex.value = 0
    previewDialogVisible.value = false
    activePreview.value = null
    if (newId) fetchProductDetail(newId)
  }
)
</script>

<style scoped>
.product-detail {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
  max-width: 100%;
}

.detail-nav {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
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
  white-space: nowrap;
  flex-shrink: 0;
}

.back-btn:hover {
  border-color: var(--pbd-brand-border);
  color: var(--pbd-brand);
}

.breadcrumb-trail {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.crumb-cat {
  white-space: nowrap;
  flex-shrink: 0;
}

.crumb-current {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--pbd-text-secondary);
}

.state-card,
.detail-card,
.detail-body-card {
  width: 100%;
  max-width: 100%;
  min-width: 0;
  box-sizing: border-box;
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-lg);
  padding: 24px;
  box-shadow: var(--pbd-shadow-xs);
}

.detail-skeleton {
  display: grid;
  grid-template-columns: minmax(0, 420px) minmax(0, 1fr);
  gap: 28px;
}

/* 主网格使用 minmax(0, ...) 彻底避免 360/390px 溢出 */
.detail-card {
  display: grid;
  grid-template-columns: minmax(0, 440px) minmax(0, 1fr);
  gap: 32px;
  align-items: start;
}

.media-panel {
  min-width: 0;
  max-width: 100%;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.media-stage {
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-md);
  overflow: hidden;
  background: #ffffff;
}

.media-stage :deep(.safe-image) {
  background: #ffffff;
  border-radius: 0;
}

.media-stage :deep(.fit-contain) {
  padding: 16px;
}

.thumb-strip {
  display: flex;
  gap: 8px;
  overflow-x: auto;
  padding-bottom: 2px;
}

.thumb-btn {
  width: 64px;
  height: 64px;
  padding: 0;
  flex-shrink: 0;
  border-radius: var(--pbd-radius-sm);
  border: 1.5px solid var(--pbd-border);
  background: #ffffff;
  overflow: hidden;
  cursor: pointer;
}

.thumb-btn.active {
  border-color: var(--pbd-brand);
}

.thumb-btn :deep(.safe-image) {
  background: #ffffff;
  border-radius: 0;
}

.info-panel {
  min-width: 0;
  max-width: 100%;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.badge-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.meta-id {
  font-size: 12px;
  color: var(--pbd-text-subtle);
  font-family: var(--pbd-font-mono);
}

.detail-title {
  margin: 0;
  font-size: 24px;
  font-weight: 700;
  line-height: 1.35;
  color: var(--pbd-text);
  word-break: break-word;
}

.price-box {
  background: var(--pbd-brand-soft);
  border: 1px solid var(--pbd-brand-border);
  border-radius: var(--pbd-radius-md);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.price-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.price-label {
  font-size: 12px;
  color: var(--pbd-text-secondary);
}

.stock-meta-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--pbd-text-secondary);
}

.meta-dot {
  color: var(--pbd-text-subtle);
}

.purchase-box {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.qty-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.field-label {
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.qty-hint {
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.action-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}

.primary-action-btn {
  min-width: 180px;
  height: 44px;
  font-weight: 600;
}

.secondary-link-btn {
  height: 44px;
  padding: 0 18px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border-radius: var(--pbd-radius-sm);
  border: 1px solid var(--pbd-brand-border);
  background: var(--pbd-surface);
  color: var(--pbd-brand);
  font-size: 14px;
  font-weight: 500;
  white-space: nowrap;
}

.secondary-link-btn:hover {
  background: var(--pbd-brand-soft);
}

.inline-notice {
  margin: 0;
}

.confirm-note {
  margin: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--pbd-text-muted);
  line-height: 1.5;
}

.service-strip {
  margin-top: 4px;
  padding-top: 14px;
  border-top: 1px solid var(--pbd-border);
  display: flex;
  flex-wrap: wrap;
  gap: 12px 20px;
}

.service-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--pbd-text-secondary);
}

.service-item :deep(.pbd-icon) {
  color: var(--pbd-text-muted);
}

/* 详情与规格卡 */
.content-block {
  min-width: 0;
  max-width: 100%;
}

.block-title {
  margin: 0 0 12px;
  font-size: 16px;
  font-weight: 700;
  color: var(--pbd-text);
}

.desc-text {
  margin: 0;
  font-size: 14px;
  line-height: 1.75;
  color: var(--pbd-text-secondary);
  word-break: break-word;
}

.block-divider {
  height: 1px;
  background: var(--pbd-border);
  margin: 22px 0;
}

/* 规格表独立横向滚动容器，保证页面本身不出现水平滚动 */
.specs-table-scroll {
  width: 100%;
  max-width: 100%;
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-sm);
}

.specs-table {
  width: 100%;
  min-width: 480px;
  border-collapse: collapse;
  font-size: 13px;
  color: var(--pbd-text-secondary);
  background: var(--pbd-surface);
}

.specs-table th,
.specs-table td {
  padding: 10px 12px;
  text-align: left;
  border-bottom: 1px solid var(--pbd-border);
  vertical-align: middle;
  line-height: 1.5;
}

.specs-table tr:last-child td {
  border-bottom: none;
}

.specs-table th {
  background: var(--pbd-surface-subtle);
  color: var(--pbd-text-muted);
  font-weight: 600;
  font-size: 12px;
  white-space: nowrap;
}

.specs-table .col-key {
  width: 22%;
  color: var(--pbd-text);
  font-weight: 500;
  white-space: nowrap;
}

.specs-table .col-val {
  width: 36%;
  word-break: break-word;
}

.specs-table .col-status {
  width: 16%;
  white-space: nowrap;
}

.specs-table .col-src {
  width: 26%;
  color: var(--pbd-text-muted);
  word-break: break-word;
}

.honest-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

.honest-box {
  background: var(--pbd-surface-subtle);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-md);
  padding: 14px 16px;
  min-width: 0;
}

.honest-head {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  font-weight: 600;
  color: var(--pbd-text);
  margin-bottom: 6px;
}

.honest-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--pbd-text-muted);
}

/* 二次确认加购弹窗 */
.pv-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.pv-product {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.pv-thumb {
  width: 68px;
  height: 68px;
  flex-shrink: 0;
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-sm);
  overflow: hidden;
  background: #ffffff;
}

.pv-thumb :deep(.safe-image) {
  background: #ffffff;
  border-radius: 0;
}

.pv-product-info {
  min-width: 0;
  flex: 1;
}

.pv-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--pbd-text);
  line-height: 1.4;
  word-break: break-word;
}

.pv-meta {
  margin-top: 6px;
  display: flex;
  align-items: baseline;
  gap: 8px;
}

.pv-qty {
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.pv-summary {
  background: var(--pbd-surface-subtle);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-md);
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.pv-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.pv-token {
  font-family: var(--pbd-font-mono);
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.pv-alert {
  margin: 0;
}

.pv-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 10px;
}

.pv-goto-cart {
  height: 32px;
  padding: 0 15px;
  border-radius: var(--pbd-radius-sm);
  background: var(--pbd-brand);
  color: #ffffff;
  font-size: 14px;
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.pv-goto-cart:hover {
  background: var(--pbd-brand-hover);
  color: #ffffff;
}

@media (max-width: 900px) {
  .detail-skeleton,
  .detail-card {
    grid-template-columns: minmax(0, 1fr);
    gap: 20px;
  }

  .honest-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 639px) {
  .product-detail {
    gap: 12px;
  }

  .state-card,
  .detail-card,
  .detail-body-card {
    padding: 14px;
    border-radius: var(--pbd-radius-md);
  }

  .breadcrumb-trail {
    display: none;
  }

  .detail-title {
    font-size: 19px;
  }

  .media-stage :deep(.fit-contain) {
    padding: 10px;
  }

  .action-group {
    flex-direction: column;
    align-items: stretch;
  }

  .primary-action-btn,
  .secondary-link-btn {
    width: 100%;
    min-width: 0;
  }

  .pv-row {
    font-size: 12px;
  }
}
</style>