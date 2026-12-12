<script setup>
import { computed, onActivated, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { getMailConfig, getMailProviders, saveMailConfig, testMail } from '@/api/settings'
import FooterToolbar from '@/components/FooterToolbar.vue'

const providers = ref([])
const source = ref('icloud_relay')
const form = ref({})
const saved = ref({})
const loading = ref(true)
const saving = ref(false)
const testing = ref(false)

const current = computed(
  () => providers.value.find((p) => p.kind === source.value) || null,
)
const fields = computed(() => current.value?.config_fields || [])
const canTest = computed(() => !!current.value && !current.value.pooled)

function phFor(f) {
  if (f.type === 'password' && saved.value[f.key] === '***') {
    return 'Đã thiết lập (bỏ trống nếu không đổi)'
  }
  return f.placeholder || ''
}

async function load() {
  loading.value = true
  try {
    const [pr, cfg] = await Promise.all([getMailProviders(), getMailConfig()])
    providers.value = pr.providers || []
    saved.value = cfg.config || {}
    source.value = saved.value.mail_source || pr.current || 'icloud_relay'

    const next = {}
    for (const p of providers.value) {
      for (const f of p.config_fields) {
        next[f.key] = f.type === 'password' ? '' : (saved.value[f.key] ?? '')
      }
    }
    form.value = next
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    loading.value = false
  }
}

async function save() {
  const payload = { mail_source: source.value }
  for (const f of fields.value) {
    const v = (form.value[f.key] ?? '').trim()
    if (f.type === 'password' && !v) {
      if (saved.value[f.key] === '***') continue
    }
    payload[f.key] = v
  }

  const missing = fields.value
    .filter((f) => f.required)
    .filter((f) => {
      const v = (form.value[f.key] ?? '').trim()
      return !v && !(f.type === 'password' && saved.value[f.key] === '***')
    })
  if (missing.length) {
    ElMessage.warning('Chưa điền: ' + missing.map((f) => f.label).join(', '))
    return
  }

  saving.value = true
  try {
    await saveMailConfig(payload)
    ElMessage.success('Đã lưu cấu hình nguồn Email')
    await load()
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    saving.value = false
  }
}

async function test() {
  testing.value = true
  try {
    const r = await testMail()
    ElMessage.success(r.message || 'Kết nối bình thường')
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    testing.value = false
  }
}

onActivated(() => load())
load()
</script>

<template>
  <div class="page" v-loading="loading">
    <el-card shadow="never" style="max-width: 720px">
      <template #header>
        <span class="section-title" style="margin: 0">Cấu hình nguồn Email</span>
      </template>
      <p class="hint">
        Đăng ký <code>muse.ai</code> sử dụng xác thực mã OTP 6 chữ số không mật khẩu. Khuyên dùng mặc định <b>Kho link trung gian iCloud / OTP</b> (liên kết trực tiếp trạm 4173 cục bộ hoặc <code>otp-urls.txt</code>).
      </p>

      <el-form label-position="top">
        <el-form-item label="Nguồn Email đang bật">
          <el-radio-group v-model="source">
            <el-radio v-for="p in providers" :key="p.kind" :value="p.kind">
              {{ p.display_name }}
            </el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="current">
          <div class="caps">
            <el-tag size="small" :type="current.pooled ? 'warning' : 'success'">
              {{ current.pooled ? 'Dạng kho: lấy từng email từ danh sách' : 'Tự tạo: sinh địa chỉ tự động, không giới hạn' }}
            </el-tag>
            <el-tag size="small" :type="current.ephemeral ? 'success' : 'info'">
              {{ current.ephemeral ? 'Địa chỉ mới mỗi lần' : 'Địa chỉ cố định' }}
            </el-tag>
            <el-tag v-if="current.line_segments > 0" size="small" type="info">
              Định dạng nhập {{ current.line_segments }} phần
            </el-tag>
          </div>
        </el-form-item>

        <el-form-item v-for="f in fields" :key="f.key" :label="f.label">
          <el-input
            v-model="form[f.key]"
            :type="f.type === 'password' ? 'password' : 'text'"
            :show-password="f.type === 'password'"
            :placeholder="phFor(f)"
          />
          <div v-if="f.help" class="hint" style="margin-top: 4px">{{ f.help }}</div>
        </el-form-item>

        <el-alert
          v-if="current && !current.pooled && fields.length"
          type="warning" :closable="false" show-icon
          title="Email tự tạo cần đảm bảo tên miền catch-all chuyển tiếp bình thường để nhận thư OTP từ muse.ai / meta.com."
        />

        <el-alert
          v-if="current && current.pooled"
          type="info" :closable="false" show-icon
          :title="`${current.display_name} không cần cấu hình khóa toàn cục, hãy vào trang «Nhập Email» để đồng bộ 4173 hoặc dán danh sách.`"
        />
      </el-form>
    </el-card>

    <FooterToolbar>
      <template #left>
        Nguồn Email hiện tại: {{ current?.display_name || source }}
      </template>
      <el-button v-if="canTest" :loading="testing" @click="test">Kiểm tra kết nối</el-button>
      <el-button type="primary" :loading="saving" @click="save">Lưu cấu hình</el-button>
    </FooterToolbar>
  </div>
</template>

<style scoped>
.caps {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
