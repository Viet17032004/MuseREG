<script setup>
import { computed, onActivated, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { ElMessage } from 'element-plus'
import { startRegister, getRegistered } from '@/api/register'
import { copyText } from '@/api/request'
import { useFormStore, proxyText } from '@/stores/form'
import { useProxyStore } from '@/stores/proxy'
import { useStatsStore } from '@/stores/stats'
import { useRuntimeStore } from '@/stores/runtime'
import LogPanel from '@/components/LogPanel.vue'

const route = useRoute()
const router = useRouter()
const { form } = storeToRefs(useFormStore())
const { list: proxyList } = storeToRefs(useProxyStore())
const { invites } = storeToRefs(useStatsStore())
const runtime = useRuntimeStore()
const { runningSingle, lastRunResult } = storeToRefs(runtime)

const starting = ref(false)
const regEmail = ref('')
const showAdvanced = ref(false)

onActivated(() => {
  if (route.query.email) regEmail.value = String(route.query.email)
  if (!String(form.value.proxy || '').trim() && proxyList.value.length > 0) {
    form.value.proxy = proxyList.value[0]
  }
})

const statusLabel = computed(() => {
  const s = lastRunResult.value?.status
  return ({
    redeemed: 'Đã đổi mã mời (đầy đủ quyền)',
    activated: 'Đã kích hoạt phiên (chưa đổi mã)',
    registered_pending_redemption: 'Đã kích hoạt (chờ đổi mã bù)',
    registered_waitlist: 'Giới hạn vùng (waitlist - đã lưu)',
  }[s] || s || '')
})

async function run() {
  if (form.value.redeemMode === 'single' && !String(form.value.inviteCode || '').trim()) {
    ElMessage.warning('Vui lòng nhập mã mời chỉ định, hoặc chuyển sang kho mã mời / bỏ qua đổi mã')
    return
  }
  starting.value = true
  runtime.clearLogs()
  lastRunResult.value = null
  try {
    const r = await startRegister({
      email: regEmail.value.trim() || null,
      proxy: proxyText(form.value),
      otp_timeout: parseInt(form.value.otpTimeout, 10) || 45,
      lang: form.value.lang || 'ja',
      impersonate: form.value.impersonate || 'chrome142',
      first_name: (form.value.firstName || '').trim(),
      last_name: (form.value.lastName || '').trim(),
      date_of_birth: (form.value.dateOfBirth || '').trim(),
      send_caa: !!form.value.sendCaa,
      send_falco: !!form.value.sendFalco,
      resolve_ip: !!form.value.resolveIp,
      redeem_mode: form.value.redeemMode || 'pool',
      invite_code: (form.value.inviteCode || '').trim(),
      auto_pool_own_code: !!form.value.autoPoolOwnCode,
    })
    runtime.addLog(`[client] Bắt đầu đăng ký lẻ run_id=${r.run_id} email=${r.email}`, 'evt')
    runtime.streamRun(r.run_id)
  } catch (e) {
    ElMessage.error(e.message)
    lastRunResult.value = { error: e.message }
  } finally {
    starting.value = false
  }
}

async function copyField(email, field) {
  try {
    const { data } = await getRegistered(email)
    const val = data[field] || ''
    if (!val) { ElMessage.warning(`${field} đang trống`); return }
    await copyText(val)
  } catch (e) {
    ElMessage.error('Đọc thông tin thất bại: ' + e.message)
  }
}

async function copyEmailSess(email) {
  try {
    const { data } = await getRegistered(email)
    if (!data.session_token) { ElMessage.warning('hatch_sess đang trống'); return }
    await copyText(`${data.email}----${data.session_token}`)
  } catch (e) {
    ElMessage.error('Đọc thông tin thất bại: ' + e.message)
  }
}
</script>

<template>
  <div class="page">
    <el-row :gutter="16">
      <el-col :md="10" style="margin-bottom: 16px">
        <el-card shadow="never">
          <template #header><span class="section-title" style="margin: 0">Đăng ký Muse đơn lẻ</span></template>
          <el-form label-position="top">
            <el-form-item label="Email (để trống = tự lấy email available tiếp theo trong kho)">
              <el-input v-model="regEmail" placeholder="Để trống để tự chọn, hoặc nhập email có trong kho" clearable />
            </el-form-item>

            <el-form-item label="Node Proxy (khuyên dùng Proxy Nhật Bản JP; chọn từ kho hoặc nhập tay)">
              <el-select
                v-model="form.proxy" filterable clearable allow-create default-first-option
                :reserve-keyword="false" placeholder="http://user:pass@jp-host:port hoặc host:port:user:pass"
                style="width: 100%"
              >
                <el-option v-for="p in proxyList" :key="p" :label="p" :value="p" />
              </el-select>
              <div class="hint" style="margin-top: 4px">
                Hỗ trợ <code>http://</code>, <code>socks5://</code> (tự chuyển thành <code>socks5h://</code> DNS từ xa) và định dạng 4 phần <code>host:port:user:pass</code>.
              </div>
            </el-form-item>

            <el-form-item label="Chiến lược đổi mã mời">
              <el-radio-group v-model="form.redeemMode">
                <el-radio value="pool">
                  Lấy từ kho mã mời (Còn {{ invites.remaining_uses }} lượt)
                </el-radio>
                <el-radio value="single">Nhập mã mời chỉ định</el-radio>
                <el-radio value="none">Bỏ qua đổi mã (chỉ đăng ký & kích hoạt)</el-radio>
              </el-radio-group>
              <div v-if="form.redeemMode === 'single'" style="margin-top: 8px; width: 100%">
                <el-input v-model="form.inviteCode" class="mono" placeholder="Nhập mã mời Muse cần đổi" clearable />
              </div>
              <div v-if="form.redeemMode === 'pool' && !invites.remaining_uses" class="hint" style="margin-top: 6px; color: var(--el-color-warning)">
                Lưu ý: Kho mã mời đang trống, tài khoản sau khi kích hoạt sẽ được giữ lại (có thể vào
                <el-button link type="primary" @click="router.push('/invites')">Kho mã mời</el-button>
                để thêm mã gốc trước).
              </div>
            </el-form-item>

            <el-form-item v-if="form.redeemMode !== 'none'">
              <div style="display: flex; align-items: center; gap: 10px">
                <el-switch v-model="form.autoPoolOwnCode" />
                <span>Tự động đưa mã mời riêng sinh ra sau khi đổi vào kho (1 nhân bản 30)</span>
              </div>
            </el-form-item>

            <div style="margin-bottom: 12px">
              <el-button text size="small" type="primary" @click="showAdvanced = !showAdvanced">
                {{ showAdvanced ? 'Thu gọn tham số giao thức nâng cao ▲' : 'Mở rộng tham số nâng cao (Timeout OTP / Tên & Ngày sinh / Telemetry) ▼' }}
              </el-button>
            </div>

            <div v-if="showAdvanced" class="adv-box">
              <el-space wrap :size="12" style="margin-bottom: 10px">
                <el-form-item label="Chờ OTP (giây)" style="margin: 0">
                  <el-input-number v-model="form.otpTimeout" :min="15" :max="300" size="small" />
                </el-form-item>
                <el-form-item label="Ngôn ngữ (Accept-Language)" style="margin: 0">
                  <el-select v-model="form.lang" size="small" style="width: 125px">
                    <el-option label="ja (Khuyên dùng)" value="ja" />
                    <el-option label="en-US" value="en-US" />
                  </el-select>
                </el-form-item>
                <el-form-item label="TLS Fingerprint" style="margin: 0">
                  <el-select v-model="form.impersonate" size="small" style="width: 175px">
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

              <el-row :gutter="8" style="margin-bottom: 10px">
                <el-col :span="7">
                  <el-input v-model="form.lastName" size="small" placeholder="Họ (trống = ngẫu nhiên)" />
                </el-col>
                <el-col :span="7">
                  <el-input v-model="form.firstName" size="small" placeholder="Tên (trống = ngẫu nhiên)" />
                </el-col>
                <el-col :span="10">
                  <el-input v-model="form.dateOfBirth" size="small" placeholder="Ngày sinh 1993-11-14 (trống = ngẫu nhiên)" />
                </el-col>
              </el-row>

              <el-space wrap>
                <el-checkbox v-model="form.resolveIp" label="Kiểm tra IP đầu ra" size="small" />
                <el-checkbox v-model="form.sendCaa" label="Gửi phễu CAA" size="small" />
                <el-checkbox v-model="form.sendFalco" label="Gửi Falco" size="small" />
              </el-space>
            </div>

            <el-button type="primary" :loading="starting || runningSingle" @click="run">
              Bắt đầu đăng ký
            </el-button>
          </el-form>

          <el-alert
            v-if="lastRunResult && !lastRunResult.error"
            :type="lastRunResult.last_error ? 'warning' : 'success'"
            :closable="false"
            style="margin-top: 14px"
          >
            <div>
              <b>{{ statusLabel }}</b> · <span class="mono">{{ lastRunResult.email }}</span>
            </div>
            <div class="cred-line" v-if="lastRunResult.account_id">
              <span class="cred-label">Account ID</span>
              <code class="cred-val">{{ lastRunResult.account_id }}</code>
              <span v-if="lastRunResult.ip" class="hint" style="margin-left: 8px">IP: {{ lastRunResult.ip }}</span>
            </div>
            <div class="cred-line" v-if="lastRunResult.own_code">
              <span class="cred-label">Mã mời riêng</span>
              <code class="cred-val" style="font-weight: 700; color: var(--el-color-success)">{{ lastRunResult.own_code }}</code>
            </div>
            <div class="cred-line hint" v-if="lastRunResult.last_error">
              Ghi chú: {{ lastRunResult.last_error }}
            </div>
            <div style="margin-top: 8px; display: flex; gap: 6px; flex-wrap: wrap">
              <el-button size="small" @click="copyText(lastRunResult.email)">Chép Email</el-button>
              <el-button v-if="lastRunResult.own_code" size="small" type="success" @click="copyText(lastRunResult.own_code)">
                Chép mã mời riêng
              </el-button>
              <el-button v-if="lastRunResult.session_token_len > 0" size="small" type="primary"
                         @click="copyField(lastRunResult.email, 'session_token')">
                Chép hatch_sess ({{ lastRunResult.session_token_len }})
              </el-button>
              <el-button v-if="lastRunResult.session_token_len > 0" size="small"
                         @click="copyEmailSess(lastRunResult.email)">
                Chép Email----hatch_sess
              </el-button>
            </div>
          </el-alert>

          <el-alert
            v-else-if="lastRunResult && lastRunResult.error"
            :type="lastRunResult.registered ? 'warning' : 'error'"
            :closable="false"
            style="margin-top: 14px"
            :title="lastRunResult.error"
            :description="lastRunResult.registered ? 'Lưu ý: Tài khoản này đã tạo thành công và được tự động lưu vào bảng «Kết quả đăng ký», không bị mất thông tin.' : ''"
          />
        </el-card>
      </el-col>

      <el-col :md="14" style="margin-bottom: 16px">
        <el-card shadow="never">
          <LogPanel />
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>

<style scoped>
.adv-box {
  padding: 12px;
  margin-bottom: 14px;
  border-radius: 6px;
  background: var(--el-fill-color-light);
  border: 1px solid var(--app-border);
}
</style>
