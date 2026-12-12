<script setup>
import { computed, onActivated, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { importAccounts, syncLocalIcloud } from '@/api/accounts'
import { getMailProviders } from '@/api/settings'
import { useStatsStore } from '@/stores/stats'
import { useRuntimeStore } from '@/stores/runtime'

const statsStore = useStatsStore()
const runtime = useRuntimeStore()

const providers = ref([])
const kind = ref('icloud_relay')
const text = ref('')
const loading = ref(false)
const syncingLocal = ref(false)
const syncLimit = ref(0)
const result = ref('')
const errors = ref([])

const current = computed(
  () => providers.value.find((p) => p.kind === kind.value) || null,
)

const lineCount = computed(
  () => text.value.split('\n').filter((l) => l.trim() && !l.trim().startsWith('#')).length,
)

async function loadProviders() {
  try {
    const r = await getMailProviders(true)
    providers.value = r.providers || []
    const cur = r.current
    kind.value = providers.value.some((p) => p.kind === cur)
      ? cur
      : (providers.value[0]?.kind || 'icloud_relay')
  } catch (e) {
    ElMessage.error(e.message)
  }
}

onMounted(loadProviders)
onActivated(loadProviders)

async function doSyncLocal() {
  syncingLocal.value = true
  result.value = ''
  errors.value = []
  try {
    const r = await syncLocalIcloud(syncLimit.value || 0)
    if (!r.found) {
      result.value = 'Không có email mới ở trạng thái unused trong CSDL iCloud cục bộ'
      ElMessage.info(result.value)
    } else {
      result.value = `Tìm thấy ${r.found} email từ 4173 cục bộ: thêm mới ${r.inserted}, cập nhật ${r.updated}, bỏ qua ${r.skipped}`
      ElMessage.success(`Đồng bộ xong, thêm mới ${r.inserted} email khả dụng`)
    }
    statsStore.refresh()
    runtime.bumpData()
  } catch (e) {
    ElMessage.error(e.message)
    result.value = 'Đồng bộ thất bại: ' + e.message
  } finally {
    syncingLocal.value = false
  }
}

async function doImport() {
  if (!text.value.trim()) {
    ElMessage.warning('Vui lòng nhập danh sách email cần thêm')
    return
  }
  if (!kind.value) {
    ElMessage.warning('Vui lòng chọn nguồn email trước')
    return
  }
  loading.value = true
  result.value = ''
  errors.value = []
  try {
    const r = await importAccounts(text.value.trim(), kind.value)
    result.value = `Đã xử lý ${r.parsed} dòng, thêm mới ${r.inserted}, cập nhật ${r.updated}, bỏ qua ${r.skipped}`
    ElMessage.success('Nhập dữ liệu hoàn tất')
    text.value = ''
    statsStore.refresh()
    runtime.bumpData()
  } catch (e) {
    if (e.status === 422 && e.data?.errors?.length) {
      errors.value = e.data.errors
      result.value = `Có ${e.data.errors.length} dòng sai định dạng, toàn bộ lô chưa được ghi`
      ElMessage.error('Nhập bị từ chối, vui lòng sửa theo hướng dẫn bên dưới')
    } else {
      result.value = 'Nhập thất bại: ' + e.message
      ElMessage.error(e.message)
    }
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="page">
    <el-card shadow="never" style="margin-bottom: 16px">
      <template #header>
        <span class="section-title" style="margin: 0">Đồng bộ nhanh từ dịch vụ iCloud cục bộ (4173)</span>
      </template>
      <div style="display: flex; align-items: center; gap: 12px; flex-wrap: wrap">
        <span class="hint">Giới hạn số lượng (0 = toàn bộ unused):</span>
        <el-input-number v-model="syncLimit" :min="0" :max="10000" size="small" />
        <el-button type="success" :loading="syncingLocal" @click="doSyncLocal">
          <el-icon><Refresh /></el-icon>Đồng bộ nhanh Email ẩn iCloud cục bộ
        </el-button>
        <span class="hint">
          Tự động đọc <code>../icloud/data/workbench.db</code> và tạo khóa lấy mã <code>4173</code> ghi vào kho hệ thống
        </span>
      </div>
    </el-card>

    <el-card shadow="never">
      <template #header>
        <span class="section-title" style="margin: 0">Dán thủ công để nhập hàng loạt</span>
      </template>

      <el-form label-position="top" style="margin-bottom: 4px">
        <el-form-item label="Nguồn Email">
          <el-select v-model="kind" style="width: 280px" placeholder="Vui lòng chọn">
            <el-option
              v-for="p in providers"
              :key="p.kind"
              :label="p.display_name"
              :value="p.kind"
            />
          </el-select>
          <span class="hint" style="margin-left: 12px">
            Hỗ trợ <code>email----URL nguồn OTP</code> (tương thích <code>otp-urls.txt</code> của <code>muse-protocol</code> và link trung gian iCloud bên thứ ba)
          </span>
        </el-form-item>
      </el-form>

      <p class="hint" v-if="current">
        Mỗi dòng một tài khoản, gồm {{ current.line_segments }} phần (ngăn cách bằng <code>|</code> hoặc <code>----</code>):
        <code>{{ current.import_hint || '' }}</code>
      </p>

      <el-input
        v-model="text"
        type="textarea"
        :rows="11"
        class="mono"
        :placeholder="current?.import_placeholder || ''"
      />

      <div style="margin-top: 12px; display: flex; align-items: center; gap: 12px; flex-wrap: wrap">
        <el-button type="primary" :loading="loading" @click="doImport">Nhập hàng loạt</el-button>
        <span class="hint" v-if="lineCount">Chờ nhập {{ lineCount }} dòng</span>
        <span class="hint">{{ result }}</span>
      </div>

      <el-alert
        v-if="errors.length"
        type="error"
        :closable="true"
        show-icon
        style="margin-top: 12px"
        title="Các dòng dưới đây sai định dạng, toàn bộ lô đã bị từ chối (kho chưa bị thay đổi)"
        @close="errors = []"
      >
        <ul class="err-list">
          <li v-for="e in errors" :key="e.line">
            <b>Dòng {{ e.line }}</b>: {{ e.error }}
          </li>
        </ul>
      </el-alert>
    </el-card>
  </div>
</template>

<style scoped>
.err-list {
  margin: 6px 0 0;
  padding-left: 18px;
  max-height: 220px;
  overflow-y: auto;
  line-height: 1.7;
}
</style>
