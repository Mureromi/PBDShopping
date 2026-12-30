<template>
  <div class="m3-workspace">
    <!-- Account / Auth Bar -->
    <section class="auth-bar card">
      <div v-if="currentUser" class="auth-bar-row">
        <div class="user-summary">
          <el-tag :type="roleTagType(currentUser.role)" effect="dark">{{ roleLabel(currentUser.role) }}</el-tag>
          <span class="user-name">{{ currentUser.username }}</span>
          <span v-if="currentUser.balance !== null" class="user-balance">演示余额：¥{{ currentUser.balance }}</span>
          <span class="runtime-pill">运行方式：local_rule_grounded · 模拟支付 mock_pay</span>
        </div>
        <div class="auth-actions">
          <el-button size="small" @click="startNewSession">新建导购会话</el-button>
          <el-button size="small" type="danger" plain @click="handleLogout">退出登录</el-button>
        </div>
      </div>

      <div v-else-if="authStore.isTemporarilyUnavailable" class="login-box">
        <div class="login-title">暂时无法验证当前登录身份</div>
        <div class="login-hint">
          网络或后端服务暂时不可用，已隐藏受保护内容并暂停写操作；未确认订单提交记录已按账号安全保留，恢复后请重试校验身份。
        </div>
        <el-alert
          v-if="authStore.authError"
          :title="authStore.authError"
          type="warning"
          show-icon
          :closable="false"
          style="margin: 10px 0"
        />
        <div class="auth-actions">
          <el-button type="primary" size="small" :loading="authStore.hydrating" @click="handleRetryAuth">
            重试校验身份
          </el-button>
          <el-button size="small" plain @click="handleLogout">退出本地登录态</el-button>
        </div>
      </div>

      <div v-else class="login-box">
        <div class="login-title">登录本地演示账号以使用智能导购、隔离购物车与订单结算</div>
        <div class="login-hint">
          演示账号与密码获取方法见项目根目录 <code>README.md</code>（密码采用 Argon2id 哈希校验，仅限本地沙盒演示）。
        </div>
        <div class="login-form">
          <el-select v-model="loginForm.username" filterable allow-create placeholder="选择或输入用户名" class="login-input">
            <el-option
              v-for="acc in demoAccounts"
              :key="acc.username"
              :label="acc.label"
              :value="acc.username"
            />
          </el-select>
          <el-input
            v-model="loginForm.password"
            type="password"
            show-password
            placeholder="请输入密码"
            class="login-input"
            @keyup.enter="handleLogin"
          />
          <el-button type="primary" :loading="loginLoading" @click="handleLogin">登录</el-button>
        </div>
        <el-alert v-if="authError" :title="authError" type="error" show-icon :closable="true" style="margin-top: 10px" @close="authError = ''" />
      </div>
    </section>

    <!-- Main Two-Column M4 Workspace -->
    <div v-if="currentUser" class="workspace-grid">
      <!-- Left: Streaming Grounded AI Assistant -->
      <section class="chat-panel card">
        <div class="panel-header">
          <div>
            <h3>智能导购助手（SSE 流式 · 只读查单）</h3>
            <div class="panel-sub">
              会话 ID：<code>{{ sessionId || '新会话（发送首条消息后生成）' }}</code>
              <span v-if="lastSearchMode" class="mode-badge">检索模式：{{ lastSearchMode }}</span>
            </div>
          </div>
          <div class="mode-controls">
            <el-select v-model="searchMode" size="small" style="width: 145px">
              <el-option label="自动混合（auto）" value="auto" />
              <el-option label="混合 RRF（hybrid）" value="hybrid" />
              <el-option label="仅 BM25" value="bm25" />
              <el-option label="仅本地向量" value="vector" />
            </el-select>
          </div>
        </div>

        <div class="prompt-chips">
          <span class="chips-label">快捷测试：</span>
          <el-button v-for="q in quickPrompts" :key="q" size="small" plain round @click="sendPrompt(q)">{{ q }}</el-button>
        </div>

        <div ref="chatScrollRef" class="chat-messages">
          <div v-if="messages.length === 0" class="empty-chat">
            请描述选购需求（如“找 160 元以内、有货的茶，不要保健品”），
            或询问对比、参数、售后演示政策、查询本人订单（“查一下我的订单”）。加购需点击预览确认，下单/支付/取消均在右侧面板手动操作。
          </div>

          <div
            v-for="(msg, idx) in messages"
            :key="idx"
            :class="['msg-row', msg.role === 'user' ? 'msg-user' : 'msg-assistant']"
          >
            <div class="msg-bubble">
              <div class="msg-meta">
                <span>{{ msg.role === 'user' ? currentUser.username : '拼宝东 AI 导购' }}</span>
                <span v-if="msg.runtimeMode" class="meta-tag">{{ msg.runtimeMode }}</span>
                <span v-if="msg.searchMode && msg.role === 'assistant'" class="meta-tag">{{ msg.searchMode }}</span>
              </div>

              <!-- Safe Plain Text Rendering (no v-html XSS risk) -->
              <div v-if="!msg.comparisonTable" class="msg-text">{{ msg.content }}</div>
              <div v-else class="msg-text">以下是基于当前 SQLite 实时商品资料的结构化对比（统一价格单位为元，缺失项如实标注“资料未标注”）：</div>

              <!-- Safe Structured HTML Comparison Table -->
              <div v-if="msg.comparisonTable" class="cmp-table-wrap">
                <table class="cmp-table">
                  <thead>
                    <tr>
                      <th>对比项</th>
                      <th v-for="(h, hi) in msg.comparisonTable.headers" :key="hi">{{ h }}</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="row in msg.comparisonTable.rows" :key="row.attribute">
                      <td class="cmp-attr">{{ row.attribute }}</td>
                      <td
                        v-for="(val, vi) in row.values"
                        :key="vi"
                        :class="{ 'cmp-missing': val === '资料未标注' }"
                      >
                        {{ val }}
                      </td>
                    </tr>
                  </tbody>
                </table>
                <div class="cmp-note">注：“资料未标注”代表档案无核验数据，不代表明确不支持。</div>
              </div>

              <!-- Grounded Product Source Cards -->
              <div v-if="msg.sources && msg.sources.length > 0" class="sources-block">
                <div class="sources-title">实时商品依据（SQLite 校验，序号对应“第N款”）：</div>
                <div class="source-cards">
                  <div v-for="sp in msg.sources" :key="sp.product_id" class="source-card">
                    <div class="source-head">
                      <span class="ordinal-pill">第{{ sp.index }}款</span>
                      <span class="source-name">{{ sp.name }}</span>
                    </div>
                    <div class="source-info">
                      <span class="source-price">¥{{ sp.price }}</span>
                      <span class="source-cat">{{ sp.category_name || '未分类' }}</span>
                      <span :class="['source-stock', sp.in_stock ? 'ok' : 'out']">
                        {{ sp.in_stock ? `有货(${sp.available})` : '缺货(0)' }}
                      </span>
                    </div>
                    <div class="source-specs">
                      <span v-for="(val, key) in sp.specs" :key="key" class="spec-chip">{{ key }}：{{ val }}</span>
                      <span v-if="Object.keys(sp.specs || {}).length === 0" class="spec-chip missing">参数：资料未标注</span>
                    </div>
                  </div>
                </div>
              </div>

              <!-- Grounded Order Lookup Source Cards -->
              <div v-if="msg.orders && msg.orders.length > 0" class="sources-block">
                <div class="sources-title">本人订单只读核验（get_my_order）：</div>
                <div v-for="ord in msg.orders" :key="ord.order_id" class="order-source-card">
                  <span class="ord-no">{{ ord.order_no }}</span>
                  <el-tag :type="orderTagType(ord.status)" size="small">{{ orderStatusLabel(ord.status) }}</el-tag>
                  <span class="source-price">¥{{ ord.total }}</span>
                </div>
              </div>

              <!-- Grounded Demo Policy Citations -->
              <div v-if="msg.policies && msg.policies.length > 0" class="sources-block">
                <div class="sources-title">政策依据（以下均为本地演示政策，非真实承诺）：</div>
                <div v-for="pol in msg.policies" :key="pol.chunk_id" class="policy-card">
                  <div class="policy-title">
                    <el-tag size="small" type="info">演示政策</el-tag>
                    {{ pol.title }}
                    <code>{{ pol.chunk_id }}</code>
                    <span class="policy-ver">v{{ pol.version }}</span>
                  </div>
                  <div class="policy-body">{{ pol.content }}</div>
                </div>
              </div>

              <!-- Action Preview Card (Confirmation Gate for Add-to-Cart) -->
              <div v-if="msg.preview" class="preview-card">
                <div class="preview-head">
                  <el-tag :type="previewTagType(msg.preview.status)" effect="dark" size="small">
                    {{ previewStatusLabel(msg.preview.status) }}
                  </el-tag>
                  <strong>待确认加购预览（#{{ msg.preview.product_id }}）</strong>
                </div>
                <div class="preview-grid">
                  <div><span>商品：</span>{{ msg.preview.product_name }}</div>
                  <div><span>规格：</span>{{ msg.preview.selected_options || '默认规格' }}</div>
                  <div><span>单价：</span>¥{{ msg.preview.unit_price }}</div>
                  <div><span>本次加购：</span>{{ msg.preview.quantity }} 件（合计 ¥{{ msg.preview.line_total }}）</div>
                  <div><span>加购前/后：</span>{{ msg.preview.current_cart_quantity }} → {{ msg.preview.projected_cart_quantity }} 件</div>
                  <div><span>可售库存：</span>{{ msg.preview.available }} 件</div>
                </div>
                <div v-if="msg.preview.feedback" class="preview-feedback" :class="msg.preview.feedbackType">
                  {{ msg.preview.feedback }}
                </div>
                <div class="preview-actions">
                  <el-button
                    v-if="msg.preview.status === 'PENDING'"
                    type="primary"
                    size="small"
                    :loading="msg.preview.busy"
                    @click="handleConfirmPreview(msg.preview)"
                  >
                    确认加入购物车
                  </el-button>
                  <el-button
                    v-if="msg.preview.status === 'PENDING'"
                    size="small"
                    :disabled="msg.preview.busy"
                    @click="handleCancelPreview(msg.preview)"
                  >
                    取消预览
                  </el-button>
                  <el-button
                    v-if="msg.preview.status === 'CONSUMED'"
                    size="small"
                    plain
                    @click="handleConfirmPreview(msg.preview)"
                  >
                    再次提交同预览（验证幂等不重复）
                  </el-button>
                </div>
              </div>
            </div>
          </div>
        </div>

        <el-alert
          v-if="streamError"
          :title="streamError"
          type="error"
          show-icon
          style="margin: 8px 0"
          :closable="false"
        >
          <template #default>
            <el-button v-if="lastFailedPrompt" size="small" type="danger" plain @click="sendPrompt(lastFailedPrompt)">重试上一条</el-button>
          </template>
        </el-alert>

        <div class="composer">
          <el-input
            v-model="draftMessage"
            placeholder="输入需求，例如：找 160 元以内有货的茶 / 对比前两款 / 查一下我的订单 / 把第2款加两件"
            :disabled="streaming"
            @keyup.enter="handleSend"
          />
          <el-button v-if="streaming" type="warning" @click="abortStream">中断生成</el-button>
          <el-button v-else type="primary" :disabled="!draftMessage.trim()" @click="handleSend">发送</el-button>
        </div>
      </section>

      <!-- Right: Isolated Live Cart + Checkout + My Orders -->
      <section class="side-panel card">
        <el-alert
          v-if="currentUser.role !== 'customer'"
          title="当前为非买家角色，服务端已拦截购物车与订单接口（RBAC）。请切换为买家账号测试。"
          type="warning"
          show-icon
          :closable="false"
        />

        <el-tabs v-else v-model="activeRightTab" @tab-change="onRightTabChange">
          <!-- Tab 1: Cart & Subset Checkout -->
          <el-tab-pane :label="`购物车（${cart ? cart.total_quantity : 0}）`" name="cart">
            <div class="tab-top-bar">
              <span class="panel-sub">仅 {{ currentUser.username }} 可见 · 加购不预留库存</span>
              <el-button size="small" @click="refreshCart">刷新</el-button>
            </div>

            <el-alert v-if="cartError" :title="cartError" type="error" show-icon :closable="true" style="margin-bottom: 10px" @close="cartError = ''" />
            <el-alert v-if="orderNotice" :title="orderNotice" :type="orderNoticeType" show-icon :closable="true" style="margin-bottom: 10px" @close="orderNotice = ''" />

            <div v-if="!cart || cart.items.length === 0" class="empty-cart">
              购物车当前为空（共 0 件，小计 ¥0.00）。
            </div>

            <div v-else class="cart-list">
              <div v-for="item in cart.items" :key="itemIdentityKey(item)" class="cart-item">
                <div class="cart-item-title">
                  <el-checkbox
                    :model-value="selectedCartIds.includes(item.cart_item_id)"
                    :disabled="!item.is_active || item.available < item.quantity"
                    @change="val => toggleCartSelect(item.cart_item_id, val)"
                  >
                    <strong>{{ item.name }}</strong>
                  </el-checkbox>
                  <span class="cart-item-id">#{{ item.product_id }}</span>
                </div>
                <div class="cart-item-meta">
                  <span>商家：{{ item.merchant_name || '默认商家' }}</span>
                  <span>单价：¥{{ item.unit_price }}</span>
                  <span>可售：{{ item.available }}</span>
                </div>
                <el-alert v-if="item.warning" :title="item.warning" type="warning" :closable="false" style="margin: 6px 0" />
                <div class="cart-item-ops">
                  <el-input-number
                    :model-value="item.quantity"
                    :min="1"
                    :max="Math.max(1, item.available || 1)"
                    size="small"
                    @change="val => handleQtyChange(item.cart_item_id, val)"
                  />
                  <span class="line-total">小计 ¥{{ item.line_total }}</span>
                  <el-button size="small" type="danger" link @click="handleDeleteItem(item.cart_item_id)">删除</el-button>
                </div>
              </div>
            </div>

            <div class="cart-footer">
              <div>已选 <strong>{{ selectedCartIds.length }}</strong> 项</div>
              <div class="subtotal">整车：<strong>¥{{ cart ? cart.subtotal : '0.00' }}</strong></div>
            </div>

            <el-alert
              v-if="crossMerchantSelected"
              title="请按商家分别结算"
              type="warning"
              show-icon
              :closable="false"
              style="margin-top: 8px"
            />

            <div style="margin-top: 10px; display: flex; gap: 8px">
              <el-button
                type="primary"
                style="flex: 1"
                :disabled="selectedCartIds.length === 0 || crossMerchantSelected || checkoutLoading"
                :loading="checkoutLoading"
                @click="handleOpenCheckoutPreview"
              >
                去结算（核对选中报价）
              </el-button>
            </div>

            <!-- Uncertain / Lost-Response Recovery Banner (does NOT block new selections!) -->
            <div v-if="uncertainPendingIntents.length" class="uncertain-box">
              <div class="uncertain-title">上一笔提交结果暂未确认（可先核实订单，选择其他商品将使用独立提交标识）</div>
              <div v-for="item in uncertainPendingIntents" :key="item.fingerprint" class="uncertain-item">
                <div class="uncertain-meta">
                  <span>{{ item.itemsSummary }}</span>
                  <span class="price-nowrap">¥{{ (item.totalCents / 100).toFixed(2) }}</span>
                </div>
                <div class="checkout-idem">原提交标识：<code>{{ item.idemKey }}</code></div>
                <div class="preview-actions">
                  <el-button size="small" type="primary" plain @click="verifyOrdersFromUncertain">核实我的订单</el-button>
                  <el-button size="small" type="warning" plain :loading="orderSubmitting" @click="retryUncertainIntent(item)">用原标识重试</el-button>
                  <el-button size="small" link @click="dismissUncertainIntent(item.fingerprint)">已核实/清除提示</el-button>
                </div>
              </div>
            </div>

            <!-- Order Confirmation Box (Idempotent Submit) -->
            <div v-if="checkoutPreview" class="checkout-box">
              <div class="checkout-title">确认下单（未提交前不预留库存）</div>
              <div v-for="it in checkoutPreview.items" :key="it.cart_item_id" class="checkout-line">
                <span class="checkout-item-name">{{ it.product_name }} × {{ it.quantity }}</span>
                <span class="price-nowrap">¥{{ it.line_total }}</span>
              </div>
              <div class="checkout-total">
                <span>应付总额（整数分 {{ checkoutPreview.total_cents }}）：</span>
                <strong class="price-nowrap">¥{{ checkoutPreview.total }}</strong>
              </div>
              <div class="checkout-idem">提交标识：<code>{{ pendingOrderIdemKey }}</code></div>
              <div v-if="!isCheckoutPreviewFresh" class="preview-feedback error">
                勾选、数量或报价已变化，当前报价已失效，请重新点击「去结算（核对选中报价）」。
              </div>
              <div v-if="checkoutError" class="preview-feedback error">{{ checkoutError }}</div>
              <div v-if="checkoutPreview.issues && checkoutPreview.issues.length" class="preview-feedback error">
                {{ checkoutPreview.issues.join('；') }}
              </div>
              <div class="preview-actions">
                <el-button
                  type="danger"
                  size="small"
                  :disabled="!checkoutPreview.can_submit || !isCheckoutPreviewFresh"
                  :loading="orderSubmitting"
                  @click="handleSubmitOrder"
                >
                  提交订单（预留库存）
                </el-button>
                <el-button size="small" :disabled="orderSubmitting" @click="clearCheckoutBox">取消</el-button>
              </div>
            </div>
          </el-tab-pane>

          <!-- Tab 2: My Orders & Mock Payment -->
          <el-tab-pane :label="`我的订单（${orders.length}）`" name="orders">
            <div class="tab-top-bar">
              <span class="panel-sub">模拟支付（非真实扣款）</span>
              <el-button size="small" @click="refreshOrders">刷新</el-button>
            </div>

            <el-alert v-if="orderNotice" :title="orderNotice" :type="orderNoticeType" show-icon :closable="true" style="margin-bottom: 10px" @close="orderNotice = ''" />

            <div v-if="orders.length === 0" class="empty-cart">
              暂无订单记录。
            </div>

            <div v-else class="orders-list">
              <div v-for="ord in orders" :key="ord.order_id" class="order-card">
                <div class="order-head">
                  <code class="ord-no">{{ ord.order_no }}</code>
                  <el-tag :type="orderTagType(ord.status)" effect="dark" size="small">
                    {{ orderStatusLabel(ord.status) }}
                  </el-tag>
                </div>
                <div class="order-meta">
                  <span>ID #{{ ord.order_id }}</span>
                  <span class="order-amount">¥{{ ord.total }}（{{ ord.total_cents }} 分）</span>
                </div>
                <div class="order-items-mini">
                  <div v-for="it in ord.items" :key="it.order_item_id">
                    • {{ it.product_name }} × {{ it.quantity }}（<span class="price-nowrap">¥{{ it.unit_price }}</span>）
                  </div>
                </div>
                <div v-if="ord.status === 'PENDING' && ord.expires_at" class="order-expire">
                  有效期至：{{ formatTime(ord.expires_at) }}
                </div>
                <div v-if="ord.closed_reason" class="order-reason">关闭原因：{{ ord.closed_reason }}</div>

                <div v-if="ord.payment_events && ord.payment_events.length" class="order-events">
                  <div class="events-title">模拟支付事件记录：</div>
                  <div v-for="ev in ord.payment_events" :key="ev.event_id" class="ev-row">
                    <span>{{ ev.event_type }}</span>
                    <span v-if="ev.anomaly_flag" class="anomaly-pill">{{ ev.anomaly_flag }}</span>
                  </div>
                </div>

                <div v-if="ord.status === 'PENDING'" class="order-actions">
                  <el-button
                    type="success"
                    size="small"
                    :loading="orderBusyId === ord.order_id"
                    @click="handleMockPay(ord, 'succeeded')"
                  >
                    模拟支付成功
                  </el-button>
                  <el-button
                    size="small"
                    plain
                    :loading="orderBusyId === ord.order_id"
                    @click="handleMockPay(ord, 'failed')"
                  >
                    模拟支付失败
                  </el-button>
                  <el-button
                    type="danger"
                    size="small"
                    plain
                    :loading="orderBusyId === ord.order_id"
                    @click="handleCancelOrder(ord)"
                  >
                    取消订单
                  </el-button>
                </div>
              </div>
            </div>
          </el-tab-pane>
        </el-tabs>
      </section>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { fetchDemoAccountsV1 } from '@demo-accounts'
import { isCanceledError } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { useCartStore } from '@/stores/cart'
import {
  assistantSessionStorageKey,
  buildCartItemIdentity,
  buildIntentFingerprint,
  listUncertainIntents,
  makeIdemKey,
  normalizeSelectedOptions,
  readPendingIntentMap,
  removePendingIntent as removePendingIntentEntry,
  resolvePreviewItemsWithOptions,
  toExpectedOrderItems,
  writePendingIntentMap
} from '@/utils/orderGuard'
import {
  cancelCartPreviewV1,
  cancelOrderV1,
  createOrderV1,
  extractApiError,
  fetchAssistantSessionDetailV1,
  fetchOrdersV1,
  fetchPendingConfirmationsV1,
  mockPayOrderV1,
  previewOrderV1,
  streamAssistantSSE
} from '../../services/api'

const authStore = useAuthStore()
const cartStore = useCartStore()

// 统一复用 authStore 与 cartStore 作为唯一状态源
const currentUser = computed(() => (authStore.isAuthenticated ? authStore.user : null))
const cart = computed(() => (authStore.isCustomer ? cartStore.summary : null))

const demoAccounts = ref([])
const loginForm = ref({ username: 'demo_buyer', password: '' })
const loginLoading = ref(false)
const authError = ref('')

const sessionId = ref('')
const searchMode = ref('auto')
const lastSearchMode = ref('')
const messages = ref([])
const draftMessage = ref('')
const streaming = ref(false)
const streamError = ref('')
const lastFailedPrompt = ref('')
let abortController = null

const activeRightTab = ref('cart')
const cartError = ref('')
const selectedCartIds = ref([])
// 以复合身份快照记录用户勾选的行，彻底阻止删除重用 CartItemID 后继承旧勾选
const selectedItemSnapshots = ref({})

function itemIdentityKey (item) {
  return buildCartItemIdentity(item)
}

const crossMerchantSelected = computed(() => {
  if (!cart.value || selectedCartIds.value.length < 2) return false
  const selectedSet = new Set(selectedCartIds.value)
  const merchantIds = new Set(
    (cart.value.items || [])
      .filter(i => selectedSet.has(i.cart_item_id) && i.merchant_id != null)
      .map(i => i.merchant_id)
  )
  return merchantIds.size > 1
})

const checkoutPreview = ref(null)
const checkoutSnapshotMap = ref({})
const checkoutLoading = ref(false)
const checkoutError = ref('')
const pendingOrderIdemKey = ref('')
const pendingOrderFingerprint = ref('')
const orderSubmitting = ref(false)
const uncertainPendingIntents = ref([])
let previewRequestSeq = 0

const isCheckoutPreviewFresh = computed(() => {
  const prev = checkoutPreview.value
  if (!prev || !prev.can_submit || crossMerchantSelected.value) return false
  if (!Array.isArray(prev.items) || prev.items.length === 0) return false
  if (selectedCartIds.value.length !== prev.items.length) return false
  const prevIds = prev.items.map(i => i.cart_item_id).sort((a, b) => a - b)
  const selIds = [...selectedCartIds.value].sort((a, b) => a - b)
  for (let idx = 0; idx < prevIds.length; idx += 1) {
    if (prevIds[idx] !== selIds[idx]) return false
  }
  const cartMap = new Map((cart.value?.items || []).map(i => [Number(i.cart_item_id), i]))
  for (const pit of prev.items) {
    const id = Number(pit.cart_item_id)
    const live = cartMap.get(id)
    if (!live || !live.is_active) return false
    if (Number(live.product_id) !== Number(pit.product_id)) return false
    if (pit.merchant_id != null && live.merchant_id != null && Number(live.merchant_id) !== Number(pit.merchant_id)) return false
    const snapOpt = checkoutSnapshotMap.value[String(id)]?.selected_options
    const hasPreviewOpt = pit.selected_options !== undefined && pit.selected_options !== null && String(pit.selected_options).trim() !== ''
    const expectedOpt = hasPreviewOpt
      ? normalizeSelectedOptions(pit.selected_options)
      : (snapOpt !== undefined ? normalizeSelectedOptions(snapOpt) : null)
    if (expectedOpt !== null && normalizeSelectedOptions(live.selected_options) !== expectedOpt) return false
    if (Number(live.quantity) !== Number(pit.quantity)) return false
    if (Number(live.available) < Number(pit.quantity)) return false
    if (Number(live.unit_price_cents) !== Number(pit.unit_price_cents)) return false
  }
  return true
})

const orders = ref([])
const orderNotice = ref('')
const orderNoticeType = ref('success')
const orderBusyId = ref(null)

const chatScrollRef = ref(null)

const quickPrompts = [
  '找 160 元以内、有货的茶，不要保健品',
  '对比前两款',
  '退货政策是什么？会赔付吗？',
  '把第2款加两件',
  '查一下我的订单'
]

function syncUncertainList (username) {
  uncertainPendingIntents.value = username ? listUncertainIntents(username) : []
}

function roleLabel (role) {
  if (role === 'customer') return '买家'
  if (role === 'merchant') return '商家'
  if (role === 'admin') return '管理员'
  return role
}

function roleTagType (role) {
  if (role === 'customer') return 'success'
  if (role === 'merchant') return 'warning'
  return 'danger'
}

function previewStatusLabel (status) {
  if (status === 'PENDING') return '待确认'
  if (status === 'CONSUMED') return '已确认写入'
  if (status === 'CANCELLED') return '已取消'
  if (status === 'EXPIRED') return '已过期'
  return '已拒绝'
}

function previewTagType (status) {
  if (status === 'PENDING') return 'warning'
  if (status === 'CONSUMED') return 'success'
  if (status === 'CANCELLED') return 'info'
  return 'danger'
}

function orderStatusLabel (status) {
  if (status === 'PENDING') return '待支付'
  if (status === 'PAID') return '已支付（模拟）'
  if (status === 'CANCELLED') return '已取消'
  if (status === 'CLOSED_TIMEOUT') return '已超时关闭'
  return status
}

function orderTagType (status) {
  if (status === 'PENDING') return 'warning'
  if (status === 'PAID') return 'success'
  if (status === 'CANCELLED') return 'info'
  return 'danger'
}

function formatTime (iso) {
  if (!iso) return ''
  return String(iso).replace('T', ' ').slice(0, 19)
}

async function scrollToBottom () {
  await nextTick()
  if (chatScrollRef.value) {
    chatScrollRef.value.scrollTop = chatScrollRef.value.scrollHeight
  }
}

async function loadDemoAccounts () {
  try {
    const res = await fetchDemoAccountsV1()
    demoAccounts.value = res.accounts || []
  } catch (_) {
    demoAccounts.value = []
  }
}

function abortStream () {
  if (abortController) {
    abortController.abort()
    abortController = null
  }
  streaming.value = false
}

function invalidateCheckoutPreview () {
  previewRequestSeq += 1
  checkoutLoading.value = false
  checkoutPreview.value = null
  checkoutSnapshotMap.value = {}
  checkoutError.value = ''
  pendingOrderIdemKey.value = ''
  pendingOrderFingerprint.value = ''
}

function clearCartSelection () {
  selectedCartIds.value = []
  selectedItemSnapshots.value = {}
}

/**
 * 退出、换号或明确 401 失效时立即清空所有受保护及瞬态内容，绝不残留前一用户的草稿、错误或订单。
 */
function resetWorkspaceViewState () {
  abortStream()
  invalidateCheckoutPreview()
  clearCartSelection()
  draftMessage.value = ''
  lastFailedPrompt.value = ''
  streamError.value = ''
  messages.value = []
  sessionId.value = ''
  lastSearchMode.value = ''
  orders.value = []
  orderNotice.value = ''
  orderNoticeType.value = 'success'
  orderBusyId.value = null
  orderSubmitting.value = false
  cartError.value = ''
  uncertainPendingIntents.value = []
  activeRightTab.value = 'cart'
  loginForm.value.password = ''
}

function checkSessionError (err, snap, fallbackMsg) {
  if (isCanceledError(err) || !authStore.isSameSession(snap)) {
    return null
  }
  const e = extractApiError(err, fallbackMsg)
  if (e.status === 401) {
    authStore.handleUnauthorized({ epoch: snap.epoch, token: snap.token }, '登录已过期，请重新登录')
    authError.value = '登录已过期，请重新登录'
    return null
  }
  return e
}

function syncCartSelection () {
  const liveMap = new Map((cart.value?.items || []).map(i => [Number(i.cart_item_id), i]))
  const prevIds = selectedCartIds.value
  const prevSnapshots = selectedItemSnapshots.value
  const nextIds = []
  const nextSnapshots = {}
  let selectionChanged = false
  let priceOrQtyChanged = false

  for (const rawId of prevIds) {
    const id = Number(rawId)
    const live = liveMap.get(id)
    const saved = prevSnapshots[String(id)]
    if (!live || !live.is_active || live.available < live.quantity) {
      selectionChanged = true
      continue
    }
    const liveIdentity = itemIdentityKey(live)
    // 严格校验行号 + 商品 + 商家 + 规格复合身份，防止行号复用继承旧勾选
    if (!saved || saved.identity !== liveIdentity) {
      selectionChanged = true
      continue
    }
    if (saved.quantity !== live.quantity || saved.unit_price_cents !== live.unit_price_cents) {
      priceOrQtyChanged = true
    }
    nextIds.push(id)
    nextSnapshots[String(id)] = {
      identity: liveIdentity,
      quantity: live.quantity,
      unit_price_cents: live.unit_price_cents
    }
  }

  selectedCartIds.value = nextIds
  selectedItemSnapshots.value = nextSnapshots
  if (selectionChanged || priceOrQtyChanged || (checkoutPreview.value && !isCheckoutPreviewFresh.value)) {
    invalidateCheckoutPreview()
  }
}

function toggleCartSelect (cartItemId, checked) {
  const id = Number(cartItemId)
  if (checked) {
    const live = (cart.value?.items || []).find(i => Number(i.cart_item_id) === id)
    if (!live || !live.is_active || live.available < live.quantity) return
    if (!selectedCartIds.value.includes(id)) {
      selectedCartIds.value = [...selectedCartIds.value, id]
    }
    selectedItemSnapshots.value = {
      ...selectedItemSnapshots.value,
      [String(id)]: {
        identity: itemIdentityKey(live),
        quantity: live.quantity,
        unit_price_cents: live.unit_price_cents
      }
    }
  } else {
    selectedCartIds.value = selectedCartIds.value.filter(x => Number(x) !== id)
    const nextSnapshots = { ...selectedItemSnapshots.value }
    delete nextSnapshots[String(id)]
    selectedItemSnapshots.value = nextSnapshots
  }
  // 任何勾选变化都立即作废已打开或在途报价
  invalidateCheckoutPreview()
}

async function refreshCart (options) {
  const preserveError = Boolean(options && options.preserveError === true)
  const force = options && options.force !== undefined ? Boolean(options.force) : true
  if (!authStore.isCustomer) {
    cartStore.reset()
    return
  }
  const snap = authStore.snapshotSession()
  if (!preserveError) {
    cartError.value = ''
  }
  try {
    await cartStore.fetchCart({ preserveError, force })
    if (!authStore.isSameSession(snap)) return
    syncCartSelection()
  } catch (err) {
    const e = checkSessionError(err, snap, '获取购物车失败')
    if (!e) return
    cartError.value = `${e.message}（${e.code}）`
  }
}

async function refreshOrders () {
  if (!authStore.isCustomer) {
    orders.value = []
    return
  }
  const snap = authStore.snapshotSession()
  try {
    const data = await fetchOrdersV1(30)
    if (!authStore.isSameSession(snap)) return
    orders.value = Array.isArray(data) ? data : []
  } catch (err) {
    const e = checkSessionError(err, snap, '获取订单列表失败')
    if (!e) return
    orderNotice.value = `${e.message}（${e.code}）`
    orderNoticeType.value = 'error'
  }
}

function onRightTabChange (name) {
  if (name === 'orders') refreshOrders()
  if (name === 'cart') refreshCart()
}

async function restoreSession (username, snap) {
  if (!username || !authStore.isSameSession(snap)) return
  const savedSid = sessionStorage.getItem(assistantSessionStorageKey(username))
  if (!savedSid) return
  try {
    const detail = await fetchAssistantSessionDetailV1(savedSid)
    if (!authStore.isSameSession(snap)) return
    const nextMessages = (detail.history || []).map(h => ({
      role: h.role,
      content: h.content,
      runtimeMode: h.runtime_mode || '',
      searchMode: h.search_mode || '',
      sources: [],
      policies: [],
      orders: [],
      comparisonTable: null,
      preview: null
    }))
    if (snap.role === 'customer') {
      const pendings = await fetchPendingConfirmationsV1(detail.session_id)
      if (!authStore.isSameSession(snap)) return
      for (const p of pendings) {
        nextMessages.push({
          role: 'assistant',
          content: '恢复未完成的待确认加购预览（刷新页面不会自动加购）：',
          runtimeMode: 'local_rule_grounded',
          sources: [],
          policies: [],
          orders: [],
          comparisonTable: null,
          preview: { ...p, busy: false, feedback: '', feedbackType: '' }
        })
      }
    }
    sessionId.value = detail.session_id
    messages.value = nextMessages
    await scrollToBottom()
  } catch (err) {
    if (isCanceledError(err) || !authStore.isSameSession(snap)) return
    const e = extractApiError(err, '恢复会话失败')
    if (e.status === 401) {
      authStore.handleUnauthorized({ epoch: snap.epoch, token: snap.token }, '登录已过期，请重新登录')
      authError.value = '登录已过期，请重新登录'
      return
    }
    sessionStorage.removeItem(assistantSessionStorageKey(username))
    sessionId.value = ''
  }
}

let lastBootstrappedEpoch = -1

async function bootstrapForCurrentUser () {
  if (!authStore.isAuthenticated || !authStore.user) return
  const snap = authStore.snapshotSession()
  if (lastBootstrappedEpoch === snap.epoch) return
  lastBootstrappedEpoch = snap.epoch
  const activeUsername = authStore.user.username
  syncUncertainList(activeUsername)
  if (authStore.user.role === 'customer') {
    await Promise.all([refreshCart({ force: false }), refreshOrders()])
    if (!authStore.isSameSession(snap)) return
    await restoreSession(activeUsername, snap)
  } else {
    cartStore.reset()
    orders.value = []
  }
}

// 无论购物车数据由 authStore 登录/恢复还是本页面操作更新，都重新校验已选商品复合身份
watch(
  () => cartStore.summaryVersion,
  () => {
    syncCartSelection()
  }
)

watch(
  () => [authStore.sessionEpoch, authStore.authStatus, authStore.user?.username || ''],
  ([nextEpoch, nextStatus], [prevEpoch, prevStatus] = []) => {
    if (nextEpoch !== prevEpoch || nextStatus !== prevStatus) {
      lastBootstrappedEpoch = -1
      resetWorkspaceViewState()
      if (nextStatus === 'authenticated') {
        authError.value = ''
        bootstrapForCurrentUser()
      } else if (nextStatus === 'unauthenticated' && authStore.authError) {
        authError.value = authStore.authError
      } else if (nextStatus === 'unknown' && authStore.authError) {
        authError.value = authStore.authError
      }
    }
  }
)

async function handleRetryAuth () {
  authError.value = ''
  await authStore.hydrate({ force: true })
}

async function handleLogin () {
  authError.value = ''
  if (!loginForm.value.username || !loginForm.value.password) {
    authError.value = '请输入用户名和密码'
    return
  }
  loginLoading.value = true
  try {
    await authStore.login({
      username: loginForm.value.username.trim(),
      password: loginForm.value.password
    })
    loginForm.value.password = ''
  } catch (err) {
    const e = extractApiError(err, '登录失败')
    authError.value = e.message
  } finally {
    loginLoading.value = false
  }
}

async function handleLogout () {
  authError.value = ''
  resetWorkspaceViewState()
  await authStore.logout()
}

function startNewSession () {
  if (currentUser.value) {
    sessionStorage.removeItem(assistantSessionStorageKey(currentUser.value.username))
  }
  abortStream()
  sessionId.value = ''
  messages.value = []
  streamError.value = ''
  lastFailedPrompt.value = ''
  lastSearchMode.value = ''
}

async function sendPrompt (text) {
  if (!text || streaming.value) return
  draftMessage.value = text
  await handleSend()
}

async function handleSend () {
  const msgText = draftMessage.value.trim()
  if (!msgText || streaming.value || !authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  draftMessage.value = ''
  streamError.value = ''
  lastFailedPrompt.value = ''

  messages.value.push({ role: 'user', content: msgText })
  messages.value.push({
    role: 'assistant',
    content: '',
    runtimeMode: '',
    searchMode: '',
    sources: [],
    policies: [],
    orders: [],
    comparisonTable: null,
    preview: null
  })
  const reactiveEntry = messages.value[messages.value.length - 1]
  await scrollToBottom()

  const controller = new AbortController()
  abortController = controller
  streaming.value = true

  try {
    await streamAssistantSSE({
      message: msgText,
      sessionId: sessionId.value || null,
      searchMode: searchMode.value,
      token: snap.token,
      signal: controller.signal,
      onEvent: (eventName, data) => {
        if (!authStore.isSameSession(snap)) return
        if (eventName === 'session') {
          if (data.session_id) {
            sessionId.value = data.session_id
            sessionStorage.setItem(assistantSessionStorageKey(snap.username), data.session_id)
          }
          reactiveEntry.runtimeMode = data.runtime_mode || ''
          reactiveEntry.searchMode = data.search_mode || ''
          lastSearchMode.value = data.search_mode || ''
        } else if (eventName === 'sources') {
          reactiveEntry.sources = data.products || []
          reactiveEntry.policies = data.policies || []
          reactiveEntry.orders = data.orders || []
          reactiveEntry.comparisonTable = data.comparison_table || null
          reactiveEntry.runtimeMode = data.runtime_mode || reactiveEntry.runtimeMode
          reactiveEntry.searchMode = data.search_mode || reactiveEntry.searchMode
          lastSearchMode.value = data.search_mode || lastSearchMode.value
        } else if (eventName === 'delta') {
          reactiveEntry.content += data.text || ''
          scrollToBottom()
        } else if (eventName === 'action_preview') {
          reactiveEntry.preview = { ...data, busy: false, feedback: '', feedbackType: '' }
          scrollToBottom()
        } else if (eventName === 'error') {
          streamError.value = `${data.message || '导购流出错'}（${data.code || 'ERROR'}）`
          lastFailedPrompt.value = msgText
        }
      }
    })
  } catch (err) {
    if (!authStore.isSameSession(snap)) return
    if (isCanceledError(err)) {
      reactiveEntry.content += '\n\n[已中断生成：购物车与订单未被修改]'
    } else if (err?.status === 401) {
      authStore.handleUnauthorized({ epoch: snap.epoch, token: snap.token }, '登录已过期，请重新登录')
      authError.value = '登录已过期，请重新登录'
    } else {
      streamError.value = `${err.message || '导购连接失败'}（${err.code || 'NETWORK_ERROR'}）`
      lastFailedPrompt.value = msgText
    }
  } finally {
    if (authStore.isSameSession(snap) && abortController === controller) {
      streaming.value = false
      abortController = null
      await scrollToBottom()
    }
  }
}

async function handleConfirmPreview (preview) {
  if (!preview || preview.busy || !authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  preview.busy = true
  preview.feedback = ''
  try {
    const res = await cartStore.confirmAdd(preview.confirmation_token, sessionId.value || preview.session_id || null)
    if (!res || !authStore.isSameSession(snap)) return
    preview.status = res.status
    preview.feedback = res.idempotent_replay
      ? `幂等保护生效：${res.message}（当前购物车共 ${res.final_quantity} 件）`
      : res.message
    preview.feedbackType = res.idempotent_replay ? 'info' : 'success'
    syncCartSelection()
  } catch (err) {
    const e = checkSessionError(err, snap, '确认加购失败')
    if (!e) return
    preview.feedback = `${e.message}（${e.code}）`
    preview.feedbackType = 'error'
    if (e.code === 'PREVIEW_EXPIRED') preview.status = 'EXPIRED'
    if (e.code === 'PREVIEW_CANCELLED') preview.status = 'CANCELLED'
    if (['PRICE_CHANGED', 'OUT_OF_STOCK', 'PRODUCT_DELISTED'].includes(e.code)) preview.status = 'REJECTED'
  } finally {
    if (authStore.isSameSession(snap)) {
      preview.busy = false
    }
  }
}

async function handleCancelPreview (preview) {
  if (!preview || preview.busy || !authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  preview.busy = true
  try {
    const res = await cancelCartPreviewV1(preview.confirmation_token, sessionId.value || preview.session_id || null)
    if (!authStore.isSameSession(snap)) return
    preview.status = res.status
    preview.feedback = res.message
    preview.feedbackType = 'info'
  } catch (err) {
    const e = checkSessionError(err, snap, '取消预览失败')
    if (!e) return
    preview.feedback = `${e.message}（${e.code}）`
    preview.feedbackType = 'error'
  } finally {
    if (authStore.isSameSession(snap)) {
      preview.busy = false
    }
  }
}

async function handleQtyChange (cartItemId, newQty) {
  if (!newQty || !authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  cartError.value = ''
  invalidateCheckoutPreview()
  try {
    const updated = await cartStore.updateQuantity(cartItemId, newQty)
    if (!updated || !authStore.isSameSession(snap)) return
    syncCartSelection()
  } catch (err) {
    const e = checkSessionError(err, snap, '更新数量失败')
    if (!e) return
    cartError.value = `${e.message}（${e.code}）`
    await refreshCart({ preserveError: true, force: true })
  }
}

async function handleDeleteItem (cartItemId) {
  if (!authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  cartError.value = ''
  invalidateCheckoutPreview()
  try {
    const updated = await cartStore.removeItem(cartItemId)
    if (!updated || !authStore.isSameSession(snap)) return
    syncCartSelection()
  } catch (err) {
    const e = checkSessionError(err, snap, '删除商品失败')
    if (!e) return
    cartError.value = `${e.message}（${e.code}）`
    await refreshCart({ preserveError: true, force: true })
  }
}

function clearCheckoutBox () {
  invalidateCheckoutPreview()
}

function removePendingIntent (username, fingerprint) {
  if (!username || !fingerprint) return
  removePendingIntentEntry(username, fingerprint)
  if (currentUser.value?.username === username) {
    syncUncertainList(username)
  }
}

function dismissUncertainIntent (fingerprint) {
  if (!currentUser.value) return
  removePendingIntent(currentUser.value.username, fingerprint)
}

async function verifyOrdersFromUncertain () {
  await refreshOrders()
  activeRightTab.value = 'orders'
}

async function handleOpenCheckoutPreview () {
  checkoutError.value = ''
  orderNotice.value = ''
  if (!authStore.ensureWriteAllowed() || selectedCartIds.value.length === 0 || crossMerchantSelected.value) return
  const snap = authStore.snapshotSession()
  const reqSeq = ++previewRequestSeq
  const requestedIds = [...selectedCartIds.value].sort((a, b) => a - b)
  const requestedSnapshots = {}
  const liveMapBefore = new Map((cart.value?.items || []).map(i => [Number(i.cart_item_id), i]))
  for (const id of requestedIds) {
    const live = liveMapBefore.get(Number(id))
    if (live) {
      requestedSnapshots[String(Number(id))] = {
        identity: itemIdentityKey(live),
        product_id: Number(live.product_id),
        merchant_id: live.merchant_id,
        selected_options: normalizeSelectedOptions(live.selected_options),
        item_token: live.item_token || '',
        quantity: Number(live.quantity),
        unit_price_cents: Number(live.unit_price_cents)
      }
    }
  }
  checkoutLoading.value = true
  try {
    const prev = await previewOrderV1(requestedIds)
    if (!authStore.isSameSession(snap)) return
    // 丢弃选品变化后的在途乱序报价响应
    const currentSorted = [...selectedCartIds.value].sort((a, b) => a - b)
    const sameSelection =
      currentSorted.length === requestedIds.length &&
      currentSorted.every((id, idx) => id === requestedIds[idx])
    if (reqSeq !== previewRequestSeq || !sameSelection || crossMerchantSelected.value) {
      return
    }
    // 核价返回时校验商品复合身份（防止核价期间商品/商家/规格/行令牌被替换导致旧报价重新生效）
    const liveMapAfter = new Map((cart.value?.items || []).map(i => [Number(i.cart_item_id), i]))
    const previewItemsRaw = Array.isArray(prev.items) ? prev.items : []
    let identityMismatch = previewItemsRaw.length !== requestedIds.length
    for (const pit of previewItemsRaw) {
      const id = Number(pit.cart_item_id)
      const before = requestedSnapshots[String(id)]
      const after = liveMapAfter.get(id)
      if (!before || !after) {
        identityMismatch = true
        break
      }
      if (
        Number(pit.product_id) !== before.product_id ||
        Number(after.product_id) !== before.product_id ||
        (pit.merchant_id != null && before.merchant_id != null && Number(pit.merchant_id) !== Number(before.merchant_id)) ||
        (pit.item_token && before.item_token && String(pit.item_token) !== String(before.item_token)) ||
        itemIdentityKey(after) !== before.identity
      ) {
        identityMismatch = true
        break
      }
      if (
        pit.selected_options !== undefined &&
        pit.selected_options !== null &&
        normalizeSelectedOptions(pit.selected_options) !== before.selected_options
      ) {
        identityMismatch = true
        break
      }
    }
    if (identityMismatch) {
      clearCartSelection()
      invalidateCheckoutPreview()
      cartError.value = '商品或规格已变化，已撤销旧勾选与报价，请重新勾选后再核价。'
      await refreshCart({ preserveError: true, force: true })
      return
    }

    // 后端 /v1/orders/preview 可能省略 selected_options，依据已校验的购物车快照补全规格以区分指纹
    const enrichedItems = resolvePreviewItemsWithOptions(previewItemsRaw, requestedSnapshots)
    const normalizedPreview = {
      ...prev,
      items: enrichedItems
    }
    const fp = buildIntentFingerprint(enrichedItems, normalizedPreview.total_cents)
    const mapObj = readPendingIntentMap(snap.username)
    const existing = mapObj[fp]
    const key = existing?.idemKey || makeIdemKey()
    checkoutSnapshotMap.value = requestedSnapshots
    checkoutPreview.value = normalizedPreview
    pendingOrderFingerprint.value = fp
    pendingOrderIdemKey.value = key
  } catch (err) {
    if (reqSeq !== previewRequestSeq) return
    const e = checkSessionError(err, snap, '获取结算报价失败')
    if (!e) return
    cartError.value = `${e.message}（${e.code}）`
  } finally {
    if (authStore.isSameSession(snap) && reqSeq === previewRequestSeq) {
      checkoutLoading.value = false
    }
  }
}

async function submitOrderPayload ({ cartItemIds, expectedTotalCents, expectedItems, idempotencyKey, fingerprint, itemsSummary }) {
  if (!authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  const targetUsername = snap.username
  orderSubmitting.value = true
  try {
    // 发单前先持久化待核实意图，确保刷新/断网/5xx 身份校验异常后仍可恢复原单
    if (targetUsername && fingerprint && idempotencyKey) {
      const mapObj = readPendingIntentMap(targetUsername)
      mapObj[fingerprint] = {
        idemKey: idempotencyKey,
        cartItemIds: [...cartItemIds].sort((a, b) => a - b),
        expectedItems: expectedItems || null,
        totalCents: expectedTotalCents,
        itemsSummary: itemsSummary || '选中商品',
        createdAt: mapObj[fingerprint]?.createdAt || Date.now(),
        uncertain: true
      }
      writePendingIntentMap(targetUsername, mapObj)
      syncUncertainList(targetUsername)
    }

    const res = await createOrderV1({
      cartItemIds,
      expectedTotalCents,
      expectedItems,
      idempotencyKey
    })
    if (targetUsername && fingerprint) {
      removePendingIntent(targetUsername, fingerprint)
    }
    if (!authStore.isSameSession(snap)) return
    invalidateCheckoutPreview()
    clearCartSelection()
    orderNotice.value = res.message
    orderNoticeType.value = res.idempotent_replay ? 'info' : 'success'
    await Promise.all([refreshCart({ force: true }), refreshOrders()])
    if (!authStore.isSameSession(snap)) return
    activeRightTab.value = 'orders'
  } catch (err) {
    const e = checkSessionError(err, snap, '提交订单失败')
    if (!e) return
    if (e.isUnavailable) {
      checkoutError.value = `${e.message}（原提交结果暂未确认，可先核实订单，或用原标识重试；选择其他商品将使用独立提交标识）`
      cartError.value = checkoutError.value
    } else {
      // 服务端明确拒绝（4xx）：移除本条待核实标记
      if (targetUsername && fingerprint) {
        removePendingIntent(targetUsername, fingerprint)
      }
      if (e.code === 'CROSS_MERCHANT_CHECKOUT') {
        checkoutError.value = '请按商家分别结算'
      } else if (e.code === 'CHECKOUT_ITEM_MISMATCH') {
        // 立即撤销旧勾选、旧报价与在途核价，强制由买家重新勾选替换品
        clearCartSelection()
        invalidateCheckoutPreview()
        checkoutError.value = '商品已变化，本次未下单。请重新勾选商品并核对价格。'
      } else {
        checkoutError.value = `${e.message}（${e.code}）`
      }
      cartError.value = checkoutError.value
    }
    if (['PRICE_CHANGED', 'OUT_OF_STOCK', 'PRODUCT_DELISTED', 'NOT_FOUND', 'CHECKOUT_ITEM_MISMATCH'].includes(e.code)) {
      await refreshCart({ preserveError: true, force: true })
    }
  } finally {
    if (authStore.isSameSession(snap)) {
      orderSubmitting.value = false
    }
  }
}

async function handleSubmitOrder () {
  if (!checkoutPreview.value || orderSubmitting.value) return
  if (!authStore.ensureWriteAllowed()) return
  if (!isCheckoutPreviewFresh.value) {
    invalidateCheckoutPreview()
    cartError.value = '勾选、数量或报价已变化，旧报价已失效，请重新点击「去结算（核对选中报价）」。'
    return
  }
  checkoutError.value = ''
  const prev = checkoutPreview.value
  const cartItemIds = prev.items.map(i => i.cart_item_id)
  const expectedItems = toExpectedOrderItems(prev.items)
  const itemsSummary = prev.items.map(i => `${i.product_name} × ${i.quantity}`).join('、')
  await submitOrderPayload({
    cartItemIds,
    expectedTotalCents: prev.total_cents,
    expectedItems,
    idempotencyKey: pendingOrderIdemKey.value,
    fingerprint: pendingOrderFingerprint.value,
    itemsSummary
  })
}

async function retryUncertainIntent (intent) {
  if (!intent || orderSubmitting.value) return
  if (!authStore.ensureWriteAllowed()) return
  checkoutError.value = ''
  cartError.value = ''
  await submitOrderPayload({
    cartItemIds: intent.cartItemIds,
    expectedTotalCents: intent.totalCents,
    expectedItems: intent.expectedItems || null,
    idempotencyKey: intent.idemKey,
    fingerprint: intent.fingerprint,
    itemsSummary: intent.itemsSummary
  })
}

async function handleMockPay (ord, outcome) {
  if (!authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  orderBusyId.value = ord.order_id
  orderNotice.value = ''
  try {
    const res = await mockPayOrderV1(ord.order_id, {
      simulatedOutcome: outcome,
      amountCents: ord.total_cents
    })
    if (!authStore.isSameSession(snap)) return
    if (res.anomaly_flag === 'LATE_PAYMENT_AFTER_CLOSE' || res.order?.status === 'CLOSED_TIMEOUT') {
      orderNotice.value = `订单已过期：${res.message}`
      orderNoticeType.value = 'warning'
    } else {
      orderNotice.value = res.message
      orderNoticeType.value = res.anomaly_flag ? 'warning' : (outcome === 'succeeded' ? 'success' : 'info')
    }
    await refreshOrders()
  } catch (err) {
    const e = checkSessionError(err, snap, '模拟支付失败')
    if (!e) return
    orderNotice.value = e.isUnavailable ? e.message : `${e.message}（${e.code}）`
    orderNoticeType.value = 'error'
  } finally {
    if (authStore.isSameSession(snap)) {
      orderBusyId.value = null
    }
  }
}

async function handleCancelOrder (ord) {
  if (!authStore.ensureWriteAllowed()) return
  const snap = authStore.snapshotSession()
  orderBusyId.value = ord.order_id
  orderNotice.value = ''
  try {
    await cancelOrderV1(ord.order_id, '用户主动取消')
    if (!authStore.isSameSession(snap)) return
    orderNotice.value = `订单 ${ord.order_no} 已取消，预留库存已释放。`
    orderNoticeType.value = 'info'
    await refreshOrders()
  } catch (err) {
    const e = checkSessionError(err, snap, '取消订单失败')
    if (!e) return
    orderNotice.value = e.isUnavailable ? e.message : `${e.message}（${e.code}）`
    orderNoticeType.value = 'error'
  } finally {
    if (authStore.isSameSession(snap)) {
      orderBusyId.value = null
    }
  }
}

onMounted(async () => {
  await loadDemoAccounts()
  if (authStore.hasStoredToken && !authStore.hydrated && !authStore.isTemporarilyUnavailable) {
    await authStore.hydrate()
  }
  if (authStore.isAuthenticated) {
    await bootstrapForCurrentUser()
  } else if (authStore.authStatus === 'unauthenticated' && authStore.authError) {
    authError.value = authStore.authError
  }
})

onBeforeUnmount(() => {
  abortStream()
})
</script>

<style scoped>
.m3-workspace { display: flex; flex-direction: column; gap: 16px; }
.card { background: #fff; border-radius: 12px; padding: 16px 18px; box-shadow: 0 2px 10px rgba(0, 0, 0, 0.05); }
.auth-bar-row { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }
.user-summary { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.user-name { font-weight: 700; font-size: 15px; color: #1f2937; }
.user-balance { font-size: 13px; color: #4b5563; }
.runtime-pill { font-size: 12px; color: #1d4ed8; background: #eff6ff; border: 1px solid #bfdbfe; padding: 2px 8px; border-radius: 999px; }
.login-title { font-size: 16px; font-weight: 700; color: #1f2937; margin-bottom: 4px; }
.login-hint { font-size: 12px; color: #6b7280; margin-bottom: 12px; }
.login-form { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.login-input { width: 230px; max-width: 100%; }

.workspace-grid { display: grid; grid-template-columns: minmax(0, 1.8fr) minmax(360px, 1.1fr); gap: 16px; align-items: start; }
.panel-header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 12px; border-bottom: 1px solid #f0f2f5; padding-bottom: 10px; margin-bottom: 10px; }
.panel-header h3 { margin: 0; font-size: 16px; color: #111827; }
.panel-sub { font-size: 12px; color: #6b7280; margin-top: 2px; word-break: break-all; }
.mode-badge { margin-left: 8px; background: #f3f4f6; padding: 1px 6px; border-radius: 4px; color: #374151; white-space: nowrap; }
.prompt-chips { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 10px; }
.chips-label { font-size: 12px; color: #6b7280; }
.chat-messages { height: 480px; overflow-y: auto; padding: 10px; background: #f9fafb; border-radius: 8px; border: 1px solid #e5e7eb; display: flex; flex-direction: column; gap: 12px; }
.empty-chat, .empty-cart { color: #6b7280; font-size: 13px; padding: 20px; text-align: center; line-height: 1.7; }
.msg-row { display: flex; min-width: 0; }
.msg-user { justify-content: flex-end; }
.msg-assistant { justify-content: flex-start; }
.msg-bubble { max-width: 96%; min-width: 0; padding: 10px 14px; border-radius: 10px; font-size: 13px; line-height: 1.65; box-sizing: border-box; }
.msg-user .msg-bubble { background: #dc2626; color: #fff; }
.msg-assistant .msg-bubble { background: #fff; color: #1f2937; border: 1px solid #e5e7eb; width: 100%; }
.msg-meta { display: flex; flex-wrap: wrap; gap: 6px 8px; align-items: center; font-size: 11px; opacity: 0.85; margin-bottom: 4px; }
.meta-tag { background: #f3f4f6; color: #374151; padding: 0 5px; border-radius: 4px; white-space: nowrap; }
.msg-text { white-space: pre-wrap; word-break: break-word; }

.cmp-table-wrap { margin-top: 8px; overflow-x: auto; -webkit-overflow-scrolling: touch; }
.cmp-table { width: 100%; min-width: 340px; border-collapse: collapse; font-size: 12px; }
.cmp-table th, .cmp-table td { border: 1px solid #e5e7eb; padding: 6px 8px; text-align: left; vertical-align: top; word-break: normal; overflow-wrap: break-word; }
.cmp-table th { background: #f3f4f6; font-weight: 600; }
.cmp-attr { font-weight: 600; background: #fafafa; width: 88px; white-space: nowrap; }
.cmp-missing { color: #9a3412; background: #fff7ed; white-space: nowrap; }
.cmp-note { margin-top: 4px; font-size: 11px; color: #6b7280; }

.sources-block { margin-top: 10px; border-top: 1px dashed #e5e7eb; padding-top: 8px; }
.sources-title { font-size: 12px; font-weight: 600; color: #4b5563; margin-bottom: 6px; }
.source-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 8px; }
.source-card { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 8px; min-width: 0; }
.source-head { display: flex; align-items: flex-start; gap: 6px; margin-bottom: 4px; }
.ordinal-pill { background: #dc2626; color: #fff; font-size: 11px; padding: 1px 6px; border-radius: 999px; flex-shrink: 0; white-space: nowrap; }
.source-name { font-weight: 600; font-size: 12px; color: #111827; word-break: break-word; }
.source-info { display: flex; flex-wrap: wrap; gap: 4px 8px; font-size: 12px; margin-bottom: 4px; align-items: center; }
.source-price, .price-nowrap { color: #dc2626; font-weight: 700; white-space: nowrap; flex-shrink: 0; }
.source-stock { white-space: nowrap; }
.source-stock.ok { color: #15803d; }
.source-stock.out { color: #b91c1c; }
.source-specs { display: flex; flex-wrap: wrap; gap: 4px; }
.spec-chip { font-size: 11px; background: #fff; border: 1px solid #e5e7eb; border-radius: 4px; padding: 1px 5px; color: #4b5563; white-space: nowrap; max-width: 100%; overflow: hidden; text-overflow: ellipsis; }
.spec-chip.missing { color: #9a3412; background: #fff7ed; }

.order-source-card { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 6px 10px; margin-bottom: 6px; font-size: 12px; }
.policy-card { background: #f0f9ff; border: 1px solid #bae6fd; border-radius: 8px; padding: 8px 10px; margin-bottom: 6px; }
.policy-title { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 12px; font-weight: 600; margin-bottom: 4px; }
.policy-ver { color: #6b7280; font-weight: 400; }
.policy-body { font-size: 12px; color: #334155; }

.preview-card { margin-top: 10px; border: 2px solid #f59e0b; background: #fffbeb; border-radius: 10px; padding: 12px; }
.preview-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 8px; }
.preview-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px 12px; font-size: 12px; color: #374151; }
.preview-grid span { color: #6b7280; }
.preview-feedback { margin-top: 8px; font-size: 12px; padding: 6px 8px; border-radius: 6px; word-break: break-word; }
.preview-feedback.success { background: #dcfce7; color: #166534; }
.preview-feedback.info { background: #e0f2fe; color: #075985; }
.preview-feedback.error { background: #fee2e2; color: #991b1b; }
.preview-actions { margin-top: 10px; display: flex; gap: 8px; flex-wrap: wrap; }
.composer { display: flex; gap: 8px; margin-top: 10px; }

.tab-top-bar { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 10px; }
.cart-list, .orders-list { display: flex; flex-direction: column; gap: 10px; max-height: 410px; overflow-y: auto; }
.cart-item, .order-card { border: 1px solid #e5e7eb; border-radius: 8px; padding: 10px; background: #fafafa; min-width: 0; }
.cart-item-title, .order-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; font-size: 13px; color: #111827; gap: 6px; }
.cart-item-id { color: #9ca3af; font-size: 12px; white-space: nowrap; }
.cart-item-meta, .order-meta { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px 8px; font-size: 12px; color: #4b5563; margin: 4px 0 8px; }
.cart-item-ops { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.line-total, .order-amount { font-weight: 700; color: #dc2626; font-size: 13px; white-space: nowrap; flex-shrink: 0; }
.cart-footer { margin-top: 12px; padding-top: 10px; border-top: 1px solid #e5e7eb; display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; font-size: 14px; }
.subtotal strong { color: #dc2626; font-size: 18px; white-space: nowrap; }

.checkout-box { margin-top: 12px; border: 2px solid #dc2626; background: #fef2f2; border-radius: 10px; padding: 12px; font-size: 12px; }
.checkout-title { font-weight: 700; color: #991b1b; margin-bottom: 6px; font-size: 13px; }
.uncertain-box { margin-top: 10px; border: 1.5px solid #d97706; background: #fffbeb; border-radius: 8px; padding: 10px 12px; font-size: 12px; }
.uncertain-title { font-weight: 700; color: #92400e; margin-bottom: 6px; line-height: 1.5; }
.uncertain-item + .uncertain-item { margin-top: 8px; padding-top: 8px; border-top: 1px dashed #fcd34d; }
.uncertain-meta { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; color: #374151; }
.side-panel :deep(.el-alert) { padding-right: 28px; }
.checkout-line { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; margin: 3px 0; color: #374151; }
.checkout-item-name { min-width: 0; word-break: break-word; }
.checkout-total { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 6px; margin-top: 8px; padding-top: 6px; border-top: 1px dashed #fca5a5; font-size: 13px; }
.checkout-idem { margin-top: 4px; color: #6b7280; font-size: 11px; word-break: break-all; }

.ord-no { font-size: 12px; font-weight: 700; color: #111827; word-break: break-all; }
.order-items-mini { font-size: 12px; color: #374151; margin-bottom: 4px; word-break: break-word; }
.order-expire { font-size: 11px; color: #b45309; }
.order-reason { font-size: 11px; color: #6b7280; }
.order-events { margin-top: 6px; padding: 6px 8px; background: #fff; border: 1px solid #e5e7eb; border-radius: 6px; font-size: 11px; }
.events-title { color: #6b7280; margin-bottom: 2px; }
.ev-row { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 6px; }
.anomaly-pill { background: #fef3c7; color: #92400e; padding: 0 5px; border-radius: 4px; font-weight: 600; white-space: nowrap; }
.order-actions { margin-top: 8px; display: flex; gap: 6px; flex-wrap: wrap; }

@media (max-width: 960px) {
  .workspace-grid { grid-template-columns: minmax(0, 1fr); }
}

@media (max-width: 640px) {
  .card { padding: 12px; }
  .login-input { width: 100%; }
  .login-form .el-button { width: 100%; }
  .chat-messages { height: 380px; padding: 8px; }
  .msg-bubble { max-width: 100%; padding: 8px 10px; }
  .preview-grid { grid-template-columns: 1fr; }
  .source-cards { grid-template-columns: 1fr; }
  .composer { flex-direction: column; }
  .composer .el-button { width: 100%; }
  .cart-item-title :deep(.el-checkbox__label) { white-space: normal; word-break: break-word; }
  .ord-no { font-size: 11px; }
}
</style>
