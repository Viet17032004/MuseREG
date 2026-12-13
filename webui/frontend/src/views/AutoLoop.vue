<script setup>
import { computed, onActivated, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  autoStart, autoPause, autoResume, autoStop,
  nordRotateNow, piaDisconnect, nordStats, nordResetBad, nordClearStats,
} from '@/api/register'
import { fmtTime } from '@/api/request'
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

// ── Thống kê IP, lịch sử đổi Node & Sổ đen 6h ──
const statsTab = ref('bad_ips')
const ipStatsLoading = ref(false)
const ipStats = ref({
  top_bad_ips: [],
  nord_history: [],
  country_summary: [],
  blacklist: [],
})

function fmtTtl(sec) {
  const s = Math.max(0, Number(sec) || 0)
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  return h > 0 ? `${h}g ${m}p` : `${m}p`
}

async function loadIpStats() {
  ipStatsLoading.value = true
  try {
    const r = await nordStats(100)
    ipStats.value = {
      top_bad_ips: r.top_bad_ips || [],
      nord_history: r.nord_history || [],
      country_summary: r.country_summary || [],
      blacklist: r.blacklist || [],
    }
  } catch (_) {}
  finally {
    ipStatsLoading.value = false
  }
}

async function onResetBlacklist() {
  try {
    await nordResetBad()
    ElMessage.success('Đã mở khóa toàn bộ IP/Node đang nghỉ 6h')
    await loadIpStats()
  } catch (e) {
    ElMessage.error(e.message)
  }
}

async function onClearIpHistory() {
  try {
    await ElMessageBox.confirm(
      'Xóa lịch sử đổi node & thống kê lỗi tạm thời? (Kho Muse tài khoản vẫn giữ nguyên)',
      'Xác nhận',
      { type: 'warning', confirmButtonText: 'Xóa', cancelButtonText: 'Hủy' },
    )
    await nordClearStats()
    ElMessage.success('Đã dọn lịch sử đổi node & thống kê IP')
    await loadIpStats()
  } catch (_) {}
}

onMounted(() => loadIpStats())
onActivated(() => loadIpStats())
watch(
  () => [autoStatus.value.ip_switches, autoStatus.value.registered_ok, autoStatus.value.registered_fail, autoStatus.value.registered_waitlist],
  () => { loadIpStats() },
)

const PIA_REGION_OPTS = [
  { slug: 'taiwan', label: 'Taiwan (TW)' },
  { slug: 'tw-streaming-optimized', label: 'TW Streaming (TW)' },
  { slug: 'hong-kong', label: 'Hong Kong' },
  { slug: 'jp-tokyo', label: 'Japan Tokyo (JP)' },
  { slug: 'jp-streaming-optimized', label: 'JP Streaming (JP)' },
  { slug: 'singapore', label: 'Singapore (SG)' },
  { slug: 'sg-streaming-optimized', label: 'SG Streaming (SG)' },
  { slug: 'new-zealand', label: 'New Zealand (NZ)' },
  { slug: 'au-sydney', label: 'Australia Sydney (AU)' },
]
const disconnectingPia = ref(false)

function piaRegionsStr() {
  const arr = form.value.autoPiaRegions
  return Array.isArray(arr) && arr.length ? arr.join(',') : 'taiwan,tw-streaming-optimized'
}

async function rotateNordManual() {
  if (rotatingNord.value) return
  rotatingNord.value = true
  const prov = form.value.autoVpnProvider || 'nordvpn'
  try {
    const cs = Array.isArray(form.value.autoNordCountries) && form.value.autoNordCountries.length
      ? form.value.autoNordCountries.join(',')
      : 'TW,HK,NZ'
    const res = await nordRotateNow({
      provider: prov,
      countries: cs,
      pia_regions: piaRegionsStr(),
    })
    ElMessage.success(`Đã đổi ${prov === 'pia' ? 'PIA' : 'NordVPN'} sang ${res.node} (${res.ip} · ${res.cc})`)
  } catch (e) {
    ElMessage.error(`Đổi ${prov === 'pia' ? 'PIA' : 'NordVPN'} thất bại: ` + e.message)
  } finally {
    rotatingNord.value = false
  }
}

async function disconnectPiaManual() {
  if (disconnectingPia.value) return
  disconnectingPia.value = true
  try {
    const res = await piaDisconnect()
    const ip = res?.exit?.ip || '?'
    const cc = res?.exit?.cc || '?'
    ElMessage.success(`Đã ngắt PIA (IP hiện tại: ${ip} · ${cc})`)
  } catch (e) {
    ElMessage.error('Ngắt PIA thất bại: ' + e.message)
  } finally {
    disconnectingPia.value = false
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
      vpn_provider: form.value.autoVpnProvider || 'nordvpn',
      nordvpn_countries: cs,
      pia_regions: piaRegionsStr(),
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
        <el-form-item label="Vân tay trình duyệt" style="margin: 0">
          <el-select v-model="form.impersonate" style="width: 175px">
            <el-option label="auto (Xoay 142–152)" value="auto" />
            <el-option label="chrome152 (Win)" value="chrome152" />
            <el-option label="chrome152_macos" value="chrome152_macos" />
            <el-option label="chrome151 (Win)" value="chrome151" />
            <el-option label="chrome146 (Mac)" value="chrome146" />
            <el-option label="chrome142 (Mac)" value="chrome142" />
            <el-option label="chrome136 (Mac)" value="chrome136" />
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

      <el-form-item label="Tự xoay VPN (PIA / NordVPN)" style="margin-bottom: 12px">
        <div style="display: flex; align-items: center; gap: 14px; flex-wrap: wrap">
          <el-switch
            v-model="form.autoNordRotate"
            active-text="Bật tự xoay VPN"
            inactive-text="Dùng Proxy kho / đơn lẻ"
          />
          <el-radio-group v-if="form.autoNordRotate" v-model="form.autoVpnProvider" size="small">
            <el-radio-button value="pia">PIA VPN (piactl)</el-radio-button>
            <el-radio-button value="nordvpn">NordVPN (Split)</el-radio-button>
          </el-radio-group>
          <el-checkbox-group
            v-if="form.autoNordRotate && (form.autoVpnProvider || 'nordvpn') === 'nordvpn'"
            v-model="form.autoNordCountries"
            :min="1"
          >
            <el-checkbox value="TW">Taiwan (TW · 39 node)</el-checkbox>
            <el-checkbox value="HK">Hong Kong (HK · 32 node)</el-checkbox>
            <el-checkbox value="NZ">New Zealand (NZ · 31 node)</el-checkbox>
          </el-checkbox-group>
          <el-checkbox-group
            v-if="form.autoNordRotate && form.autoVpnProvider === 'pia'"
            v-model="form.autoPiaRegions"
            :min="1"
          >
            <el-checkbox v-for="r in PIA_REGION_OPTS" :key="r.slug" :value="r.slug">{{ r.label }}</el-checkbox>
          </el-checkbox-group>
          <el-button
            v-if="form.autoNordRotate"
            size="small"
            :disabled="!canStart"
            :loading="rotatingNord"
            @click="rotateNordManual"
          >
            {{ form.autoVpnProvider === 'pia' ? 'Đổi IP PIA ngay' : 'Đổi node ngay' }}
          </el-button>
          <el-button
            v-if="form.autoNordRotate && form.autoVpnProvider === 'pia'"
            size="small"
            type="warning"
            plain
            :disabled="!canStart"
            :loading="disconnectingPia"
            @click="disconnectPiaManual"
          >
            Ngắt PIA
          </el-button>
        </div>
        <div v-if="form.autoNordRotate" class="hint" style="width: 100%; margin-top: 4px">
          Đạt <code>max_per_ip</code> nick thành công (hoặc IP dính <code>403</code>/<code>checkpoint</code>/<code>waitlist</code>), hệ thống tự chờ các luồng đang chạy dở xong rồi gọi
          <code>{{ form.autoVpnProvider === 'pia' ? 'piactl.exe' : 'NordVPN.exe' }}</code> xoay sang IP sạch kế tiếp.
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

    <el-card shadow="never" style="margin-bottom: 16px">
      <template #header>
        <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px">
          <span class="section-title" style="margin: 0">Thống kê IP &amp; Lịch sử đổi Node NordVPN</span>
          <el-space wrap>
            <el-button size="small" :loading="ipStatsLoading" @click="loadIpStats">
              <el-icon><Refresh /></el-icon>Làm mới
            </el-button>
            <el-button size="small" type="warning" plain :disabled="!ipStats.blacklist.length" @click="onResetBlacklist">
              Mở khóa sổ đen 6h ({{ ipStats.blacklist.length }})
            </el-button>
            <el-button size="small" type="danger" plain @click="onClearIpHistory">
              Xóa lịch sử
            </el-button>
          </el-space>
        </div>
      </template>

      <el-tabs v-model="statsTab">
        <el-tab-pane :label="`Top IP hay lỗi (${ipStats.top_bad_ips.length})`" name="bad_ips">
          <el-table :data="ipStats.top_bad_ips" size="small" stripe max-height="320">
            <el-table-column prop="ip" label="IP đầu ra" width="145" class-name="mono" />
            <el-table-column label="Nước / Node" width="165" show-overflow-tooltip>
              <template #default="{ row }">
                <el-tag v-if="row.cc" size="small" type="info" style="margin-right: 4px">{{ row.cc }}</el-tag>
                <span>{{ row.node || '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="Không tạo được" width="120" align="center" sortable prop="fail">
              <template #default="{ row }">
                <b style="color: var(--el-color-danger)">{{ row.fail }}</b>
              </template>
            </el-table-column>
            <el-table-column label="Waitlist" width="90" align="center" sortable prop="waitlist">
              <template #default="{ row }">
                <b style="color: var(--el-color-warning)">{{ row.waitlist }}</b>
              </template>
            </el-table-column>
            <el-table-column label="Thành công" width="105" align="center" sortable prop="ok">
              <template #default="{ row }">
                <b style="color: var(--el-color-success)">{{ row.ok }}</b>
              </template>
            </el-table-column>
            <el-table-column label="Sổ đen 6h" width="125" align="center">
              <template #default="{ row }">
                <el-tag v-if="row.is_blacklisted" size="small" type="danger">Nghỉ {{ fmtTtl(row.ttl_remaining_s) }}</el-tag>
                <el-tag v-else size="small" type="success" effect="plain">Sẵn sàng</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="last_error" label="Lỗi gần nhất" min-width="220" show-overflow-tooltip>
              <template #default="{ row }">
                <span class="hint">{{ row.last_error || '—' }}</span>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <el-tab-pane :label="`Lịch sử đổi Node (${ipStats.nord_history.length})`" name="history">
          <el-table :data="ipStats.nord_history" size="small" stripe max-height="320">
            <el-table-column label="Thời gian" width="150">
              <template #default="{ row }">{{ fmtTime(row.started_at) }}</template>
            </el-table-column>
            <el-table-column label="Nước" width="75" align="center">
              <template #default="{ row }">
                <el-tag size="small" type="primary">{{ row.cc || '?' }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="node" label="Node" width="155" show-overflow-tooltip />
            <el-table-column prop="ip" label="IP thoát" width="140" class-name="mono" />
            <el-table-column label="Kết quả" width="150" align="center">
              <template #default="{ row }">
                <span style="color: var(--el-color-success)">{{ row.ok_count }} OK</span> ·
                <span style="color: var(--el-color-warning)">{{ row.waitlist_count }} WL</span> ·
                <span style="color: var(--el-color-danger)">{{ row.fail_count }} Lỗi</span>
              </template>
            </el-table-column>
            <el-table-column prop="reason" label="Lý do chuyển" min-width="220" show-overflow-tooltip />
          </el-table>
        </el-tab-pane>

        <el-tab-pane :label="`Theo Quốc gia (${ipStats.country_summary.length})`" name="countries">
          <el-table :data="ipStats.country_summary" size="small" stripe max-height="320">
            <el-table-column label="Quốc gia" width="110" align="center">
              <template #default="{ row }">
                <el-tag size="small" type="primary">{{ row.cc }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="switches" label="Số lần đổi qua" width="130" align="center" />
            <el-table-column prop="nodes_used" label="Số Node khác nhau" width="145" align="center" />
            <el-table-column prop="ok" label="Thành công" width="110" align="center">
              <template #default="{ row }"><b style="color: var(--el-color-success)">{{ row.ok }}</b></template>
            </el-table-column>
            <el-table-column prop="waitlist" label="Waitlist" width="100" align="center">
              <template #default="{ row }"><b style="color: var(--el-color-warning)">{{ row.waitlist }}</b></template>
            </el-table-column>
            <el-table-column prop="fail" label="Thất bại" width="100" align="center">
              <template #default="{ row }"><b style="color: var(--el-color-danger)">{{ row.fail }}</b></template>
            </el-table-column>
            <el-table-column label="Lần gần nhất" min-width="155">
              <template #default="{ row }">{{ fmtTime(row.last_used_at) }}</template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <el-tab-pane :label="`Đang nghỉ 6h (${ipStats.blacklist.length})`" name="blacklist">
          <el-table :data="ipStats.blacklist" size="small" stripe max-height="320">
            <el-table-column label="Loại" width="100" align="center">
              <template #default="{ row }">
                <el-tag size="small" :type="row.kind === 'ip' ? 'danger' : 'warning'">
                  {{ row.kind === 'ip' ? 'IP' : 'Node' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="value" label="IP / Tên Node" min-width="200" class-name="mono" />
            <el-table-column label="Nghỉ còn lại" width="140" align="center">
              <template #default="{ row }">{{ fmtTtl(row.ttl_remaining_s) }}</template>
            </el-table-column>
            <el-table-column label="Mở lại lúc" min-width="160">
              <template #default="{ row }">{{ fmtTime(row.expires_at) }}</template>
            </el-table-column>
          </el-table>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <el-card shadow="never">
      <LogPanel />
    </el-card>
  </div>
</template>
