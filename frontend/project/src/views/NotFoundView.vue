<template>
  <div class="not-found-page">
    <div class="not-found-card pbd-surface">
      <div class="code-text pbd-tabular">404</div>
      <h1>页面不存在或已迁移</h1>
      <p>你访问的地址可能已变更，或当前环境未启用该页面。</p>
      <div class="actions">
        <el-button type="primary" @click="router.push('/products')">返回商城首页</el-button>
        <el-button @click="router.back()">返回上一页</el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { useRouter } from 'vue-router'

const router = useRouter()
</script>

<style scoped>
.not-found-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: var(--pbd-bg);
}

.not-found-card {
  width: 100%;
  max-width: 440px;
  padding: 40px 28px;
  text-align: center;
}

.code-text {
  font-size: 52px;
  font-weight: 800;
  color: var(--pbd-brand);
  line-height: 1.1;
}

.not-found-card h1 {
  margin: 12px 0 0;
  font-size: 19px;
  font-weight: 700;
  color: var(--pbd-text);
}

.not-found-card p {
  margin: 8px 0 0;
  font-size: 13px;
  color: var(--pbd-text-muted);
}

.actions {
  margin-top: 24px;
  display: flex;
  justify-content: center;
  gap: 10px;
  flex-wrap: wrap;
}
</style>
