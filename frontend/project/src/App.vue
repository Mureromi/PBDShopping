<template>
  <div id="pbd-app">
    <router-view />
    <RouteErrorBanner />
  </div>
</template>

<script setup>
import RouteErrorBanner from '@/components/common/RouteErrorBanner.vue'
</script>