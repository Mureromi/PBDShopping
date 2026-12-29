// 仅在显式开启 VUE_APP_LOCAL_DEMO_MODE=true 时通过 webpack alias 挂载，
// 保证生产默认构建不包含演示专用页面与模拟支付入口。
export const demoRoutes = [
  {
    path: '/assistant',
    component: () => import('@/layouts/MallLayout.vue'),
    children: [
      {
        path: '',
        name: 'AiAssistant',
        component: () => import('@/views/Buyer/AiAssistantView.vue'),
        meta: { isDemo: true, title: 'AI 智能导购' }
      }
    ]
  },
  // 兼容既有 M5.3 /demo/* 入口与 start.sh 打印地址，保留查询参数
  {
    path: '/demo',
    redirect: to => ({ path: '/products', query: to.query })
  },
  {
    path: '/demo/products',
    redirect: to => ({ path: '/products', query: to.query })
  },
  {
    path: '/demo/product/:id',
    redirect: to => ({ path: `/product/${to.params.id}`, query: to.query })
  },
  {
    path: '/demo/assistant',
    redirect: to => ({ path: '/assistant', query: to.query })
  },
  {
    path: '/demo/cart',
    redirect: to => ({ path: '/cart', query: to.query })
  },
  {
    path: '/demo/checkout',
    redirect: to => ({ path: '/checkout', query: to.query })
  },
  {
    path: '/demo/orders',
    redirect: to => ({ path: '/orders', query: to.query })
  }
]
