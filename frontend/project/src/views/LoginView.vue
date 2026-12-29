<template>
  <div class="login-page">
    <div class="login-shell">
      <!-- 左侧品牌展示区（桌面端） -->
      <section class="brand-panel" aria-label="平台介绍">
        <div class="brand-top">
          <BrandLogo size="lg" subtitle="现代智能电商平台" />
        </div>

        <div class="brand-copy">
          <h1>清晰选品，安心下单</h1>
          <p>
            汇集居家、美食、数码、个护等精选好物，支持快速分类筛选、实时库存查询与清晰的订单流程。
          </p>
          <ul class="feature-list">
            <li>
              <span class="feature-icon"><AppIcon name="search" :size="16" /></span>
              <span>直观高效的商品检索与价格筛选</span>
            </li>
            <li>
              <span class="feature-icon"><AppIcon name="check" :size="16" /></span>
              <span>实时可售库存核验，规格参数透明标注</span>
            </li>
            <li>
              <span class="feature-icon"><AppIcon name="shield" :size="16" /></span>
              <span>严格的账号隔离与订单状态保护</span>
            </li>
          </ul>
        </div>

        <div class="brand-foot">
          <router-link to="/products" class="guest-browse-link">
            先浏览商城商品
            <AppIcon name="arrow-right" :size="15" />
          </router-link>
        </div>
      </section>

      <!-- 右侧登录表单卡片 -->
      <section class="form-panel">
        <div class="mobile-brand">
          <BrandLogo size="md" subtitle="现代智能电商平台" />
        </div>

        <div class="form-card">
          <div class="form-header">
            <h2>账号登录</h2>
            <p class="form-subtitle">
              {{ isLocalDemo ? '当前为本地演示环境，交易为模拟操作。' : '请使用已开通的拼宝东账号登录。' }}
            </p>
          </div>

          <el-alert
            v-if="errorMessage"
            :title="errorMessage"
            type="error"
            show-icon
            :closable="false"
            class="form-alert"
          />

          <el-form
            ref="formRef"
            :model="form"
            :rules="rules"
            label-position="top"
            size="large"
            @submit.prevent="handleSubmit"
          >
            <el-form-item label="登录身份" prop="role">
              <div class="role-tabs" role="radiogroup" aria-label="选择登录身份">
                <button
                  v-for="opt in roleOptions"
                  :key="opt.value"
                  type="button"
                  class="role-tab"
                  :class="{ active: form.role === opt.value }"
                  :aria-checked="form.role === opt.value"
                  role="radio"
                  @click="form.role = opt.value"
                >
                  {{ opt.label }}
                </button>
              </div>
            </el-form-item>

            <el-form-item label="用户名" prop="username">
              <el-input
                v-model="form.username"
                placeholder="请输入用户名"
                autocomplete="username"
                clearable
                @keyup.enter="handleSubmit"
              >
                <template #prefix>
                  <AppIcon name="user" :size="16" />
                </template>
              </el-input>
            </el-form-item>

            <el-form-item label="密码" prop="password">
              <el-input
                v-model="form.password"
                :type="showPassword ? 'text' : 'password'"
                placeholder="请输入密码"
                autocomplete="current-password"
                @keyup.enter="handleSubmit"
              >
                <template #prefix>
                  <AppIcon name="lock" :size="16" />
                </template>
                <template #suffix>
                  <button
                    type="button"
                    class="pwd-toggle"
                    :aria-label="showPassword ? '隐藏密码' : '显示密码'"
                    @click="showPassword = !showPassword"
                  >
                    <AppIcon :name="showPassword ? 'eye-off' : 'eye'" :size="16" />
                  </button>
                </template>
              </el-input>
            </el-form-item>

            <el-button
              type="primary"
              native-type="submit"
              class="submit-btn"
              :loading="submitting"
              :disabled="submitting"
            >
              {{ submitting ? '登录中...' : '登录' }}
            </el-button>
          </el-form>

          <!-- 仅本地演示模式显示从后端读取的非敏感演示账号提示 -->
          <div v-if="isLocalDemo && demoAccounts.length > 0" class="demo-hint-box">
            <div class="demo-hint-title">本地演示账号（点击填充用户名）</div>
            <div class="demo-hint-list">
              <button
                v-for="acc in demoAccounts"
                :key="`${acc.role}-${acc.username}`"
                type="button"
                class="demo-chip"
                @click="fillDemoAccount(acc)"
              >
                {{ acc.username }}
              </button>
            </div>
            <p class="demo-hint-note">密码请查阅本地 README，前端不存储明文密码。</p>
          </div>

          <div class="form-footer">
            <router-link to="/products" class="footer-link">
              返回商城浏览
            </router-link>
            <span class="footer-note">暂未开放自助注册</span>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { fetchDemoAccountsV1 } from '@demo-accounts'
import { extractApiError } from '@/api/client'
import { IS_LOCAL_DEMO_MODE, isSafeInternalRedirect } from '@/utils/constants'
import BrandLogo from '@/components/common/BrandLogo.vue'
import AppIcon from '@/components/common/AppIcon.vue'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const isLocalDemo = IS_LOCAL_DEMO_MODE

const formRef = ref(null)
const submitting = ref(false)
const showPassword = ref(false)
const errorMessage = ref('')
const demoAccounts = ref([])

const roleOptions = [
  { value: 'customer', label: '买家' },
  { value: 'admin', label: '管理员' },
  { value: 'merchant', label: '商家' }
]

const form = reactive({
  role: 'customer',
  username: '',
  password: ''
})

const rules = {
  username: [{ required: true, whitespace: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }]
}

function resolvePostLoginPath(role) {
  const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : ''
  if (isSafeInternalRedirect(redirect) && !redirect.startsWith('/login')) {
    if (redirect.startsWith('/admin') && role !== 'admin') {
      return '/products'
    }
    return redirect
  }
  if (role === 'admin') return '/admin'
  return '/products'
}

function fillDemoAccount(acc) {
  form.username = acc.username
  form.role = acc.role
  form.password = ''
  errorMessage.value = ''
}

async function handleSubmit() {
  if (submitting.value) return
  errorMessage.value = ''
  try {
    await formRef.value?.validate()
  } catch (_) {
    return
  }

  submitting.value = true
  try {
    const user = await authStore.login({
      username: form.username.trim(),
      password: form.password,
      role: form.role
    })
    form.password = ''
    if (user.role === 'merchant') {
      ElMessage.info('商家工作台将在后续版本开放，当前已为你跳转至商城前台。')
    } else {
      ElMessage.success(`欢迎回来，${user.username}`)
    }
    router.replace(resolvePostLoginPath(user.role)).catch(() => {})
  } catch (err) {
    const e = extractApiError(err, '登录失败，请检查用户名、密码和身份选择')
    errorMessage.value = e.message
  } finally {
    submitting.value = false
  }
}

onMounted(async () => {
  if (isLocalDemo) {
    try {
      const data = await fetchDemoAccountsV1()
      if (data?.enabled && Array.isArray(data.accounts)) {
        demoAccounts.value = data.accounts
      }
    } catch (_) {
      demoAccounts.value = []
    }
  }
})
</script>

<style scoped>
.login-page {
  min-height: 100vh;
  background: var(--pbd-bg);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
}

.login-shell {
  width: 100%;
  max-width: 960px;
  min-height: 540px;
  background: var(--pbd-surface);
  border: 1px solid var(--pbd-border);
  border-radius: 16px;
  overflow: hidden;
  display: grid;
  grid-template-columns: 1.05fr 1fr;
  box-shadow: var(--pbd-shadow-sm);
}

.brand-panel {
  position: relative;
  padding: 40px 36px;
  background: #fdfafa;
  border-right: 1px solid var(--pbd-border);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 32px;
}

.brand-panel::before {
  content: '';
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  height: 4px;
  background: var(--pbd-brand);
}

.brand-copy h1 {
  margin: 0;
  font-size: 28px;
  font-weight: 700;
  letter-spacing: -0.02em;
  color: var(--pbd-text);
  line-height: 1.3;
}

.brand-copy > p {
  margin: 14px 0 0;
  font-size: 14px;
  line-height: 1.75;
  color: var(--pbd-text-secondary);
}

.feature-list {
  margin: 28px 0 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.feature-list li {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
  color: var(--pbd-text-secondary);
}

.feature-icon {
  width: 30px;
  height: 30px;
  border-radius: 8px;
  background: var(--pbd-brand-soft);
  color: var(--pbd-brand);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.guest-browse-link {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--pbd-brand);
}

.guest-browse-link:hover {
  text-decoration: underline;
}

.form-panel {
  padding: 40px 38px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  background: var(--pbd-surface);
}

.mobile-brand {
  display: none;
  justify-content: center;
  margin-bottom: 24px;
}

.form-card {
  width: 100%;
  max-width: 360px;
  margin: 0 auto;
}

.form-header h2 {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  color: var(--pbd-text);
}

.form-subtitle {
  margin: 6px 0 22px;
  font-size: 13px;
  color: var(--pbd-text-muted);
}

.form-alert {
  margin-bottom: 16px;
}

.role-tabs {
  width: 100%;
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
  padding: 4px;
  border-radius: var(--pbd-radius-md);
  background: var(--pbd-surface-muted);
}

.role-tab {
  border: none;
  background: transparent;
  padding: 7px 10px;
  border-radius: var(--pbd-radius-sm);
  font-size: 13px;
  font-weight: 500;
  color: var(--pbd-text-secondary);
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
}

.role-tab.active {
  background: var(--pbd-surface);
  color: var(--pbd-brand);
  box-shadow: var(--pbd-shadow-xs);
}

.pwd-toggle {
  border: none;
  background: transparent;
  color: var(--pbd-text-muted);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  padding: 2px;
}

.pwd-toggle:hover {
  color: var(--pbd-text);
}

.submit-btn {
  width: 100%;
  height: 44px;
  margin-top: 6px;
  font-size: 15px;
  font-weight: 600;
  border-radius: var(--pbd-radius-md);
}

.demo-hint-box {
  margin-top: 20px;
  padding: 12px;
  border-radius: var(--pbd-radius-md);
  background: var(--pbd-surface-subtle);
  border: 1px dashed var(--pbd-border-strong);
}

.demo-hint-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--pbd-text-secondary);
  margin-bottom: 8px;
}

.demo-hint-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.demo-chip {
  border: 1px solid var(--pbd-border-strong);
  background: var(--pbd-surface);
  color: var(--pbd-text-secondary);
  font-size: 12px;
  padding: 3px 9px;
  border-radius: var(--pbd-radius-pill);
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease;
}

.demo-chip:hover {
  border-color: var(--pbd-brand);
  color: var(--pbd-brand);
}

.demo-hint-note {
  margin: 8px 0 0;
  font-size: 11px;
  color: var(--pbd-text-muted);
}

.form-footer {
  margin-top: 22px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
}

.footer-link {
  color: var(--pbd-brand);
  font-weight: 500;
}

.footer-note {
  color: var(--pbd-text-subtle);
}

@media (max-width: 768px) {
  .login-page {
    padding: 16px;
    align-items: flex-start;
    padding-top: 32px;
  }

  .login-shell {
    grid-template-columns: 1fr;
    min-height: auto;
    border-radius: var(--pbd-radius-lg);
  }

  .brand-panel {
    display: none;
  }

  .mobile-brand {
    display: flex;
  }

  .form-panel {
    padding: 28px 20px;
  }
}
</style>