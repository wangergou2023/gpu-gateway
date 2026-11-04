import { createRouter, createWebHashHistory } from 'vue-router'

export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    {
      path: '/',
      name: 'dashboard',
      component: () => import('@/views/DashboardView.vue'),
      meta: { title: '总览', sub: 'GPU 独占调度 · 当前状态' },
    },
    {
      path: '/services',
      name: 'services',
      component: () => import('@/views/ServicesView.vue'),
      meta: { title: '服务配置', sub: '后端地址、转发端口与释放指令' },
    },
    {
      path: '/settings',
      name: 'settings',
      component: () => import('@/views/SettingsView.vue'),
      meta: { title: '全局设置', sub: '显存、租约与管理界面' },
    },
    {
      path: '/logs',
      name: 'logs',
      component: () => import('@/views/LogsView.vue'),
      meta: { title: '事件日志', sub: '切换、释放与请求记录' },
    },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})
