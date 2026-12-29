<template>
  <div class="mall-home">
    <!-- 7:3 主视觉与用户快捷入口 -->
    <section class="hero-grid" aria-label="商城主搜索与快捷入口">
      <div class="hero-card">
        <div class="hero-eyebrow">
          <AppIcon name="check-circle" :size="14" />
          <span>品质严选 · 实时库存 · 价格透明</span>
        </div>
        <h1 class="hero-title">按想法找好物，选品更省心</h1>
        <p class="hero-subtitle">
          支持直接输入预算、品类或排除条件，快速匹配当前可售商品。
        </p>

        <form class="hero-search-form" @submit.prevent="runSearch">
          <div class="search-box">
            <AppIcon name="search" :size="18" class="search-prefix-icon" />
            <input
              v-model="searchKeyword"
              type="search"
              class="search-native-input"
              placeholder="搜商品或条件，如 160元以内的茶"
              aria-label="搜索商品"
              @keyup.enter="runSearch"
            />
            <button
              v-if="searchKeyword"
              type="button"
              class="search-clear-icon"
              aria-label="清空搜索词"
              @click="handleInputClear"
            >
              <AppIcon name="close" :size="15" />
            </button>
          </div>
          <el-button
            type="primary"
            class="search-submit-btn"
            :loading="searching"
            @click="runSearch"
          >
            搜索
          </el-button>
          <el-button
            v-if="isSearchActive"
            class="search-reset-btn"
            @click="clearSearch"
          >
            返回全部
          </el-button>
        </form>

        <div class="example-row" aria-label="快捷搜索示例">
          <span class="example-label">大家都在搜</span>
          <button
            v-for="prompt in examplePrompts"
            :key="prompt"
            type="button"
            class="example-chip"
            @click="applyExamplePrompt(prompt)"
          >
            {{ prompt }}
          </button>
        </div>
      </div>

      <!-- 右侧 30% 用户与实时数据快捷面板 -->
      <aside class="quick-panel" aria-label="账户与快捷入口">
        <template v-if="authStore.isAuthenticated">
          <div class="qp-head">
            <div class="qp-avatar">{{ userInitial }}</div>
            <div class="qp-identity">
              <div class="qp-name">{{ authStore.username }}</div>
              <div class="qp-role">{{ roleLabel }}</div>
            </div>
          </div>

          <div class="qp-stats">
            <div class="qp-stat">
              <span class="qp-stat-val pbd-tabular">{{ categories.length || '—' }}</span>
              <span class="qp-stat-label">商品分类</span>
            </div>
            <div class="qp-stat">
              <span class="qp-stat-val pbd-tabular">{{ totalProductsCount || '—' }}</span>
              <span class="qp-stat-label">在售商品</span>
            </div>
            <div v-if="authStore.isCustomer" class="qp-stat">
              <span class="qp-stat-val pbd-tabular">{{ cartStore.totalQuantity }}</span>
              <span class="qp-stat-label">购物袋</span>
            </div>
          </div>

          <div class="qp-actions">
            <template v-if="authStore.isCustomer">
              <router-link v-if="isLocalDemo" to="/assistant" class="qp-primary-link">
                <AppIcon name="spark" :size="15" />
                <span>AI 智能导购</span>
              </router-link>
              <div class="qp-link-row">
                <router-link to="/cart" class="qp-sub-link">
                  <AppIcon name="bag" :size="14" />
                  <span>购物袋 ({{ cartStore.totalQuantity }})</span>
                </router-link>
                <router-link to="/orders" class="qp-sub-link">
                  <AppIcon name="orders" :size="14" />
                  <span>我的订单</span>
                </router-link>
              </div>
              <p v-if="!isLocalDemo" class="qp-hint">已登录买家账号，可浏览商品、管理购物袋并查看订单。</p>
            </template>

            <template v-else-if="authStore.isAdmin">
              <router-link to="/admin/reconcile" class="qp-primary-link">
                <AppIcon name="shield" :size="15" />
                <span>进入管理员工作台</span>
              </router-link>
              <p class="qp-hint">查看实时库存与交易对账报表。</p>
            </template>

            <template v-else>
              <div class="qp-hint">当前为商家演示身份，商家管理工作台将在后续阶段开放。</div>
            </template>
          </div>
        </template>

        <template v-else-if="authStore.isTemporarilyUnavailable">
          <div class="qp-head">
            <div class="qp-avatar warn">
              <AppIcon name="alert" :size="18" />
            </div>
            <div class="qp-identity">
              <div class="qp-name">暂时无法验证登录</div>
              <div class="qp-role">服务连接异常，请稍后重试</div>
            </div>
          </div>
          <div class="qp-actions">
            <el-button class="qp-block-btn" @click="retryHydrate">
              <AppIcon name="refresh" :size="14" style="margin-right: 4px" />
              重新验证
            </el-button>
          </div>
        </template>

        <template v-else>
          <div class="qp-head">
            <div class="qp-avatar guest">
              <AppIcon name="user" :size="18" />
            </div>
            <div class="qp-identity">
              <div class="qp-name">欢迎来到拼宝东</div>
              <div class="qp-role">登录后可确认加购与查询订单</div>
            </div>
          </div>

          <div class="qp-stats">
            <div class="qp-stat">
              <span class="qp-stat-val pbd-tabular">{{ categories.length || '—' }}</span>
              <span class="qp-stat-label">商品分类</span>
            </div>
            <div class="qp-stat">
              <span class="qp-stat-val pbd-tabular">{{ totalProductsCount || '—' }}</span>
              <span class="qp-stat-label">在售商品</span>
            </div>
          </div>

          <div class="qp-actions">
            <router-link
              :to="{ path: '/login', query: { redirect: route.fullPath } }"
              class="qp-primary-link"
            >
              <span>立即登录</span>
              <AppIcon name="arrow-right" :size="15" />
            </router-link>
            <router-link v-if="isLocalDemo" to="/assistant" class="qp-ghost-link">
              <AppIcon name="spark" :size="14" />
              <span>体验 AI 智能导购</span>
            </router-link>
          </div>
        </template>
      </aside>
    </section>

    <!-- 分类导航与筛选工具栏 -->
    <section id="catalog-anchor" class="catalog-toolbar" aria-label="商品分类与筛选">
      <div v-if="categories.length > 0" class="category-scroll">
        <div class="category-tabs">
          <button
            type="button"
            class="cat-pill"
            :class="{ active: selectedCategoryId === null && (!isSearchActive || searchScope !== 'category') }"
            @click="selectCategory(null)"
          >
            <span>全部商品</span>
            <span class="cat-count pbd-tabular">{{ totalProductsCount }}</span>
          </button>
          <button
            v-for="cat in categories"
            :key="cat.categoryId"
            type="button"
            class="cat-pill"
            :class="{ active: selectedCategoryId === cat.categoryId }"
            @click="selectCategory(cat.categoryId)"
          >
            <span>{{ cat.categoryName }}</span>
            <span class="cat-count pbd-tabular">{{ cat.productCount }}</span>
          </button>
        </div>
      </div>

      <div class="filter-bar">
        <div class="filter-controls">
          <el-checkbox v-model="filterInStockOnly" @change="onSearchOptionsChange">
            仅看有货
          </el-checkbox>
          <el-checkbox v-model="filterExcludeHealth" @change="onSearchOptionsChange">
            排除保健品
          </el-checkbox>
          <el-checkbox
            v-model="searchInCurrentCategory"
            :disabled="selectedCategoryId === null"
            @change="onSearchOptionsChange"
          >
            仅当前分类
          </el-checkbox>

          <div class="budget-inline">
            <span class="filter-label">预算</span>
            <el-input
              v-model="filterMaxPrice"
              placeholder="上限金额"
              size="small"
              clearable
              class="budget-input"
              @keyup.enter="runSearch"
              @clear="onSearchOptionsChange"
            />
            <el-select
              v-model="filterMaxInclusive"
              size="small"
              class="budget-select"
              @change="onSearchOptionsChange"
            >
              <el-option label="以内" :value="true" />
              <el-option label="低于" :value="false" />
            </el-select>
          </div>
        </div>

        <button
          type="button"
          class="advanced-toggle"
          :class="{ open: showAdvanced }"
          :aria-expanded="showAdvanced"
          aria-controls="advanced-search-panel"
          @click="showAdvanced = !showAdvanced"
        >
          <AppIcon name="sliders" :size="14" />
          <span>高级设置</span>
          <AppIcon :name="showAdvanced ? 'chevron-up' : 'chevron-down'" :size="14" />
        </button>
      </div>

      <!-- 默认折叠的高级设置面板：收纳检索模式与对照选项 -->
      <div
        v-if="showAdvanced"
        id="advanced-search-panel"
        class="advanced-panel"
      >
        <div class="adv-row">
          <div class="adv-field">
            <span class="adv-label">检索模式</span>
            <el-select
              v-model="newSearchMode"
              size="small"
              style="width: 190px"
              @change="onSearchOptionsChange"
            >
              <el-option label="自动混合（BM25 + 向量）" value="auto" />
              <el-option label="关键词匹配（BM25）" value="bm25" />
              <el-option label="语义查找（本地向量）" value="vector" />
              <el-option label="基础关键词（M1）" value="keyword" />
            </el-select>
          </div>

          <div class="adv-field">
            <el-switch
              v-model="showCompare"
              size="small"
              active-text="开启同屏对照"
              @change="onCompareToggle"
            />
          </div>

          <div v-if="showCompare" class="adv-field">
            <span class="adv-label">对照方式</span>
            <el-select
              v-model="compareMode"
              size="small"
              style="width: 190px"
              @change="onCompareModeChange"
            >
              <el-option label="本地文本过滤" value="legacy_includes" />
              <el-option label="旧服务端名称匹配" value="legacy_like" />
              <el-option label="基础关键词（无约束）" value="m1_keyword" />
            </el-select>
          </div>
        </div>

        <div v-if="isSearchActive && (actualMode || degradationReason || rrfK || lastTraceId || excludedSummary.length > 0)" class="adv-diag">
          <span class="diag-item">实际引擎：{{ actualMode }}</span>
          <span v-if="rrfK" class="diag-item">RRF k={{ rrfK }}</span>
          <span v-if="degradationReason" class="diag-item warn">降级原因：{{ degradationReason }}</span>
          <span v-if="excludedSummary.length > 0" class="diag-item">过滤明细：{{ excludedSummary.join(' / ') }}</span>
          <span v-if="lastTraceId" class="diag-item mono">trace_id: {{ lastTraceId.slice(0, 12) }}…</span>
        </div>
      </div>
    </section>

    <!-- 全局请求失败提示 -->
    <ErrorBanner
      v-if="errorState"
      class="home-error"
      :title="`加载失败（${errorState.code}）`"
      :message="errorState.message"
      :trace-id="errorState.traceId"
      @retry="retryLastAction"
    />

    <!-- 加载骨架 -->
    <section v-if="loading || searching" class="state-surface">
      <div class="skeleton-grid">
        <div v-for="n in 10" :key="n" class="skeleton-card">
          <el-skeleton animated>
            <template #template>
              <el-skeleton-item variant="image" style="width: 100%; aspect-ratio: 1 / 1" />
              <div style="padding: 12px">
                <el-skeleton-item variant="text" style="width: 45%; margin-bottom: 8px" />
                <el-skeleton-item variant="text" style="width: 90%; margin-bottom: 6px" />
                <el-skeleton-item variant="text" style="width: 65%" />
              </div>
            </template>
          </el-skeleton>
        </div>
      </div>
    </section>

    <!-- 搜索结果视图 -->
    <template v-else-if="isSearchActive">
      <!-- 消费者友好型生效条件提示条 -->
      <div v-if="appliedFilterChips.length > 0 || consumerExcludedSummary.length > 0 || parsedTextQuery" class="chips-bar">
        <span class="chips-title">已按条件筛选</span>
        <span v-if="parsedTextQuery" class="parsed-pill">
          关键词：<strong>{{ parsedTextQuery }}</strong>
        </span>
        <el-tag
          v-for="chip in appliedFilterChips"
          :key="chip.key"
          closable
          size="small"
          type="danger"
          effect="light"
          @close="removeFilterChip(chip.key)"
        >
          {{ chip.label }}
        </el-tag>
        <span v-if="consumerExcludedSummary.length > 0" class="excluded-note">
          （已自动过滤：{{ consumerExcludedSummary.join('、') }}）
        </span>
      </div>

      <el-alert
        v-if="conflictMessage"
        :title="`筛选条件存在冲突：${conflictMessage}`"
        type="warning"
        show-icon
        :closable="false"
        class="conflict-alert"
      />

      <div class="compare-grid" :class="{ single: !showCompare }">
        <section class="result-panel">
          <div class="panel-header">
            <div>
              <h2 class="section-title">
                搜索结果
                <span class="section-count pbd-tabular">（{{ searchResults.length }} 件）</span>
              </h2>
              <p class="section-sub">
                范围：{{ searchScope === 'category' ? `仅当前分类（${activeCategoryNames}）` : '全站商品' }}
                <template v-if="activeKeyword"> · “{{ activeKeyword }}”</template>
                <template v-if="searchResults.length >= SEARCH_LIMIT"> · 当前最多展示前 {{ SEARCH_LIMIT }} 条匹配结果</template>
              </p>
            </div>
            <el-button text @click="clearSearch">返回分类浏览</el-button>
          </div>

          <div
            v-if="searchResults.length > 0"
            class="product-grid"
            :class="{ 'is-compare': showCompare }"
          >
            <ProductCard
              v-for="product in searchResults"
              :key="product.productId"
              :product="product"
              :compact="showCompare"
              :show-evidence="true"
              @select="viewDetail"
            />
          </div>

          <EmptyState
            v-else-if="!errorState"
            icon="search"
            title="未找到符合当前条件的商品"
            description="可以尝试更换关键词，或手动放宽已生效的筛选条件。"
          >
            <template v-if="suggestions.length > 0">
              <el-button
                v-for="s in suggestions"
                :key="s.action"
                size="small"
                type="primary"
                plain
                @click="applySuggestion(s.action)"
              >
                {{ s.label }}
              </el-button>
            </template>
            <el-button size="small" @click="clearSearch">查看全部商品</el-button>
          </EmptyState>
        </section>

        <!-- 高级设置开启时才渲染对照面板 -->
        <section v-if="showCompare" class="result-panel compare-panel">
          <div class="panel-header">
            <div>
              <h2 class="section-title">
                对照结果
                <span class="section-count pbd-tabular">（{{ compareResults.length }} 件）</span>
              </h2>
              <p class="section-sub">模式：{{ compareModeLabel }}</p>
            </div>
          </div>

          <div v-if="compareResults.length > 0" class="compare-list">
            <div
              v-for="item in compareResults"
              :key="`cmp-${item.productId}`"
              class="compare-item"
              role="button"
              tabindex="0"
              @click="viewDetail(item.productId)"
              @keydown.enter.prevent="viewDetail(item.productId)"
            >
              <div class="compare-item-top">
                <span class="compare-name">{{ item.productName }}</span>
                <MoneyText :amount="item.price" size="sm" />
              </div>
              <div class="compare-item-meta">
                <span class="compare-cat">{{ item.categoryName || '未分类' }}</span>
                <span class="compare-stock" :class="item.inStock ? 'in' : 'out'">
                  {{ item.inStock ? '有货' : '缺货' }}
                </span>
              </div>
              <p class="compare-desc">{{ item.description }}</p>
            </div>
          </div>
          <EmptyState
            v-else
            icon="compare"
            :title="`对照模式未匹配到商品`"
            :description="compareModeLabel"
          />
        </section>
      </div>
    </template>

    <!-- 分类浏览视图（客户端分页，避免一次性渲染过多商品） -->
    <template v-else>
      <section class="result-panel">
        <div class="panel-header">
          <div>
            <h2 class="section-title">
              {{ browseHeading }}
              <span class="section-count pbd-tabular">（{{ browseProducts.length }} 件）</span>
            </h2>
            <p class="section-sub">
              {{ browseSubtitle }}
            </p>
          </div>
          <span v-if="totalBrowsePages > 1" class="page-indicator pbd-tabular">
            第 {{ currentPage }} / {{ totalBrowsePages }} 页
          </span>
        </div>

        <div v-if="paginatedBrowseProducts.length > 0" class="product-grid">
          <ProductCard
            v-for="product in paginatedBrowseProducts"
            :key="product.productId"
            :product="product"
            @select="viewDetail"
          />
        </div>

        <EmptyState
          v-else-if="!errorState"
          icon="package"
          title="暂无可展示的商品"
          description="请稍后刷新重试，或切换其他分类浏览。"
        />

        <div v-if="totalBrowsePages > 1" class="pagination-wrap">
          <el-pagination
            v-model:current-page="currentPage"
            background
            :page-size="PAGE_SIZE"
            :total="browseProducts.length"
            :pager-count="5"
            layout="prev, pager, next"
            @current-change="onPageChange"
          />
        </div>
      </section>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useCartStore } from '@/stores/cart'
import { IS_LOCAL_DEMO_MODE, ROLE_META } from '@/utils/constants'
import { navigateWithChunkGuard } from '@/utils/chunkError'
import { extractApiError } from '@/api/client'
import { fetchCategoriesV1, fetchCategoryProductsV1 } from '@/api/catalog'
import { searchProductsLegacyServer, searchProductsV1 } from '@/api/search'
import AppIcon from '@/components/common/AppIcon.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import MoneyText from '@/components/common/MoneyText.vue'
import ProductCard from '@/components/buyer/ProductCard.vue'

const SEARCH_LIMIT = 50
const PAGE_SIZE = 20

const examplePrompts = [
  '160元以内有货的茶',
  '控油洗发水',
  '不要保健品',
  '100元以内现货'
]

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const cartStore = useCartStore()
const isLocalDemo = IS_LOCAL_DEMO_MODE

const categories = ref([])
const selectedCategoryId = ref(null)
const currentPage = ref(1)

const searchKeyword = ref('')
const activeKeyword = ref('')
const newSearchMode = ref('auto')
const compareMode = ref('legacy_includes')
const showCompare = ref(false)
const showAdvanced = ref(false)
const searchInCurrentCategory = ref(false)
const filterInStockOnly = ref(false)
const filterExcludeHealth = ref(false)
const filterMaxPrice = ref('')
const filterMaxInclusive = ref(true)

const searchResults = ref([])
const compareResults = ref([])
const appliedFilters = ref({})
const excludedSummary = ref([])
const conflictMessage = ref('')
const suggestions = ref([])
const actualMode = ref('')
const degradationReason = ref('')
const parsedTextQuery = ref('')
const searchScope = ref('global')
const rrfK = ref(null)
const lastTraceId = ref('')

const isSearchActive = ref(false)
const loading = ref(true)
const searching = ref(false)
const errorState = ref(null)
const suppressedActions = ref(new Set())

const userInitial = computed(() => {
  const name = authStore.username || ''
  return name ? name.slice(0, 1).toUpperCase() : 'U'
})

const roleLabel = computed(() => ROLE_META[authStore.role]?.label || '会员')

const totalProductsCount = computed(() =>
  categories.value.reduce((sum, cat) => sum + (cat.productCount || cat.products.length || 0), 0)
)

const activeCategoryObj = computed(() =>
  categories.value.find(c => c.categoryId === selectedCategoryId.value) || null
)

const browseProducts = computed(() => {
  if (selectedCategoryId.value === null) {
    return categories.value.flatMap(cat => cat.products)
  }
  return activeCategoryObj.value ? activeCategoryObj.value.products : []
})

const totalBrowsePages = computed(() =>
  Math.max(1, Math.ceil(browseProducts.value.length / PAGE_SIZE))
)

const paginatedBrowseProducts = computed(() => {
  const safePage = Math.min(Math.max(1, currentPage.value), totalBrowsePages.value)
  const start = (safePage - 1) * PAGE_SIZE
  return browseProducts.value.slice(start, start + PAGE_SIZE)
})

const browseHeading = computed(() =>
  activeCategoryObj.value ? activeCategoryObj.value.categoryName : '精选好物'
)

const browseSubtitle = computed(() => {
  if (activeCategoryObj.value) {
    return activeCategoryObj.value.description || '按当前分类实时展示在售与缺货状态'
  }
  return `涵盖 ${categories.value.length} 个精选分类，实时同步库存状态`
})

const activeCategoryNames = computed(() => {
  if (appliedFilters.value.category_names?.length) {
    return appliedFilters.value.category_names.join(' / ')
  }
  return activeCategoryObj.value ? activeCategoryObj.value.categoryName : ''
})

const compareModeLabel = computed(() => {
  if (compareMode.value === 'legacy_includes') return '本地文本过滤'
  if (compareMode.value === 'legacy_like') return '旧服务端名称匹配'
  return '基础关键词（无约束）'
})

const appliedFilterChips = computed(() => {
  const chips = []
  const af = appliedFilters.value || {}
  if (af.max_price !== undefined) {
    const op = af.max_price_inclusive === false ? '低于' : '不超过'
    chips.push({ key: 'max_price', label: `预算${op} ¥${af.max_price}` })
  }
  if (af.min_price !== undefined) {
    const op = af.min_price_inclusive === false ? '高于' : '不少于'
    chips.push({ key: 'min_price', label: `预算${op} ¥${af.min_price}` })
  }
  if (af.in_stock_only) {
    chips.push({ key: 'in_stock_only', label: '仅看有货' })
  }
  if (af.exclude_categories?.length) {
    chips.push({ key: 'exclude_categories', label: `排除：${af.exclude_categories.join(' / ')}` })
  }
  if (af.category_ids?.length) {
    const names = af.category_names?.join(' / ') || af.category_ids.join(', ')
    chips.push({ key: 'category_ids', label: `仅分类：${names}` })
  }
  return chips
})

const consumerExcludedSummary = computed(() => {
  const labelMap = {
    over_budget: '超出预算',
    under_budget: '低于价格下限',
    out_of_stock: '暂时缺货',
    inactive: '已下架',
    excluded_category: '排除品类',
    category_mismatch: '非当前分类'
  }
  const out = []
  for (const raw of excludedSummary.value || []) {
    const s = String(raw || '').trim()
    if (!s) continue
    const m = s.match(/^([a-z_]+)\s*:\s*(\d+)$/i)
    if (m) {
      const code = m[1].toLowerCase()
      if (code === 'vector_hash_collision') continue
      const label = labelMap[code]
      if (label) {
        out.push(`${label} ${m[2]} 件`)
      }
      continue
    }
    if (!/vector|hash|bm25|rrf|trace/i.test(s)) {
      out.push(s)
    }
  }
  return out
})

function normalizeV1Product(p, fallbackCategoryName = '') {
  return {
    productId: p.product_id,
    categoryId: p.category_id,
    categoryName: p.category_name || fallbackCategoryName,
    productName: p.product_name || p.name,
    description: p.description || '',
    price: p.price,
    available: p.available ?? 0,
    inStock: Boolean(p.in_stock),
    isActive: p.is_active !== false,
    images: Array.isArray(p.images) ? p.images : [],
    evidence: Array.isArray(p.evidence) ? p.evidence : [],
    channels: p.channels || null
  }
}

function normalizeLegacyProduct(p) {
  return {
    productId: p.productId,
    categoryId: p.categoryId,
    categoryName: p.categoryName || '',
    productName: p.productName,
    description: p.description || '',
    price: p.price,
    available: 0,
    inStock: true,
    isActive: true,
    images: Array.isArray(p.images) ? p.images : [],
    evidence: []
  }
}

function buildExplicitFilters() {
  const filters = {}
  if (
    searchInCurrentCategory.value &&
    selectedCategoryId.value !== null &&
    !suppressedActions.value.has('category_ids')
  ) {
    filters.category_ids = [selectedCategoryId.value]
  }
  if (filterInStockOnly.value) {
    filters.in_stock_only = true
  }
  if (filterExcludeHealth.value) {
    filters.exclude_categories = ['保健品']
  }
  const priceStr = String(filterMaxPrice.value || '').trim()
  if (priceStr) {
    filters.max_price = priceStr
    filters.max_price_inclusive = Boolean(filterMaxInclusive.value)
  }
  return Object.keys(filters).length > 0 ? filters : null
}

function syncQueryToUrl() {
  const q = {}
  // 保留无关查询参数（如外部链接或测试传入的 category）
  if (route.query?.category) q.category = String(route.query.category)
  if (isSearchActive.value && activeKeyword.value) q.q = activeKeyword.value
  if (selectedCategoryId.value !== null) q.cat = String(selectedCategoryId.value)
  if (newSearchMode.value !== 'auto') q.mode = newSearchMode.value
  if (compareMode.value !== 'legacy_includes') q.cmp = compareMode.value
  if (searchInCurrentCategory.value) q.scope = 'category'
  if (filterInStockOnly.value) q.stock = '1'
  if (filterExcludeHealth.value) q.excl = '保健品'
  if (String(filterMaxPrice.value || '').trim()) {
    q.max = String(filterMaxPrice.value).trim()
    q.incl = filterMaxInclusive.value ? '1' : '0'
  }
  if (!isSearchActive.value && currentPage.value > 1) {
    q.page = String(currentPage.value)
  }
  router.replace({ path: route.path, query: q }).catch(() => {})
}

function restoreStateFromUrl() {
  const q = route.query || {}
  if (q.cat) {
    const parsedCat = Number(q.cat)
    if (Number.isFinite(parsedCat) && parsedCat > 0) selectedCategoryId.value = parsedCat
  }
  if (q.mode) newSearchMode.value = String(q.mode)
  if (q.cmp) compareMode.value = String(q.cmp)
  if (q.scope === 'category') searchInCurrentCategory.value = true
  if (q.stock === '1') filterInStockOnly.value = true
  if (q.excl) filterExcludeHealth.value = true
  if (q.max) {
    filterMaxPrice.value = String(q.max)
    filterMaxInclusive.value = q.incl !== '0'
  }
  if (q.page) {
    const parsedPage = Number(q.page)
    if (Number.isFinite(parsedPage) && parsedPage >= 1) currentPage.value = Math.floor(parsedPage)
  }
  if (q.q) {
    searchKeyword.value = String(q.q)
    return true
  }
  return false
}

async function initData() {
  loading.value = true
  errorState.value = null
  try {
    const catList = await fetchCategoriesV1()
    const productResponses = await Promise.all(
      catList.map(cat => fetchCategoryProductsV1(cat.category_id))
    )
    categories.value = catList.map((cat, idx) => ({
      categoryId: cat.category_id,
      categoryName: cat.category_name,
      description: cat.description,
      productCount: cat.product_count,
      products: (productResponses[idx] || []).map(p => normalizeV1Product(p, cat.category_name))
    }))
    if (currentPage.value > totalBrowsePages.value) {
      currentPage.value = 1
    }
  } catch (err) {
    errorState.value = extractApiError(err, '加载商品分类与列表失败')
    categories.value = []
  } finally {
    loading.value = false
  }
}

async function runCompareSearch(kw) {
  if (!showCompare.value || !kw) {
    compareResults.value = []
    return
  }
  if (compareMode.value === 'legacy_includes') {
    const kwLower = kw.toLowerCase()
    const matched = []
    for (const cat of categories.value) {
      for (const p of cat.products) {
        if (
          (p.productName || '').toLowerCase().includes(kwLower) ||
          (p.description || '').toLowerCase().includes(kwLower)
        ) {
          matched.push(p)
        }
      }
    }
    compareResults.value = matched
  } else if (compareMode.value === 'legacy_like') {
    const legacyItems = await searchProductsLegacyServer(kw)
    compareResults.value = (legacyItems || []).map(normalizeLegacyProduct)
  } else {
    const m1 = await searchProductsV1(kw, { limit: SEARCH_LIMIT, mode: 'keyword', filters: null })
    compareResults.value = (m1.items || []).map(p => normalizeV1Product(p))
  }
}

async function runSearch({ preserveSuppressed = false } = {}) {
  const kw = searchKeyword.value.trim()
  const explicitFilters = buildExplicitFilters()
  if (!kw && !explicitFilters) {
    clearSearch()
    return
  }

  if (!preserveSuppressed) {
    suppressedActions.value = new Set()
  }

  activeKeyword.value = kw
  isSearchActive.value = true
  errorState.value = null
  searching.value = true
  conflictMessage.value = ''
  suggestions.value = []
  degradationReason.value = ''
  lastTraceId.value = ''
  rrfK.value = null
  syncQueryToUrl()

  try {
    const [newData] = await Promise.all([
      searchProductsV1(kw, {
        limit: SEARCH_LIMIT,
        mode: newSearchMode.value,
        filters: explicitFilters
      }),
      runCompareSearch(kw)
    ])
    lastTraceId.value = newData.trace_id || ''
    actualMode.value = newData.mode || newSearchMode.value
    appliedFilters.value = newData.applied_filters || {}
    excludedSummary.value = newData.excluded_summary || []
    conflictMessage.value = newData.conflict || ''
    suggestions.value = newData.suggestions || []
    degradationReason.value = newData.degradation_reason || ''
    parsedTextQuery.value = newData.parsed_text_query || ''
    searchScope.value = newData.search_scope || 'global'
    rrfK.value = newData.rrf_k || null
    searchResults.value = (newData.items || []).map(p => normalizeV1Product(p))
  } catch (err) {
    errorState.value = extractApiError(err, '搜索请求失败')
    searchResults.value = []
  } finally {
    searching.value = false
  }
}

function handleInputClear() {
  searchKeyword.value = ''
  if (isSearchActive.value && !buildExplicitFilters()) {
    clearSearch()
  }
}

function applyExamplePrompt(prompt) {
  searchKeyword.value = prompt
  runSearch()
}

function selectCategory(categoryId) {
  selectedCategoryId.value = categoryId
  currentPage.value = 1
  if (categoryId === null) {
    searchInCurrentCategory.value = false
  }
  if (isSearchActive.value) {
    clearSearch()
  } else {
    syncQueryToUrl()
  }
}

function onSearchOptionsChange() {
  if (isSearchActive.value || buildExplicitFilters()) {
    runSearch()
  }
}

async function onCompareToggle() {
  if (showCompare.value && isSearchActive.value && activeKeyword.value) {
    await runCompareSearch(activeKeyword.value)
  } else if (!showCompare.value) {
    compareResults.value = []
  }
}

async function onCompareModeChange() {
  syncQueryToUrl()
  if (showCompare.value && isSearchActive.value && activeKeyword.value) {
    await runCompareSearch(activeKeyword.value)
  }
}

function removeFilterChip(key) {
  if (key === 'max_price' || key === 'min_price') {
    filterMaxPrice.value = ''
    searchKeyword.value = searchKeyword.value
      .replace(/(?:低于|少于|小于|不到|不超过|最多|至多|高于|大于|超过|不少于|至少)\s*\d+(?:\.\d{1,2})?\s*(?:元|块|rmb)?/gi, '')
      .replace(/\d+(?:\.\d{1,2})?\s*(?:元|块|rmb)\s*(?:以内|及以下|以下|内|以上|及以上|起)/gi, '')
      .trim()
  } else if (key === 'in_stock_only') {
    filterInStockOnly.value = false
    searchKeyword.value = searchKeyword.value.replace(/(?:仅看有货|只要有货|有现货|现货|有货的|有货)/g, '').trim()
  } else if (key === 'exclude_categories') {
    filterExcludeHealth.value = false
    searchKeyword.value = searchKeyword.value.replace(/(?:不要|别推荐|别要|别买|排除|不含|剔除|去掉|不要推荐|不看)\s*[\u4e00-\u9fff]+/g, '').trim()
  } else if (key === 'category_ids') {
    searchInCurrentCategory.value = false
    selectedCategoryId.value = null
  }
  runSearch({ preserveSuppressed: true })
}

function applySuggestion(action) {
  if (action === 'relax_price') removeFilterChip('max_price')
  else if (action === 'allow_out_of_stock') removeFilterChip('in_stock_only')
  else if (action === 'remove_excluded_categories') removeFilterChip('exclude_categories')
  else if (action === 'clear_category_scope') removeFilterChip('category_ids')
}

function clearSearch() {
  searchKeyword.value = ''
  activeKeyword.value = ''
  isSearchActive.value = false
  searchResults.value = []
  compareResults.value = []
  appliedFilters.value = {}
  excludedSummary.value = []
  conflictMessage.value = ''
  suggestions.value = []
  actualMode.value = ''
  degradationReason.value = ''
  parsedTextQuery.value = ''
  filterInStockOnly.value = false
  filterExcludeHealth.value = false
  filterMaxPrice.value = ''
  rrfK.value = null
  lastTraceId.value = ''
  errorState.value = null
  currentPage.value = 1
  syncQueryToUrl()
}

function onPageChange(page) {
  currentPage.value = page
  syncQueryToUrl()
  const anchor = document.getElementById('catalog-anchor')
  if (anchor && typeof anchor.scrollIntoView === 'function') {
    anchor.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
}

function retryLastAction() {
  if (isSearchActive.value && (activeKeyword.value || buildExplicitFilters())) {
    runSearch()
  } else {
    initData()
  }
}

async function retryHydrate() {
  await authStore.hydrate({ force: true })
}

function viewDetail(productId) {
  navigateWithChunkGuard(router.push({ path: `/product/${productId}`, query: route.query }))
}

onMounted(async () => {
  const shouldSearch = restoreStateFromUrl()
  await initData()
  if (shouldSearch || buildExplicitFilters()) {
    await runSearch()
  }
})
</script>

<style scoped>
.mall-home {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

/* ===== 7:3 主视觉与快捷入口 ===== */
.hero-grid {
  display: grid;
  grid-template-columns: minmax(0, 7fr) minmax(0, 3fr);
  gap: 14px;
  align-items: stretch;
}

.hero-card,
.quick-panel {
  min-width: 0;
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-lg);
  box-shadow: var(--pbd-shadow-xs);
}

.hero-card {
  position: relative;
  overflow: hidden;
  padding: 20px 26px 18px;
  display: flex;
  flex-direction: column;
  justify-content: center;
}

.hero-card::before {
  content: '';
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  height: 3px;
  background: var(--pbd-brand);
}

.hero-eyebrow {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  align-self: flex-start;
  font-size: 12px;
  font-weight: 500;
  color: var(--pbd-brand);
  background: var(--pbd-brand-soft);
  border: 1px solid var(--pbd-brand-border);
  padding: 3px 10px;
  border-radius: var(--pbd-radius-pill);
  margin-bottom: 12px;
}

.hero-title {
  margin: 0;
  font-size: 26px;
  font-weight: 700;
  line-height: 1.25;
  letter-spacing: -0.02em;
  color: var(--pbd-text);
}

.hero-subtitle {
  margin: 8px 0 18px;
  font-size: 14px;
  line-height: 1.55;
  color: var(--pbd-text-secondary);
}

.hero-search-form {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
}

.search-box {
  flex: 1;
  min-width: 0;
  height: 44px;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 12px;
  background: var(--pbd-surface);
  border: 1.5px solid var(--pbd-brand);
  border-radius: var(--pbd-radius-md);
  transition: box-shadow 0.15s ease;
}

.search-box:focus-within {
  box-shadow: 0 0 0 3px var(--pbd-brand-soft);
}

.search-prefix-icon {
  color: var(--pbd-brand);
}

.search-native-input {
  flex: 1;
  min-width: 0;
  border: none;
  outline: none;
  background: transparent;
  font-size: 14px;
  color: var(--pbd-text);
  font-family: inherit;
}

.search-native-input::placeholder {
  color: var(--pbd-text-subtle);
}

.search-clear-icon {
  border: none;
  background: var(--pbd-surface-muted);
  color: var(--pbd-text-muted);
  width: 22px;
  height: 22px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
}

.search-clear-icon:hover {
  color: var(--pbd-text);
}

.search-submit-btn {
  height: 44px;
  padding: 0 22px;
  font-size: 14px;
  font-weight: 600;
  border-radius: var(--pbd-radius-md);
  flex-shrink: 0;
}

.search-reset-btn {
  height: 44px;
  border-radius: var(--pbd-radius-md);
  flex-shrink: 0;
}

.example-row {
  margin-top: 14px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.example-label {
  font-size: 12px;
  color: var(--pbd-text-subtle);
  flex-shrink: 0;
}

.example-chip {
  border: 1px solid var(--pbd-border);
  background: var(--pbd-surface-subtle);
  color: var(--pbd-text-secondary);
  font-size: 12px;
  line-height: 1.4;
  padding: 4px 10px;
  border-radius: var(--pbd-radius-pill);
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease, background-color 0.15s ease;
}

.example-chip:hover {
  border-color: var(--pbd-brand-border);
  background: var(--pbd-brand-soft);
  color: var(--pbd-brand);
}

/* 右侧 30% 面板 */
.quick-panel {
  padding: 20px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 14px;
}

.qp-head {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.qp-avatar {
  width: 42px;
  height: 42px;
  border-radius: 50%;
  background: var(--pbd-brand-soft);
  border: 1px solid var(--pbd-brand-border);
  color: var(--pbd-brand);
  font-size: 16px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.qp-avatar.guest {
  background: var(--pbd-surface-muted);
  border-color: var(--pbd-border);
  color: var(--pbd-text-secondary);
}

.qp-avatar.warn {
  background: var(--pbd-warning-soft);
  border-color: var(--pbd-warning-border);
  color: var(--pbd-warning);
}

.qp-identity {
  min-width: 0;
}

.qp-name {
  font-size: 15px;
  font-weight: 600;
  color: var(--pbd-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.qp-role {
  margin-top: 2px;
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.qp-stats {
  display: flex;
  align-items: stretch;
  gap: 8px;
  padding: 10px 0;
  border-top: 1px solid var(--pbd-border);
  border-bottom: 1px solid var(--pbd-border);
}

.qp-stat {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
}

.qp-stat-val {
  font-size: 17px;
  font-weight: 700;
  color: var(--pbd-text);
  line-height: 1.2;
}

.qp-stat-label {
  font-size: 11px;
  color: var(--pbd-text-muted);
}

.qp-actions {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.qp-primary-link {
  height: 38px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border-radius: var(--pbd-radius-md);
  background: var(--pbd-brand);
  color: #ffffff;
  font-size: 13px;
  font-weight: 600;
  transition: background-color 0.15s ease;
}

.qp-primary-link:hover {
  background: var(--pbd-brand-hover);
  color: #ffffff;
}

.qp-ghost-link {
  height: 36px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border-radius: var(--pbd-radius-md);
  border: 1px solid var(--pbd-brand-border);
  background: var(--pbd-brand-soft);
  color: var(--pbd-brand);
  font-size: 13px;
  font-weight: 500;
}

.qp-link-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.qp-sub-link {
  height: 34px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  border-radius: var(--pbd-radius-sm);
  border: 1px solid var(--pbd-border);
  background: var(--pbd-surface-subtle);
  color: var(--pbd-text-secondary);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
}

.qp-sub-link:hover {
  border-color: var(--pbd-brand-border);
  color: var(--pbd-brand);
}

.qp-hint {
  margin: 0;
  font-size: 12px;
  color: var(--pbd-text-muted);
  line-height: 1.5;
  text-align: center;
}

.qp-block-btn {
  width: 100%;
}

/* ===== 分类与筛选工具栏 ===== */
.catalog-toolbar {
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-lg);
  padding: 14px 18px;
  min-width: 0;
  box-shadow: var(--pbd-shadow-xs);
}

.category-scroll {
  width: 100%;
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--pbd-border);
}

.category-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.cat-pill {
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
  transition: all 0.15s ease;
}

.cat-pill:hover {
  border-color: var(--pbd-brand-border);
  color: var(--pbd-brand);
}

.cat-pill.active {
  background: var(--pbd-brand);
  border-color: var(--pbd-brand);
  color: #ffffff;
}

.cat-count {
  font-size: 11px;
  color: var(--pbd-text-muted);
  background: var(--pbd-surface-muted);
  padding: 1px 6px;
  border-radius: var(--pbd-radius-pill);
}

.cat-pill.active .cat-count {
  background: rgba(255, 255, 255, 0.22);
  color: #ffffff;
}

.filter-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding-top: 12px;
}

.filter-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 14px;
  min-width: 0;
}

.filter-controls :deep(.el-checkbox) {
  margin-right: 0;
}

.budget-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.filter-label {
  font-size: 13px;
  color: var(--pbd-text-secondary);
  white-space: nowrap;
}

.budget-input {
  width: 96px;
}

.budget-select {
  width: 78px;
}

.advanced-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 11px;
  border-radius: var(--pbd-radius-sm);
  border: 1px solid var(--pbd-border);
  background: var(--pbd-surface-subtle);
  color: var(--pbd-text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
}

.advanced-toggle:hover,
.advanced-toggle.open {
  border-color: var(--pbd-brand-border);
  background: var(--pbd-brand-soft);
  color: var(--pbd-brand);
}

.advanced-panel {
  margin-top: 12px;
  padding: 12px 14px;
  border-radius: var(--pbd-radius-md);
  background: var(--pbd-surface-subtle);
  border: 1px solid var(--pbd-border);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.adv-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 16px;
}

.adv-field {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.adv-label {
  font-size: 12px;
  color: var(--pbd-text-muted);
  white-space: nowrap;
}

.adv-diag {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  padding-top: 8px;
  border-top: 1px dashed var(--pbd-border-strong);
  font-size: 12px;
  color: var(--pbd-text-muted);
}

.diag-item.warn {
  color: var(--pbd-warning);
}

.diag-item.mono {
  font-family: var(--pbd-font-mono);
}

/* ===== 搜索条件条与提示 ===== */
.chips-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  background: var(--pbd-brand-soft);
  border: 1px solid var(--pbd-brand-border);
  border-radius: var(--pbd-radius-md);
}

.chips-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--pbd-brand);
}

.parsed-pill {
  font-size: 12px;
  color: var(--pbd-text-secondary);
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  padding: 2px 8px;
  border-radius: var(--pbd-radius-sm);
}

.excluded-note {
  font-size: 12px;
  color: var(--pbd-text-secondary);
}

.home-error,
.conflict-alert {
  margin: 0;
}

/* ===== 结果与商品网格 ===== */
.state-surface,
.result-panel {
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-lg);
  padding: 18px;
  min-width: 0;
  box-shadow: var(--pbd-shadow-xs);
}

.compare-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.65fr) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.compare-grid.single {
  grid-template-columns: minmax(0, 1fr);
}

.compare-panel {
  background: var(--pbd-surface-subtle);
}

.panel-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}

.section-title {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
  color: var(--pbd-text);
  line-height: 1.3;
}

.section-count {
  font-size: 14px;
  font-weight: 500;
  color: var(--pbd-text-muted);
}

.section-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--pbd-text-muted);
  line-height: 1.5;
}

.page-indicator {
  font-size: 12px;
  color: var(--pbd-text-muted);
  white-space: nowrap;
  flex-shrink: 0;
  padding-top: 4px;
}

/* 桌面 5 列 / 紧凑 4 列 / 平板 3 列 / 手机 2 列 */
.product-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 14px;
}

.product-grid.is-compare {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.skeleton-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 14px;
}

.skeleton-card {
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-md);
  overflow: hidden;
}

.pagination-wrap {
  margin-top: 22px;
  display: flex;
  justify-content: center;
}

/* 对照列表 */
.compare-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 760px;
  overflow-y: auto;
}

.compare-item {
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: var(--pbd-radius-md);
  padding: 10px 12px;
  cursor: pointer;
}

.compare-item:hover {
  border-color: var(--pbd-brand-border);
}

.compare-item-top {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 4px;
}

.compare-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--pbd-text);
  min-width: 0;
}

.compare-item-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}

.compare-cat {
  font-size: 11px;
  color: var(--pbd-text-muted);
  background: var(--pbd-surface-muted);
  padding: 1px 6px;
  border-radius: 4px;
}

.compare-stock {
  font-size: 11px;
  font-weight: 500;
}

.compare-stock.in {
  color: var(--pbd-success);
}

.compare-stock.out {
  color: var(--pbd-danger);
}

.compare-desc {
  margin: 0;
  font-size: 12px;
  color: var(--pbd-text-muted);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* ===== 响应式断点 ===== */
@media (max-width: 1199px) {
  .product-grid,
  .skeleton-grid {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
}

@media (max-width: 960px) {
  .hero-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .compare-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 899px) {
  .product-grid,
  .product-grid.is-compare,
  .skeleton-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 12px;
  }
}

@media (max-width: 639px) {
  .mall-home {
    gap: 12px;
  }

  .hero-card {
    padding: 18px 14px 16px;
  }

  .hero-title {
    font-size: 20px;
  }

  .hero-subtitle {
    font-size: 13px;
    margin: 6px 0 14px;
  }

  .hero-search-form {
    flex-wrap: wrap;
  }

  .search-box {
    width: 100%;
    flex: 1 1 100%;
    height: 42px;
  }

  .search-submit-btn,
  .search-reset-btn {
    height: 38px;
    flex: 1;
    padding: 0 14px;
  }

  .quick-panel {
    padding: 14px;
    gap: 12px;
  }

  .catalog-toolbar {
    padding: 12px;
  }

  .category-tabs {
    flex-wrap: nowrap;
    width: max-content;
  }

  .filter-controls {
    gap: 10px 12px;
    width: 100%;
  }

  .budget-inline {
    width: 100%;
  }

  .budget-input {
    flex: 1;
    width: auto;
    min-width: 0;
  }

  .result-panel,
  .state-surface {
    padding: 12px;
  }

  .product-grid,
  .product-grid.is-compare,
  .skeleton-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }

  .section-title {
    font-size: 16px;
  }
}
</style>