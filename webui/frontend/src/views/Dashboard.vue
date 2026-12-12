<script setup>
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import { useRouter } from 'vue-router'
import { useStatsStore } from '@/stores/stats'
import { useRuntimeStore } from '@/stores/runtime'
import StatusDot from '@/components/StatusDot.vue'

const router = useRouter()
const { stats, invites, registered } = storeToRefs(useStatsStore())
const { autoStatus } = storeToRefs(useRuntimeStore())

const cards = computed(() => [
  { label: 'Kho Email sẵn sàng', value: stats.value.available, color: '#4caf50', icon: 'Message', to: '/pool' },
  { label: 'Kho Muse (Tổng)', value: registered.value.total, color: 'var(--brand)', icon: 'CircleCheck', to: '/registered' },
  { label: 'Nick 10/10 (Live)', value: registered.value.live_10 ?? registered.value.activated, color: '#4caf50', icon: 'Select', to: '/registered' },
  { label: 'Nick 7/10 (Chờ XM)', value: registered.value.unactivated_7 ?? 0, color: '#ff9800', icon: 'Warning', to: '/registered' },
  { label: 'Mã mời thu được', value: registered.value.own_codes, color: '#9c27b0', icon: 'Ticket', to: '/registered' },
  { label: 'Lượt đổi còn lại', value: invites.value.remaining_uses, color: '#00acc1', icon: 'Present', to: '/invites' },
])

const autoStateLabel = computed(() => ({
  stopped: 'Chưa chạy', running: 'Đang chạy', paused: 'Đã tạm dừng',
}[autoStatus.value.state] || autoStatus.value.state))
const autoStateType = computed(() => ({
  stopped: 'info', running: 'success', paused: 'warning',
}[autoStatus.value.state] || 'info'))
</script>

<template>
  <div class="page">
    <el-row :gutter="16">
      <el-col v-for="c in cards" :key="c.label" :xs="12" :sm="8" :md="4" style="margin-bottom: 16px">
        <el-card class="stat-card" shadow="hover" style="cursor: pointer" @click="router.push(c.to)">
          <div style="display: flex; align-items: center; justify-content: space-between">
            <div>
              <div class="stat-value" :style="{ color: c.color }">{{ c.value }}</div>
              <div class="stat-label">{{ c.label }}</div>
            </div>
            <el-icon :size="28" :style="{ color: c.color, opacity: 0.55 }"><component :is="c.icon" /></el-icon>
          </div>
        </el-card>
      </el-col>
    </el-row>

    <el-row :gutter="16">
      <el-col :md="12" style="margin-bottom: 16px">
        <el-card shadow="never">
          <template #header><span class="section-title" style="margin: 0">Trạng thái chạy tự động hàng loạt</span></template>
          <el-descriptions :column="3" border size="small">
            <el-descriptions-item label="Trạng thái"><StatusDot :type="autoStateType" :text="autoStateLabel" /></el-descriptions-item>
            <el-descriptions-item label="Worker song song">{{ autoStatus.concurrency || 1 }}</el-descriptions-item>
            <el-descriptions-item label="Số lần đổi IP">{{ autoStatus.ip_switches || 0 }}</el-descriptions-item>
            <el-descriptions-item label="Thành công">
              <b style="color: var(--el-color-success)">{{ autoStatus.registered_ok || 0 }}</b>
            </el-descriptions-item>
            <el-descriptions-item label="Giới hạn vùng">
              <b style="color: var(--el-color-warning)">{{ autoStatus.registered_waitlist || 0 }}</b>
            </el-descriptions-item>
            <el-descriptions-item label="Thất bại">
              <b style="color: var(--el-color-danger)">{{ autoStatus.registered_fail || 0 }}</b>
            </el-descriptions-item>
          </el-descriptions>
          <div style="margin-top: 12px; display: flex; gap: 8px; flex-wrap: wrap">
            <el-button type="primary" @click="router.push('/auto')">Đến trang Chạy hàng loạt</el-button>
            <el-button @click="router.push('/register')">Chạy thử đăng ký lẻ</el-button>
          </div>
        </el-card>
      </el-col>

      <el-col :md="12" style="margin-bottom: 16px">
        <el-card shadow="never">
          <template #header><span class="section-title" style="margin: 0">Thao tác nhanh & Quản lý</span></template>
          <el-space wrap>
            <el-button type="success" plain @click="router.push('/import')"><el-icon><Upload /></el-icon>Nhập / Đồng bộ Email 4173</el-button>
            <el-button type="primary" plain @click="router.push('/invites')"><el-icon><Ticket /></el-icon>Quản lý kho mã mời</el-button>
            <el-button type="success" @click="router.push('/cross-invite')"><el-icon><Share /></el-icon>Buff chéo toàn bộ (2B/nick)</el-button>
            <el-button @click="router.push('/registered')"><el-icon><CircleCheck /></el-icon>Mở Kho Muse (10/10 · 7/10)</el-button>
          </el-space>
          <div class="hint" style="margin-top: 14px; line-height: 1.7">
            <b>Chuỗi giao thức đầy đủ</b>: <code>GET /</code> → <code>restart</code> → <code>send-otp</code> → <code>confirm-otp</code> → <code>register-completion</code> → <code>auth.meta.com/hatch/session/bootstrap</code> (kiểm tra vùng &amp; điều khoản động) → <code>accept-tos</code> → <code>vm/wake</code> → <code>redeem</code> → trích xuất mã mời riêng và tự động nạp lại vào kho.
          </div>
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>
