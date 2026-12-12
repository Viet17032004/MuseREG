<script setup>
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { ElMessage } from 'element-plus'
import { autoStart, autoPause, autoResume, autoStop, nordRotateNow } from '@/api/register'
import { useFormStore, proxyText } from '@/stores/form'
import { useProxyStore } from '@/stores/proxy'
import { useStatsStore } from '@/stores/stats'
import { useRuntimeStore } from '@/stores/runtime'
import LogPanel from '@/components/LogPanel.vue'
import StatusDot from '@/components/StatusDot.vue'

const router = useRouter()
const { form } = storeToRefs(useFormStore())
const proxyStore = useProxyStore()
const { count: proxyCount } = storeToRefs(proxyStore)
const { invites } = storeToRefs(useStatsStore())
const runtime = useRuntimeStore()
const { autoStatus } = storeToRefs(runtime)

const st = computed(() => autoStatus.value.state || 'stopped')
const canStart = computed(() => st.value === 'stopped')
const canPause = computed(() => st.value === 'running')
const canResume = computed(() => st.value === 'paused')
const canStop = computed(() => st.value !== 'stopped')

const stateLabel = computed(() => ({
  stopped: 'Chưa chạy', running: 'Đang chạy', paused: 'Đã tạm dừng',
}[st.value] || st.value))
const stateType = computed(() => ({
  stopped: 'info', running: 'success', paused: 'warning',
}[st.value] || 'info'))

const workers = computed(() => Array.isArray(autoStatus.value.workers) ? autoStatus.value.workers : [])
const nordInfo = computed(() => autoStatus.value.nordvpn || {})
const rotatingNord = ref(false)

async function rotateNordManual() {
  if (rotatingNord.value) return
  rotatingNord.value = true
  try {
    const cs = Array.isArray(form.value.autoNordCountries) && form.value.autoNordCountries.length
      ? form.value.autoNordCountries.join(',')
      : 'TW,HK,NZ'
    const res = await nordRotateNow(cs)
    ElMessage.success(`Đã đổi NordVPN sang ${res.node} (${res.ip} · ${res.cc})`)
  } catch (e) {
    ElMessage.error('Đổi node NordVPN thất bại: ' + e.message)
  } finally {
    rotatingNord.value = false
  }
}

async function start() {
  try {
    const cs = Array.isArray(form.value.autoNordCountries) && form.value.autoNordCountries.length
      ? form.value.autoNordCountries.join(',')
      : 'TW,HK,NZ'
    await autoStart({
      proxy: proxyText(form.value),
      proxy_pool: proxyStore.text,
      concurrency: parseInt(form.value.autoConcurrency, 10) || 5,
      max_per_ip: parseInt(form.value.autoMaxPerIp, 10) || 6,
      otp_timeout: parseInt(form.value.otpTimeout, 10) || 45,
      cool_down_seconds: parseFloat(form.value.autoCoolDown) || 0,
      target_count: parseInt(form.value.autoTargetCount, 10) || 0,
      lang: form.value.autoLang || 'en-US',
      impersonate: form.value.impersonate || 'chrome142',
      send_caa: !!form.value.autoSendCaa,
      send_falco: !!form.value.autoSendFalco,
      resolve_ip: !!form.value.autoResolveIp,
      redeem_mode: form.value.autoRedeemMode || 'pool',
      auto_pool_own_code: !!form.value.autoPoolOwnCodeBatch,
      stop_on_reject: !!form.value.autoStopOnReject,
      nordvpn_rotate: !!form.value.autoNordRotate,
      nordvpn_countries: cs,
    })
    ElMessage.success('Đã khởi chạy lô đăng ký tự động Muse')
  } catch (e) { ElMessage.error('Khởi chạy thất bại: ' + e.message) }
}

async function call(fn, name) {
  try {
    await fn()
    if (name === 'Tiếp tục') runtime.dismissBanner()
    ElMessage.success(name + ' thành công')
  } catch (e) { ElMessage.error(name + ' thất bại: ' + e.message) }
}
</script>

<template>
  <div class="page">
    <el-card shadow="never" style="margin-bottom: 16px">
      <template #header><span class="section-title" style="margin: 0">Đăng ký hàng loạt tự động & Nhân bản mã mời</span></template>

      <el-space wrap :size="16" style="margin-bottom: 14px">
        <el-form-item label="Worker song song" style="margin: 0">
          <el-input-number v-model="form.autoConcurrency" :min="1" :max="20" />
        </el-form-item>
        <el-form-item label="Giới hạn mỗi IP (max_per_ip)" style="margin: 0">
          <el-input-number v-model="form.autoMaxPerIp" :min="1" :max="200" />
        </el-form-item>
        <el-form-item label="Mục tiêu thành công (0=Không giới hạn)" style="margin: 0">
          <el-input-number v-model="form.autoTargetCount" :min="0" :max="100000" />
        </el-form-item>
        <el-form-item label="Timeout OTP (giây)" style="margin: 0">
          <el-input-number v-model="form.otpTimeout" :min="15" :max="300" />
        </el-form-item>
        <el-form-item label="Nghỉ giữa lượt (giây)" style="margin: 0">
          <el-input-number v-model="form.autoCoolDown" :min="0" :max="120" />
        </el-form-item>
        <el-form-item label="Ngôn ngữ (Accept-Language)" style="margin: 0">
          <el-select v-model="form.autoLang" style="width: 155px">
            <el-option label="en-US (TW / HK)" value="en-US" />
            <el-option label="ja (Nhật Bản)" value="ja" />
          </el-select>
        </el-form-item>
      </el-space>

      <el-form-item label="Chiến lược mã mời & nhân bản" style="margin-bottom: 12px">
        <div style="display: flex; align-items: center; gap: 16px; flex-wrap: wrap">
          <el-radio-group v-model="form.autoRedeemMode">
            <el-radio value="pool">Tự động đổi từ kho mã mời (Còn {{ invites.remaining_uses }} lượt)</el-radio>
            <el-radio value="none">Chỉ đăng ký & kích hoạt (không đổi mã)</el-radio>
          </el-radio-group>
          <el-checkbox v-if="form.autoRedeemMode === 'pool'" v-model="form.autoPoolOwnCodeBatch">
            Tự động nạp mã mời riêng của TK mới vào kho để nhân bản
          </el-checkbox>
          <el-button size="small" @click="router.push('/invites')">Quản lý kho mã mời</el-button>
        </div>
      </el-form-item>

      <el-form-item label="Bảo vệ điều phối & Tùy chọn giao thức" style="margin-bottom: 12px">
        <el-space wrap :size="18">
          <el-checkbox v-model="form.autoStopOnReject">
            Tự tạm dừng bảo vệ (tự dừng khi gặp waitlist vùng / server từ chối / lỗi sau khi gửi OTP để tránh mất tài khoản)
          </el-checkbox>
          <el-checkbox v-model="form.autoResolveIp">Kiểm tra IP đầu ra (ipify)</el-checkbox>
          <el-checkbox v-model="form.autoSendCaa">Gửi telemetry phễu CAA</el-checkbox>
          <el-checkbox v-model="form.autoSendFalco">Gửi sự kiện tương tác Falco</el-checkbox>
        </el-space>
        <div class="hint" style="width: 100%; margin-top: 4px">
          Đồng bộ logic điều phối <code>muse-protocol</code>: mỗi Worker giữ độc quyền 1 sticky proxy, đạt <code>max_per_ip</code> sẽ tự xoay proxy khác; lỗi mạng trước khi gửi OTP tự đổi proxy thử lại tối đa 3 lần mà không tốn email mới.
        </div>
      </el-form-item>

      <el-form-item label="Tự xoay NordVPN (Split Tunneling)" style="margin-bottom: 12px">
        <div style="display: flex; align-items: center; gap: 14px; flex-wrap: wrap">
          <el-switch
            v-model="form.autoNordRotate"
            active-text="Bật tự xoay node NordVPN"
            inactive-text="Dùng Proxy kho / đơn lẻ"
          />
          <el-checkbox-group v-if="form.autoNordRotate" v-model="form.autoNordCountries" :min="1">
            <el-checkbox value="TW">Taiwan (TW · 39 node)</el-checkbox>
            <el-checkbox value="HK">Hong Kong (HK · 32 node)</el-checkbox>
            <el-checkbox value="NZ">New Zealand (NZ · 31 node)</el-checkbox>
          </el-checkbox-group>
          <el-button
            v-if="form.autoNordRotate"
            size="small"
            :disabled="!canStart"
            :loading="rotatingNord"
            @click="rotateNordManual"
          >
            Đổi node ngay
          </el-button>
        </div>
        <div v-if="form.autoNordRotate" class="hint" style="width: 100%; margin-top: 4px">
          Đạt <code>max_per_ip</code> nick thành công (hoặc node dính <code>403</code>/<code>waitlist</code>), hệ thống tự chờ các luồng đang chạy dở xong rồi gọi <code>NordVPN.exe</code> xoay sang node sạch kế tiếp.
          <span v-if="nordInfo.enabled">
            · Hiện tại: <b>{{ nordInfo.node || '...' }}</b>
            <span v-if="nordInfo.ip"> ({{ nordInfo.ip }} · {{ nordInfo.cc }})</span>
            · {{ nordInfo.node_ok || 0 }}/{{ autoStatus.max_per_ip || form.autoMaxPerIp }} nick
          </span>
        </div>
      </el-form-item>

      <el-form-item v-if="!form.autoNordRotate" label="Trạng thái kho Proxy" style="margin-bottom: 12px">
        <div style="display: flex; align-items: center; gap: 12px; flex-wrap: wrap">
          <el-tag :type="proxyCount ? 'success' : 'warning'" effect="light">
            {{ proxyCount ? `Kho Proxy đã cấu hình ${proxyCount} dòng` : 'Kho Proxy đang trống' }}
          </el-tag>
          <span class="hint">
            {{ proxyCount ? 'Worker tự nhận sticky proxy và xoay vòng theo max_per_ip' : 'Sẽ dùng proxy đơn lẻ cấu hình ở trang «Đăng ký lẻ»' }}
          </span>
          <el-button size="small" @click="router.push('/proxy')">Quản lý kho Proxy</el-button>
        </div>
      </el-form-item>

      <el-space wrap style="margin-top: 6px">
        <el-button type="primary" :disabled="!canStart" @click="start">Bắt đầu chạy lô</el-button>
        <el-button :disabled="!canPause" @click="call(autoPause, 'Tạm dừng')">Tạm dừng</el-button>
        <el-button type="success" plain :disabled="!canResume" @click="call(autoResume, 'Tiếp tục')">Tiếp tục chạy</el-button>
        <el-button type="danger" :disabled="!canStop" @click="call(autoStop, 'Dừng')">Dừng hẳn</el-button>
      </el-space>

      <el-descriptions :column="6" border size="small" style="margin-top: 16px">
        <el-descriptions-item label="Trạng thái"><StatusDot :type="stateType" :text="stateLabel" /></el-descriptions-item>
        <el-descriptions-item label="Thành công">
          <b style="color: var(--el-color-success)">{{ autoStatus.registered_ok || 0 }}</b>
          <span v-if="autoStatus.target_count"> / {{ autoStatus.target_count }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="Giới hạn vùng">
          <b style="color: var(--el-color-warning)">{{ autoStatus.registered_waitlist || 0 }}</b>
        </el-descriptions-item>
        <el-descriptions-item label="Thất bại">
          <b style="color: var(--el-color-danger)">{{ autoStatus.registered_fail || 0 }}</b>
        </el-descriptions-item>
        <el-descriptions-item label="Số lần đổi IP">{{ autoStatus.ip_switches || 0 }}</el-descriptions-item>
        <el-descriptions-item label="Luồng">{{ autoStatus.concurrency || 1 }}</el-descriptions-item>
      </el-descriptions>

      <div v-if="workers.length" style="margin-top: 12px">
        <el-tag v-for="w in workers" :key="w.id" type="primary" effect="plain" style="margin: 0 6px 6px 0">
          W{{ w.id }} · {{ w.email }} · {{ w.proxy }} ({{ w.uses }}/{{ autoStatus.max_per_ip || form.autoMaxPerIp }})
        </el-tag>
      </div>
      <p v-if="autoStatus.last_message" class="hint" style="margin-top: 8px">{{ autoStatus.last_message }}</p>
    </el-card>

    <el-card shadow="never">
      <LogPanel />
    </el-card>
  </div>
</template>
