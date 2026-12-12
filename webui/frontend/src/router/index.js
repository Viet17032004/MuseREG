import { createRouter, createWebHashHistory } from 'vue-router'
import NProgress from 'nprogress'

NProgress.configure({ showSpinner: false, trickleSpeed: 120, minimum: 0.15 })

const routes = [
  {
    path: '/',
    name: 'dashboard',
    component: () => import('@/views/Dashboard.vue'),
    meta: { title: 'Tổng quan', icon: 'Odometer', group: 'Tổng quan' },
  },
  {
    path: '/import',
    name: 'import',
    component: () => import('@/views/Import.vue'),
    meta: { title: 'Nhập Email', icon: 'Upload', group: 'Đăng ký' },
  },
  {
    path: '/invites',
    name: 'invites',
    component: () => import('@/views/InvitePool.vue'),
    meta: { title: 'Kho mã mời', icon: 'Ticket', group: 'Đăng ký' },
  },
  {
    path: '/register',
    name: 'register',
    component: () => import('@/views/Register.vue'),
    meta: { title: 'Đăng ký lẻ', icon: 'VideoPlay', group: 'Đăng ký' },
  },
  {
    path: '/auto',
    name: 'auto',
    component: () => import('@/views/AutoLoop.vue'),
    meta: { title: 'Chạy hàng loạt', icon: 'MagicStick', group: 'Đăng ký' },
  },
  {
    path: '/cross-invite',
    name: 'cross_invite',
    component: () => import('@/views/CrossInvite.vue'),
    meta: { title: 'Buff mã mời & Token', icon: 'Share', group: 'Đăng ký' },
  },
  {
    path: '/proxy',
    name: 'proxy',
    component: () => import('@/views/ProxyPool.vue'),
    meta: { title: 'Kho Proxy', icon: 'Connection', group: 'Đăng ký' },
  },
  {
    path: '/pool',
    name: 'pool',
    component: () => import('@/views/Pool.vue'),
    meta: { title: 'Danh sách Email', icon: 'Files', group: 'Dữ liệu' },
  },
  {
    path: '/registered',
    name: 'registered',
    component: () => import('@/views/Registered.vue'),
    meta: { title: 'Kho Muse', icon: 'CircleCheck', group: 'Dữ liệu' },
  },
  {
    path: '/runs',
    name: 'runs',
    component: () => import('@/views/Runs.vue'),
    meta: { title: 'Lịch sử chạy', icon: 'Document', group: 'Dữ liệu' },
  },
  {
    path: '/settings/mail',
    name: 'mail',
    component: () => import('@/views/MailConfig.vue'),
    meta: { title: 'Cấu hình Email', icon: 'Message', group: 'Cài đặt' },
  },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
})

router.beforeEach((to, from, next) => {
  NProgress.start()
  if (to.meta?.title) document.title = `${to.meta.title} · MuseReg`
  next()
})
router.afterEach(() => {
  NProgress.done()
})

export default router
