<script setup>
import { computed, onActivated, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { ElMessage, ElMessageBox } from 'element-plus'
import { listInvites, importInvites, deleteInvites, resetInvites } from '@/api/invites'
import { copyText, fmtTime } from '@/api/request'
import { useStatsStore } from '@/stores/stats'
import { useRuntimeStore } from '@/stores/runtime'
import StatusDot from '@/components/StatusDot.vue'

const statsStore = useStatsStore()
const runtime = useRuntimeStore()
const { dataVersion } = storeToRefs(runtime)

const draft = ref('')
const maxUses = ref(30)
const importing = ref(false)

const rows = ref([])
const total = ref(0)
const inviteStats = ref({ available: 0, exhausted: 0, invalid: 0, total: 0, remaining_uses: 0 })
const statusFilter = ref('')
const page = ref(1)
const PAGE_SIZE = 30
const selected = ref([])
const loading = ref(false)

const STATUS_MAP = {
  available: { type: 'success', text: 'Khả dụng' },
  exhausted: { type: 'info', text: 'Đã hết lượt' },
  invalid: { type: 'danger', text: 'Không hợp lệ' },
}

const availableCodesText = computed(() =>
  rows.value.filter((r) => r.status === 'available').map((r) => r.code).join('\n'),
)

async function load(resetPage = false) {
  if (resetPage) page.value = 1
  loading.value = true
  try {
    const r = await listInvites({
      status: statusFilter.value,
      limit: PAGE_SIZE,
      offset: (page.value - 1) * PAGE_SIZE,
    })
    rows.value = r.items || []
    total.value = r.total || 0
    if (r.stats) inviteStats.value = r.stats
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    loading.value = false
  }
}

async function doImport() {
  if (!draft.value.trim()) {
    ElMessage.warning('Vui lòng dán mã mời trước')
    return
  }
  importing.value = true
  try {
    const r = await importInvites(draft.value, maxUses.value || 30)
    ElMessage.success(`Đã thêm ${r.inserted} mã mời${r.skipped ? ` (bỏ qua ${r.skipped} mã đã tồn tại)` : ''}`)
    draft.value = ''
    statsStore.refresh()
    await load(true)
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    importing.value = false
  }
}

async function confirm(msg) {
  try {
    await ElMessageBox.confirm(msg, 'Xác nhận', { type: 'warning', confirmButtonText: 'Xác nhận', cancelButtonText: 'Hủy' })
    return true
  } catch (_) { return false }
}

async function deleteSelected() {
  const codes = selected.value.map((r) => r.code)
  if (!codes.length) return
  if (!(await confirm(`Xóa ${codes.length} mã mời đã chọn?`))) return
  try {
    const r = await deleteInvites({ codes })
    ElMessage.success(`Đã xóa ${r.deleted} mã`)
    statsStore.refresh()
    load()
  } catch (e) { ElMessage.error(e.message) }
}

async function deleteByStatus(st) {
  const label = st === 'all' ? 'toàn bộ mã mời' : `toàn bộ mã mời trạng thái ${st}`
  if (!(await confirm(`Xác nhận xóa ${label}?`))) return
  try {
    const r = await deleteInvites({ status: st })
    ElMessage.success(`Đã xóa ${r.deleted} mã`)
    statsStore.refresh()
    load(true)
  } catch (e) { ElMessage.error(e.message) }
}

async function resetOne(code) {
  try {
    await resetInvites([code])
    ElMessage.success('Đã đặt lại thành khả dụng (0/' + maxUses.value + ')')
    statsStore.refresh()
    load()
  } catch (e) { ElMessage.error(e.message) }
}

async function deleteOne(code) {
  if (!(await confirm(`Xóa mã mời ${code}?`))) return
  try {
    await deleteInvites({ codes: [code] })
    ElMessage.success('Đã xóa')
    statsStore.refresh()
    load()
  } catch (e) { ElMessage.error(e.message) }
}

watch(page, () => load())
watch(dataVersion, () => load())
onActivated(() => load())
load()
</script>

<template>
  <div class="page">
    <el-row :gutter="16">
      <el-col :md="9" style="margin-bottom: 16px">
        <el-card shadow="never">
          <template #header><span class="section-title" style="margin: 0">Thêm mã mời gốc (Seed)</span></template>
          <p class="hint" style="line-height: 1.65">
            Mỗi dòng một mã mời (hỗ trợ dán trực tiếp link có <code>?invite=</code>).<br />
            Theo kiểm thử <code>muse-protocol</code>: mỗi mã mời dùng được tối đa <b>30 lần</b>; mỗi tài khoản mới đổi mã thành công sẽ sinh ra 1 mã mời riêng, bật <b>tự động nạp lại vào kho</b> sẽ nhân bản liên tục chỉ từ 1 mã gốc.
          </p>
          <el-form label-position="top">
            <el-form-item label="Số lượt dùng tối đa mỗi mã">
              <el-input-number v-model="maxUses" :min="1" :max="100" />
            </el-form-item>
            <el-form-item label="Danh sách mã mời">
              <el-input
                v-model="draft" type="textarea" :rows="9" class="mono"
                placeholder="MUSE-XXXX-YYYY&#10;MUSE-AAAA-BBBB"
              />
            </el-form-item>
            <el-button type="primary" :loading="importing" @click="doImport">Nhập vào kho mã mời</el-button>
          </el-form>
        </el-card>
      </el-col>

      <el-col :md="15" style="margin-bottom: 16px">
        <el-card shadow="never">
          <template #header>
            <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px">
              <span class="section-title" style="margin: 0">
                Kho mã mời (Khả dụng <b>{{ inviteStats.available }}</b> mã · Còn <b>{{ inviteStats.remaining_uses }}</b> lượt đổi)
              </span>
              <el-space wrap>
                <el-select v-model="statusFilter" placeholder="Tất cả trạng thái" size="small" style="width: 145px" @change="load(true)">
                  <el-option label="Tất cả trạng thái" value="" />
                  <el-option label="Khả dụng" value="available" />
                  <el-option label="Đã hết lượt" value="exhausted" />
                  <el-option label="Không hợp lệ" value="invalid" />
                </el-select>
                <el-button size="small" @click="load(false)"><el-icon><Refresh /></el-icon>Làm mới</el-button>
                <el-button size="small" :disabled="!availableCodesText" @click="copyText(availableCodesText)">Chép mã khả dụng trang này</el-button>
                <el-button size="small" type="danger" plain :disabled="!selected.length" @click="deleteSelected">
                  Xóa đã chọn ({{ selected.length }})
                </el-button>
                <el-dropdown trigger="click" @command="deleteByStatus">
                  <el-button size="small" type="danger" plain>
                    Dọn dẹp<el-icon class="el-icon--right"><ArrowDown /></el-icon>
                  </el-button>
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item command="exhausted">Xóa toàn bộ mã hết lượt</el-dropdown-item>
                      <el-dropdown-item command="invalid">Xóa toàn bộ mã không hợp lệ</el-dropdown-item>
                      <el-dropdown-item command="all" divided>Xóa toàn bộ kho mã mời</el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </el-space>
            </div>
          </template>

          <el-table
            v-loading="loading" :data="rows" size="small" stripe
            @selection-change="(v) => (selected = v)"
          >
            <el-table-column type="selection" width="42" />
            <el-table-column label="Mã mời" min-width="170">
              <template #default="{ row }">
                <el-button size="small" text type="primary" class="mono" @click="copyText(row.code)">
                  {{ row.code }}<el-icon style="margin-left: 4px"><CopyDocument /></el-icon>
                </el-button>
              </template>
            </el-table-column>
            <el-table-column label="Trạng thái" width="110">
              <template #default="{ row }">
                <StatusDot
                  :type="(STATUS_MAP[row.status] || {}).type || 'info'"
                  :text="(STATUS_MAP[row.status] || {}).text || row.status"
                />
              </template>
            </el-table-column>
            <el-table-column label="Tiến độ dùng" width="120" align="center">
              <template #default="{ row }">
                <span class="mono">{{ row.used_count }} / {{ row.max_uses }}</span>
                <el-tag v-if="row.in_flight" size="small" type="warning" style="margin-left: 4px">
                  +{{ row.in_flight }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="source" label="Nguồn" min-width="150" show-overflow-tooltip>
              <template #default="{ row }">
                <el-tag v-if="row.source === 'manual'" size="small" type="info" effect="plain">Nhập thủ công</el-tag>
                <el-tag v-else size="small" type="success" effect="plain">{{ row.source }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="Thời gian thêm" width="155">
              <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
            </el-table-column>
            <el-table-column label="Thao tác" width="120" fixed="right">
              <template #default="{ row }">
                <el-button size="small" text type="primary" @click="resetOne(row.code)">Đặt lại</el-button>
                <el-button size="small" text type="danger" @click="deleteOne(row.code)">Xóa</el-button>
              </template>
            </el-table-column>
            <template #empty>
              <el-empty description="Kho mã mời trống (hãy thêm 1 mã gốc hoặc chọn đăng ký không đổi mã)" :image-size="68" />
            </template>
          </el-table>

          <div style="display: flex; justify-content: center; margin-top: 14px">
            <el-pagination
              v-model:current-page="page" :page-size="PAGE_SIZE" :total="total"
              layout="prev, pager, next, total" background
            />
          </div>
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>
