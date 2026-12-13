<script setup>
import { computed, onActivated, onBeforeUnmount, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { ElMessage } from 'element-plus'
import {
  listRegistered,
  crossInviteInspect,
  crossInviteStart,
  crossInviteStop,
  crossInviteStatus,
} from '@/api/register'
import { createSSE, copyText } from '@/api/request'
import { useFormStore, proxyText } from '@/stores/form'
import { useProxyStore } from '@/stores/proxy'
import { useStatsStore } from '@/stores/stats'
import StatusDot from '@/components/StatusDot.vue'

const route = useRoute()
const router = useRouter()
const { form } = storeToRefs(useFormStore())
const proxyStore = useProxyStore()
const { list: proxyList } = storeToRefs(proxyStore)
const statsStore = useStatsStore()
const { invites } = storeToRefs(statsStore)

const mode = ref('ring') // ring | target | pool
const dbAccounts = ref([])
const loadingDb = ref(false)
const selectedDbEmails = ref([])
const externalText = ref('')
const seedCode = ref('')
const targetCodesText = ref('')
const targetDbEmails = ref([])
const targetExternalText = ref('')

const useProxyPool = ref(proxyList.value.length > 0)
const nordRotate = ref(true)
const nordMaxPerIp = ref(40)
const crossConcurrency = ref(8)
const delaySeconds = ref(1.0)
const autoPoolOwnCode = ref(true)
const saveExternal = ref(true)
const createMissingCode = ref(true)

const inspecting = ref(false)
const inspectRows = ref([])

const runningState = ref({
  state: 'stopped',
  mode: 'ring',
  total: 0,
  done: 0,
  redeemed: 0,
  skipped: 0,
  failed: 0,
  harvested_codes: [],
  results: [],
  logs: [],
  last_message: '',
})

let sse = null

const isRunning = computed(() => runningState.value.state === 'running')
const progressPct = computed(() => {
  const t = runningState.value.total || 0
  if (!t) return 0
  return Math.min(100, Math.round(((runningState.value.done || 0) / t) * 100))
})

const dbEligibleAccounts = computed(() =>
  dbAccounts.value.filter(
    (a) =>
      ['activated', 'registered_pending_redemption', 'redeemed'].includes(a.status) &&
      ((a.st_len || 0) > 0 || (a.at_len || 0) > 0),
  ),
)

const dbUnredeemedAccounts = computed(() =>
  dbEligibleAccounts.value.filter(
    (a) => a.status !== 'redeemed' && !a.invite_info?.has_redeemed_invite_code,
  ),
)

const harvestedText = computed(() => (runningState.value.harvested_codes || []).join('\n'))

function countExternalLines(txt) {
  return (txt || '')
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l && !l.startsWith('#')).length
}

const totalParticipants = computed(
  () => selectedDbEmails.value.length + countExternalLines(externalText.value),
)

async function loadDbAccounts() {
  loadingDb.value = true
  try {
    const r = await listRegistered({ limit: 2000, offset: 0, filter: 'live_10' })
    dbAccounts.value = r.items || []
  } catch (e) {
    ElMessage.error('Tải danh sách tài khoản thất bại: ' + e.message)
  } finally {
    loadingDb.value = false
  }
}

function selectAllEligible() {
  selectedDbEmails.value = dbEligibleAccounts.value.map((a) => a.email)
}

function selectUnredeemed() {
  const skip = new Set(mode.value === 'target' ? targetDbEmails.value : [])
  selectedDbEmails.value = dbUnredeemedAccounts.value
    .filter((a) => !skip.has(a.email))
    .map((a) => a.email)
}

function pickUnredeemed(n, targetMode) {
  if (targetMode) mode.value = targetMode
  const skip = new Set(mode.value === 'target' ? targetDbEmails.value : [])
  const pool = dbUnredeemedAccounts.value.filter((a) => !skip.has(a.email))
  if (!pool.length) {
    ElMessage.warning('Không còn nick 10/10 chưa đổi mã trong Kho Muse')
    return
  }
  selectedDbEmails.value = pool.slice(0, n).map((a) => a.email)
  ElMessage.success(`Đã chọn ${selectedDbEmails.value.length} nick 10/10 chưa đổi mã`)
}

function selectWithOwnCode() {
  selectedDbEmails.value = dbEligibleAccounts.value
    .filter((a) => !!a.own_code)
    .map((a) => a.email)
}

function clearSelection() {
  selectedDbEmails.value = []
}

function resolveProxyParams() {
  if (useProxyPool.value && proxyList.value.length > 0) {
    return { proxy: '', proxy_pool: proxyStore.text }
  }
  return { proxy: proxyText(form.value), proxy_pool: '' }
}

async function doInspect() {
  if (!totalParticipants.value) {
    ElMessage.warning('Vui lòng chọn ít nhất 1 tài khoản trong kho hoặc dán hatch_sess bên ngoài')
    return
  }
  inspecting.value = true
  try {
    const px = resolveProxyParams()
    const r = await crossInviteInspect({
      emails: selectedDbEmails.value,
      raw_text: externalText.value,
      ...px,
      impersonate: form.value.impersonate || 'chrome142',
      lang: form.value.lang || 'ja',
      create_if_missing: createMissingCode.value,
      save_external: saveExternal.value,
      auto_pool_own_code: autoPoolOwnCode.value,
    })
    inspectRows.value = r.items || []
    ElMessage.success(
      `Đã kiểm tra ${inspectRows.value.length} TK` +
        (r.pooled_new ? ` · Thu ${r.pooled_new} mã vào kho` : ''),
    )
    statsStore.refresh()
    loadDbAccounts()
  } catch (e) {
    ElMessage.error('Kiểm tra thất bại: ' + e.message)
  } finally {
    inspecting.value = false
  }
}

async function doBuffAll2B() {
  if (!dbUnredeemedAccounts.value.length) {
    ElMessage.warning('Không còn nick 10/10 nào chưa đổi mã trong Kho Muse')
    return
  }
  mode.value = 'ring'
  selectedDbEmails.value = dbUnredeemedAccounts.value.map((a) => a.email)
  try {
    const px = resolveProxyParams()
    await crossInviteStart({
      mode: 'ring',
      include_all_unredeemed: true,
      raw_text: externalText.value,
      ...px,
      impersonate: form.value.impersonate || 'chrome142',
      lang: form.value.autoLang || form.value.lang || 'en-US',
      delay_seconds: parseFloat(delaySeconds.value) || 0,
      concurrency: parseInt(crossConcurrency.value, 10) || 8,
      auto_pool_own_code: autoPoolOwnCode.value,
      save_external: saveExternal.value,
      nordvpn_rotate: !(useProxyPool.value && proxyList.value.length > 0) && !!nordRotate.value,
      vpn_provider: form.value.autoVpnProvider || 'nordvpn',
      nordvpn_countries: Array.isArray(form.value.autoNordCountries) && form.value.autoNordCountries.length
        ? form.value.autoNordCountries.join(',')
        : 'TW,HK,NZ',
      pia_regions: Array.isArray(form.value.autoPiaRegions) && form.value.autoPiaRegions.length
        ? form.value.autoPiaRegions.join(',')
        : 'taiwan,tw-streaming-optimized',
      max_per_ip: parseInt(nordMaxPerIp.value, 10) || 40,
    })
    ElMessage.success(`Đã bật buff chéo toàn bộ ${dbUnredeemedAccounts.value.length} nick (mỗi nick 2B)`)
    connectStream()
  } catch (e) {
    ElMessage.error('Khởi chạy thất bại: ' + e.message)
  }
}

async function doStart() {
  if (!totalParticipants.value) {
    ElMessage.warning('Vui lòng chọn hoặc dán danh sách tài khoản tham gia')
    return
  }
  if (mode.value === 'ring' && totalParticipants.value < 2 && !seedCode.value.trim()) {
    ElMessage.warning('Chế độ Buff vòng cần ít nhất 2 tài khoản')
    return
  }
  if (
    mode.value === 'target' &&
    !targetCodesText.value.trim() &&
    !targetDbEmails.value.length &&
    !targetExternalText.value.trim()
  ) {
    ElMessage.warning('Chế độ Nhập mã buff cần nhập mã mời đích hoặc chọn nick chính')
    return
  }

  try {
    const px = resolveProxyParams()
    await crossInviteStart({
      mode: mode.value,
      emails: selectedDbEmails.value,
      raw_text: externalText.value,
      target_codes_text: targetCodesText.value,
      target_emails: targetDbEmails.value,
      target_raw_text: targetExternalText.value,
      seed_code: seedCode.value.trim(),
      ...px,
      impersonate: form.value.impersonate || 'chrome142',
      lang: form.value.autoLang || form.value.lang || 'en-US',
      delay_seconds: parseFloat(delaySeconds.value) || 0,
      concurrency: parseInt(crossConcurrency.value, 10) || 8,
      auto_pool_own_code: autoPoolOwnCode.value,
      save_external: saveExternal.value,
      nordvpn_rotate: !(useProxyPool.value && proxyList.value.length > 0) && !!nordRotate.value,
      vpn_provider: form.value.autoVpnProvider || 'nordvpn',
      nordvpn_countries: Array.isArray(form.value.autoNordCountries) && form.value.autoNordCountries.length
        ? form.value.autoNordCountries.join(',')
        : 'TW,HK,NZ',
      pia_regions: Array.isArray(form.value.autoPiaRegions) && form.value.autoPiaRegions.length
        ? form.value.autoPiaRegions.join(',')
        : 'taiwan,tw-streaming-optimized',
      max_per_ip: parseInt(nordMaxPerIp.value, 10) || 40,
    })
    ElMessage.success('Đã bắt đầu phiên buff mã mời Muse')
    connectStream()
  } catch (e) {
    ElMessage.error('Khởi chạy thất bại: ' + e.message)
  }
}

async function doStop() {
  try {
    await crossInviteStop()
    ElMessage.warning('Đã gửi lệnh dừng')
  } catch (e) {
    ElMessage.error(e.message)
  }
}

function connectStream() {
  if (sse) {
    try { sse.close() } catch (_) {}
    sse = null
  }
  sse = createSSE('/api/cross_invite/stream', {
    state: (e) => {
      try {
        const d = JSON.parse(e.data)
        const prevState = runningState.value.state
        runningState.value = d
        if (prevState === 'running' && d.state !== 'running') {
          statsStore.refresh()
          loadDbAccounts()
        }
      } catch (_) {}
    },
    log: (e) => {
      try {
        const entry = JSON.parse(e.data)
        runningState.value.logs = [...(runningState.value.logs || []), entry].slice(-300)
      } catch (_) {}
    },
  })
}

async function syncStatus() {
  try {
    const r = await crossInviteStatus()
    runningState.value = r
  } catch (_) {}
}

function logColor(level) {
  if (level === 'success') return '#67c23a'
  if (level === 'error') return '#f56c6c'
  if (level === 'warn') return '#e6a23c'
  return 'inherit'
}

onActivated(async () => {
  await loadDbAccounts()
  const qEmails = String(route.query.emails || '').trim()
  if (qEmails) {
    const wanted = new Set(qEmails.split(',').map((s) => s.trim().toLowerCase()).filter(Boolean))
    const matched = dbEligibleAccounts.value.filter((a) => wanted.has(a.email.toLowerCase())).map((a) => a.email)
    if (matched.length) selectedDbEmails.value = matched
  }
  syncStatus()
  connectStream()
})

onBeforeUnmount(() => {
  if (sse) {
    try { sse.close() } catch (_) {}
    sse = null
  }
})
</script>

<template>
  <div class="page">
    <el-row :gutter="16">
      <el-col :md="11" style="margin-bottom: 16px">
        <el-card shadow="never">
          <template #header>
            <div style="display: flex; align-items: center; justify-content: space-between">
              <span class="section-title" style="margin: 0">Buff mã mời Muse &amp; Nhận Token</span>
              <StatusDot
                :type="isRunning ? 'success' : 'info'"
                :text="isRunning ? 'Đang chạy' : 'Sẵn sàng'"
              />
            </div>
          </template>

          <div class="hero-buff">
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap">
              <div>
                <div style="font-weight: 700; font-size: 14px">Chức năng chính · Buff chéo toàn bộ Kho (Mỗi nick 2B)</div>
                <div class="hint" style="margin-top: 2px">
                  Ghép vòng <code>A → B → C → ... → A</code>: mỗi nick 10/10 vừa mời 1 người (+1B) vừa nhập 1 mã (+1B) = <b>2B tokens/nick</b>.
                </div>
              </div>
              <el-button
                type="success"
                size="default"
                :disabled="isRunning || !dbUnredeemedAccounts.length"
                @click="doBuffAll2B"
              >
                🚀 Buff chéo toàn bộ ({{ dbUnredeemedAccounts.length }} nick → 2B)
              </el-button>
            </div>
          </div>

          <p class="hint" style="margin-bottom: 12px; line-height: 1.6">
            Lưu ý: Muse chặn đổi chéo 2 chiều trực tiếp <code>A ↔ B</code> (báo <code>invalid</code>), nhưng <b>từ 3 nick trở lên theo vòng <code>A → B → C → A</code></b> ăn đủ 100%.
          </p>

          <el-form label-position="top">
            <el-form-item label="Chế độ buff mã mời">
              <el-radio-group v-model="mode">
                <el-radio-button value="ring">Buff vòng (A → B → C → A)</el-radio-button>
                <el-radio-button value="target">Nhập mã buff cho 1 con</el-radio-button>
                <el-radio-button value="pool">Đổi từ Kho mã mời</el-radio-button>
              </el-radio-group>
            </el-form-item>

            <el-space wrap style="margin-bottom: 12px">
              <el-button size="small" type="success" plain @click="pickUnredeemed(3, 'ring')">
                ⚡ Chọn nhanh 3 con 10/10 buff vòng (A→B→C→A)
              </el-button>
              <el-button size="small" plain @click="pickUnredeemed(5)">Lấy 5 con chưa đổi</el-button>
              <el-button size="small" plain @click="pickUnredeemed(10)">Lấy 10 con chưa đổi</el-button>
              <el-button size="small" plain @click="pickUnredeemed(30)">Lấy 30 con (1 mã)</el-button>
              <el-tag size="small" type="info" effect="plain">
                Sẵn sàng: {{ dbUnredeemedAccounts.length }}/{{ dbEligibleAccounts.length }} nick 10/10
              </el-tag>
            </el-space>

            <el-form-item v-if="mode === 'ring'" label="Mã mời gốc dự phòng (tùy chọn — dùng nếu chưa nick nào có sẵn mã)">
              <el-input
                v-model="seedCode"
                class="mono"
                placeholder="Bỏ trống nếu trong nhóm đã có ít nhất 1 nick có own_code"
                clearable
              />
            </el-form-item>

            <div v-if="mode === 'target'" class="sub-box">
              <el-form-item label="Mã mời đích hoặc link ?invite=... (mỗi dòng 1 mã)">
                <el-input
                  v-model="targetCodesText"
                  type="textarea"
                  :rows="2"
                  class="mono"
                  placeholder="MUSE-XXXX-YYYY&#10;https://muse.ai/?invite=MUSE-AAAA-BBBB"
                />
              </el-form-item>
              <el-form-item label="Hoặc chọn Nick chính từ Kho kết quả (tự trích xuất own_code)">
                <el-select
                  v-model="targetDbEmails"
                  multiple
                  filterable
                  clearable
                  placeholder="Chọn nick chính cần bơm lượt mời & token"
                  style="width: 100%"
                >
                  <el-option
                    v-for="a in dbEligibleAccounts"
                    :key="a.email"
                    :label="`${a.email}${a.own_code ? ` [${a.own_code}]` : ''}`"
                    :value="a.email"
                  />
                </el-select>
              </el-form-item>
              <el-form-item label="Hoặc dán email----hatch_sess của Nick chính" style="margin-bottom: 0">
                <el-input
                  v-model="targetExternalText"
                  type="textarea"
                  :rows="2"
                  class="mono"
                  placeholder="email----hatch_sess (tùy chọn)"
                />
              </el-form-item>
            </div>

            <el-form-item>
              <template #label>
                <div style="display: flex; align-items: center; justify-content: space-between; width: 100%">
                  <span>1) Chọn tài khoản từ «Kết quả đăng ký» ({{ selectedDbEmails.length }}/{{ dbEligibleAccounts.length }})</span>
                  <el-space :size="6">
                    <el-button size="small" link type="primary" @click="selectUnredeemed">Chưa đổi mã</el-button>
                    <el-button size="small" link type="success" @click="selectWithOwnCode">Có mã riêng</el-button>
                    <el-button size="small" link @click="selectAllEligible">Chọn tất</el-button>
                    <el-button size="small" link @click="clearSelection">Bỏ chọn</el-button>
                    <el-button size="small" link :loading="loadingDb" @click="loadDbAccounts">Làm mới</el-button>
                  </el-space>
                </div>
              </template>
              <el-select
                v-model="selectedDbEmails"
                multiple
                filterable
                collapse-tags
                collapse-tags-tooltip
                :max-collapse-tags="4"
                placeholder="Chọn các tài khoản đã có hatch_sess / access_token"
                style="width: 100%"
              >
                <el-option
                  v-for="a in dbEligibleAccounts"
                  :key="a.email"
                  :label="`${a.email} · ${a.own_code || 'chưa có mã'}${a.invite_info?.use_count != null ? ` (${a.invite_info.use_count}/${a.invite_info.max_uses})` : ''}`"
                  :value="a.email"
                />
              </el-select>
            </el-form-item>

            <el-form-item label="2) Hoặc dán thêm tài khoản ngoài (từ trình duyệt / file xuất: email----hatch_sess hoặc chỉ hatch_sess)">
              <el-input
                v-model="externalText"
                type="textarea"
                :rows="4"
                class="mono"
                placeholder="user1@hotmail.com----eyJ...&#10;user2@hotmail.com|...|eyJ...&#10;hoặc dán thẳng chuỗi hatch_sess mỗi dòng"
              />
            </el-form-item>

            <el-row :gutter="10">
              <el-col :span="12">
                <el-form-item label="Proxy sử dụng">
                  <el-switch
                    v-model="useProxyPool"
                    active-text="Xoay Kho Proxy"
                    inactive-text="Proxy đơn"
                  />
                  <div class="hint" style="margin-top: 4px">
                    <template v-if="useProxyPool">
                      Kho Proxy hiện có <b>{{ proxyList.length }}</b> node
                      <span v-if="!proxyList.length"> — <el-button link type="primary" size="small" @click="router.push('/proxy')">Thêm Proxy</el-button></span>
                    </template>
                    <template v-else>
                      <div>Dùng: <code>{{ proxyText(form) || 'Trực tiếp (NordVPN Split Tunneling)' }}</code></div>
                      <div style="margin-top: 4px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                        <el-checkbox v-model="nordRotate">Tự xoay NordVPN mỗi</el-checkbox>
                        <el-input-number v-if="nordRotate" v-model="nordMaxPerIp" size="small" :min="1" :max="100" style="width: 95px" />
                        <span v-if="nordRotate" class="hint">lượt</span>
                      </div>
                    </template>
                  </div>
                </el-form-item>
              </el-col>
              <el-col :span="4">
                <el-form-item label="Luồng">
                  <el-input-number v-model="crossConcurrency" :min="1" :max="20" style="width: 100%" />
                </el-form-item>
              </el-col>
              <el-col :span="4">
                <el-form-item label="TLS">
                  <el-select v-model="form.impersonate" style="width: 100%">
                    <el-option label="auto (Xoay)" value="auto" />
                    <el-option label="chrome152" value="chrome152" />
                    <el-option label="chrome152_macos" value="chrome152_macos" />
                    <el-option label="chrome146" value="chrome146" />
                    <el-option label="chrome142" value="chrome142" />
                    <el-option label="chrome136" value="chrome136" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="4">
                <el-form-item label="Nghỉ (s)">
                  <el-input-number v-model="delaySeconds" :min="0" :max="60" :step="0.5" style="width: 100%" />
                </el-form-item>
              </el-col>
            </el-row>

            <el-space wrap style="margin-bottom: 12px">
              <el-checkbox v-model="autoPoolOwnCode">Tự nạp mã mời riêng thu được vào Kho ({{ invites.remaining_uses }} lượt)</el-checkbox>
              <el-checkbox v-model="saveExternal">Lưu TK dán ngoài vào «Kết quả đăng ký»</el-checkbox>
              <el-checkbox v-model="createMissingCode">Tự tạo mã riêng nếu nick chưa scratch</el-checkbox>
            </el-space>

            <div style="display: flex; gap: 8px; flex-wrap: wrap">
              <el-button :loading="inspecting" :disabled="isRunning" @click="doInspect">
                Kiểm tra lượt mời & Reward ({{ totalParticipants }})
              </el-button>
              <el-button type="primary" :disabled="isRunning" @click="doStart">
                Bắt đầu mời nhau ({{ totalParticipants }} TK)
              </el-button>
              <el-button type="danger" plain :disabled="!isRunning" @click="doStop">
                Dừng
              </el-button>
            </div>
          </el-form>
        </el-card>
      </el-col>

      <el-col :md="13" style="margin-bottom: 16px">
        <el-card shadow="never" style="margin-bottom: 16px">
          <template #header>
            <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px">
              <span class="section-title" style="margin: 0">Tiến độ & Nhật ký mời nhau</span>
              <el-space wrap>
                <el-tag size="small" type="success">Thành công: {{ runningState.redeemed }}</el-tag>
                <el-tag size="small" type="warning">Bỏ qua: {{ runningState.skipped }}</el-tag>
                <el-tag size="small" type="danger">Thất bại: {{ runningState.failed }}</el-tag>
                <el-button
                  v-if="harvestedText"
                  size="small"
                  type="primary"
                  plain
                  @click="copyText(harvestedText)"
                >
                  Chép {{ runningState.harvested_codes.length }} mã thu được
                </el-button>
              </el-space>
            </div>
          </template>

          <el-progress
            v-if="runningState.total > 0"
            :percentage="progressPct"
            :status="runningState.state === 'running' ? '' : (runningState.failed ? 'warning' : 'success')"
            style="margin-bottom: 10px"
          />

          <div class="log-box mono">
            <div v-if="!runningState.logs?.length" class="hint">
              Chưa có nhật ký. Hãy chọn/dán tài khoản và bấm «Kiểm tra lượt mời & Reward» hoặc «Bắt đầu mời nhau».
            </div>
            <div
              v-for="(l, idx) in runningState.logs"
              :key="idx"
              :style="{ color: logColor(l.level), lineHeight: 1.55 }"
            >
              <span style="opacity: 0.65">[{{ l.ts }}]</span> {{ l.message }}
            </div>
          </div>
        </el-card>

        <el-card v-if="inspectRows.length" shadow="never" style="margin-bottom: 16px">
          <template #header>
            <span class="section-title" style="margin: 0">Trạng thái mã mời & Phần thưởng Token ({{ inspectRows.length }} TK)</span>
          </template>
          <el-table :data="inspectRows" size="small" stripe max-height="280">
            <el-table-column prop="email" label="Tài khoản" min-width="165" show-overflow-tooltip />
            <el-table-column label="Mã mời riêng" width="145">
              <template #default="{ row }">
                <el-button v-if="row.own_code" size="small" text type="success" class="mono" @click="copyText(row.own_code)">
                  {{ row.own_code }}
                </el-button>
                <span v-else class="hint">—</span>
              </template>
            </el-table-column>
            <el-table-column label="Lượt mời" width="95" align="center">
              <template #default="{ row }">
                <span v-if="row.invite_info?.use_count != null" class="mono">
                  {{ row.invite_info.use_count }}/{{ row.invite_info.max_uses }}
                </span>
                <span v-else class="hint">—</span>
              </template>
            </el-table-column>
            <el-table-column label="Đã nhập mã" width="100" align="center">
              <template #default="{ row }">
                <el-tag v-if="row.ok" size="small" :type="row.invite_info?.has_redeemed_invite_code ? 'success' : 'info'">
                  {{ row.invite_info?.has_redeemed_invite_code ? 'Rồi' : 'Chưa' }}
                </el-tag>
                <el-tag v-else size="small" type="danger">{{ row.reason || row.status }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="Phần thưởng (Reward)" min-width="170" show-overflow-tooltip>
              <template #default="{ row }">
                <span v-if="row.invite_info?.reward_title || row.invite_info?.reward_body">
                  {{ row.invite_info.reward_title }} {{ row.invite_info.reward_body }}
                </span>
                <span v-else class="hint">{{ row.invite_info?.invite_state || '—' }}</span>
              </template>
            </el-table-column>
          </el-table>
        </el-card>

        <el-card v-if="runningState.results?.length" shadow="never">
          <template #header>
            <span class="section-title" style="margin: 0">Kết quả phiên mời ({{ runningState.results.length }})</span>
          </template>
          <el-table :data="runningState.results" size="small" stripe max-height="260">
            <el-table-column prop="email" label="Tài khoản" min-width="165" show-overflow-tooltip />
            <el-table-column label="Kết quả" width="110">
              <template #default="{ row }">
                <StatusDot
                  :type="row.status === 'redeemed' ? 'success' : (row.status === 'skipped' ? 'warning' : 'danger')"
                  :text="row.status"
                />
              </template>
            </el-table-column>
            <el-table-column prop="used_code" label="Mã đã nhập" width="135" class-name="mono" />
            <el-table-column prop="own_code" label="Mã riêng" width="135" class-name="mono" />
            <el-table-column prop="reason" label="Chi tiết" min-width="120" show-overflow-tooltip />
          </el-table>
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>

<style scoped>
.hero-buff {
  padding: 12px 14px;
  margin-bottom: 12px;
  border-radius: 8px;
  border: 1px solid var(--el-color-success-light-5);
  background: var(--el-color-success-light-9);
}
.sub-box {
  padding: 10px 12px;
  margin-bottom: 12px;
  border-radius: 6px;
  background: var(--el-fill-color-light);
}
.log-box {
  height: 260px;
  overflow-y: auto;
  padding: 10px 12px;
  border-radius: 6px;
  background: var(--el-fill-color-darker);
  font-size: 12.5px;
}
</style>
