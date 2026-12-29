const path = require('path')
const { defineConfig } = require('@vue/cli-service')

const backendOrigin = process.env.VUE_APP_BACKEND_ORIGIN || 'http://127.0.0.1:8000'
const isLocalDemoMode = process.env.VUE_APP_LOCAL_DEMO_MODE === 'true'
const demoRoutesFile = isLocalDemoMode
  ? path.resolve(__dirname, 'src/router/demoRoutes.enabled.js')
  : path.resolve(__dirname, 'src/router/demoRoutes.disabled.js')
const demoAccountsFile = isLocalDemoMode
  ? path.resolve(__dirname, 'src/utils/demoAccounts.enabled.js')
  : path.resolve(__dirname, 'src/utils/demoAccounts.disabled.js')

module.exports = defineConfig({
  transpileDependencies: true,
  configureWebpack: {
    resolve: {
      alias: {
        '@demo-routes': demoRoutesFile,
        '@demo-accounts': demoAccountsFile
      }
    }
  },
  devServer: {
    proxy: {
      '/api': {
        target: backendOrigin,
        changeOrigin: true
      },
      '/static': {
        target: backendOrigin,
        changeOrigin: true
      }
    }
  }
})
