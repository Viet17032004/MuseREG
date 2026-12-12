<script setup>
import { computed, onActivated, onMounted, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useProxyStore, isValidProxy, proxyScheme } from '@/stores/proxy'
import {
  testProxies,
  getZioConfig,
  saveZioConfig,
  importZioOpen,
  rotateZioIp,
  listZioPackages,
  listZioSubProxies,
  createZioSubProxies,
} from '@/api/proxy'
import { copyText } from '@/api/request'

const proxyStore = useProxyStore()
const { list, count } = storeToRefs(proxyStore)

const draft = ref('')
const testResults = ref({})
const testingAll = ref(false)

// ──────────── ZiOProxy API state ────────────
const zioTab = ref('open')
const zioAutoRotate = ref(true)
const zioWaitCooldown = ref(true)
const zioHasToken = ref(false)
const zioBindings = ref({})
const zioOpenKeys = ref('')
const zioOpenProto = ref('http')
const zioImportingOpen = ref(false)
const zioRotatingMap = ref({})

const zioToken = ref('')
const zioLoadingPkgs = ref(false)
const zioGbPackages = ref([])
const zioPortPackages = ref([])
const zioSelectedUid = ref('')
const zioCountry = ref('jp')
const zioQuantity = ref(5)
const zioGbProto = ref('http')
const zioStickMinutes = ref(5)
const zioBusyGb = ref(false)

const rows = computed(() =>
  list.value.map((p, i) => ({
    index: i + 1,
    proxy: p,
    valid: isValidProxy(p),
    result: testResults.value[p] || null,
    zioTarget: zioBindings.value[p] || '',
  })),
)
const invalidCount = computed(() => rows.value.filter((r) => !r.valid).length)
const zioBoundCount = computed(() => rows.value.filter((r) => !!r.zioTarget).length)

async function loadZioConfig() {
  try {
    const r = await getZioConfig()
    zioAutoRotate.value = r.auto_rotate !== false
    zioWaitCooldown.value = r.wait_cooldown !== false
    zioHasToken.value = !!r.has_token
    zioBindings.value = r.bindings || {}
  } catch (_) {}
}

onMounted(loadZioConfig)
onActivated(loadZioConfig)

async function updateZioFlags() {
  try {
    await saveZioConfig({
      auto_rotate: zioAutoRotate.value,
      wait_cooldown: zioWaitCooldown.value,
    })
    ElMessage.success('Đã lưu cài đặt xoay ZiOProxy')
  } catch (e) {
    ElMessage.error(e.message)
  }
}

async function doImportZioOpen() {
  if (!zioOpenKeys.value.trim()) {
    ElMessage.warning('Vui lòng nhập ít nhất 1 systemKey hoặc link Open API')
    return
  }
  zioImportingOpen.value = true
  try {
    const r = await importZioOpen(zioOpenKeys.value, zioOpenProto.value)
    if (r.bindings) zioBindings.value = r.bindings
    if (r.proxies?.length) {
      const merged = proxyStore.append(r.proxies.join('\n'))
      ElMessage.success(
        `Đã lấy ${r.proxies.length} proxy ZiOProxy (thêm mới ${merged.added} vào kho)` +
          (r.errors?.length ? `, lỗi ${r.errors.length} dòng` : ''),
      )
      if (!r.errors?.length) zioOpenKeys.value = ''
    } else if (r.errors?.length) {
      ElMessage.error(`Lỗi: ${r.errors[0].error}`)
    }
  } catch (e) {
    ElMessage.error('Lấy proxy ZiOProxy thất bại: ' + e.message)
  } finally {
    zioImportingOpen.value = false
  }
}

async function doRotateOne(proxy) {
  zioRotatingMap.value[proxy] = true
  try {
    const r = await rotateZioIp(proxy, false)
    ElMessage.success(`Đã đổi IP mới: ${r.ip || 'OK'}${r.city ? ` (${r.city})` : ''}`)
  } catch (e) {
    ElMessage.warning('Đổi IP: ' + e.message)
  } finally {
    zioRotatingMap.value[proxy] = false
  }
}

async function doLoadZioPackages() {
  zioLoadingPkgs.value = true
  try {
    const r = await listZioPackages(zioToken.value)
    zioGbPackages.value = r.gb_packages || []
    zioPortPackages.value = r.port_packages || []
    if (zioToken.value.trim()) {
      zioHasToken.value = true
      zioToken.value = ''
    }
    if (zioGbPackages.value.length && !zioSelectedUid.value) {
      zioSelectedUid.value = zioGbPackages.value[0].uId || ''
    }
    ElMessage.success(
      `Tìm thấy ${zioGbPackages.value.length} gói Rotating GB, ${zioPortPackages.value.length} gói Rotating Port`,
    )
  } catch (e) {
    ElMessage.error('Tải gói ZiOProxy thất bại: ' + e.message)
  } finally {
    zioLoadingPkgs.value = false
  }
}

function appendSubProxies(items) {
  const lines = (items || [])
    .map((it) => {
      const cred = (it.loginCredential || it.httpProxy || '').trim()
      if (!cred) return ''
      if (zioGbProto.value === 'socks5' && !cred.includes('://')) {
        const parts = cred.split(':')
        if (parts.length === 4) return `socks5://${parts[2]}:${parts[3]}@${parts[0]}:${parts[1]}`
      }
      return cred
    })
    .filter(Boolean)
  if (!lines.length) {
    ElMessage.info('Không có sub-proxy nào được trả về')
    return
  }
  const r = proxyStore.append(lines.join('\n'))
  ElMessage.success(`Đã nạp ${lines.length} sub-proxy (thêm mới ${r.added}) vào Kho Proxy`)
}

async function doLoadExistingGbSub() {
  if (!zioSelectedUid.value) {
    ElMessage.warning('Vui lòng tải và chọn gói Rotating GB trước')
    return
  }
  zioBusyGb.value = true
  try {
    const r = await listZioSubProxies({
      token: zioToken.value,
      uid: zioSelectedUid.value,
      country_code: zioCountry.value,
    })
    appendSubProxies(r.items)
  } catch (e) {
    ElMessage.error('Lấy sub-proxy thất bại: ' + e.message)
  } finally {
    zioBusyGb.value = false
  }
}

async function doCreateGbSub() {
  if (!zioSelectedUid.value) {
    ElMessage.warning('Vui lòng tải và chọn gói Rotating GB trước')
    return
  }
  zioBusyGb.value = true
  try {
    const r = await createZioSubProxies({
      token: zioToken.value,
      uid: zioSelectedUid.value,
      country_code: zioCountry.value,
      quantity: zioQuantity.value,
      protocol: zioGbProto.value,
      stick_ip_minutes: zioStickMinutes.value,
    })
    appendSubProxies(r.items)
  } catch (e) {
    ElMessage.error('Tạo sub-proxy thất bại: ' + e.message)
  } finally {
    zioBusyGb.value = false
  }
}

async function importPortPkgKey(pkg) {
  const target = pkg.linkChangeIp || pkg.key
  if (!target) return
  zioOpenKeys.value = target
  zioTab.value = 'open'
  await doImportZioOpen()
}

async function runTest(targets) {
  if (!targets.length) return
  for (const p of targets) testResults.value[p] = { status: 'testing' }
  try {
    const { results } = await testProxies(targets)
    for (const [proxy, res] of Object.entries(results)) {
      testResults.value[proxy] = { status: res.ok ? 'ok' : 'fail', ...res }
    }
  } catch (e) {
    for (const p of targets) testResults.value[p] = { status: 'fail', error: e.message }
    ElMessage.error('Kiểm tra thất bại: ' + e.message)
  }
}
async function testOne(proxy) { await runTest([proxy]) }
async function testAll() {
  if (!count.value) return
  testingAll.value = true
  try { await runTest([...list.value]) }
  finally { testingAll.value = false }
}

function save() {
  if (!draft.value.trim()) { ElMessage.warning('Vui lòng dán proxy trước'); return }
  const r = proxyStore.setFromText(draft.value)
  draft.value = ''
  ElMessage.success(`Đã lưu ${r.kept} proxy${r.duplicated ? ` (lọc trùng ${r.duplicated})` : ''}`)
}
function append() {
  if (!draft.value.trim()) { ElMessage.warning('Vui lòng dán proxy trước'); return }
  const r = proxyStore.append(draft.value)
  draft.value = ''
  ElMessage.success(`Đã thêm ${r.added} proxy mới`)
}
async function clearAll() {
  if (!count.value) return
  try {
    await ElMessageBox.confirm(`Xác nhận xóa toàn bộ ${count.value} proxy?`, 'Xác nhận', { type: 'warning', confirmButtonText: 'Xác nhận', cancelButtonText: 'Hủy' })
    proxyStore.clear()
    ElMessage.success('Đã xóa sạch')
  } catch (_) {}
}
function editInDraft() {
  draft.value = proxyStore.text
  ElMessage.info('Đã nạp kho proxy hiện tại, chỉnh sửa xong bấm «Lưu ghi đè»')
}
</script>

<template>
  <div class="page">
    <el-row :gutter="16">
      <el-col :md="10" style="margin-bottom: 16px">
        <el-card shadow="never">
          <template #header><span class="section-title" style="margin: 0">Nhập hàng loạt kho Sticky Proxy</span></template>
          <p class="hint" style="line-height: 1.65">
            <b>Khuyên dùng node Nhật Bản (JP)</b> (vượt qua không cần thẻ, không vào waitlist).<br />
            Hỗ trợ mọi định dạng dưới đây (mỗi dòng một proxy):<br />
            · <code>host:port:user:pass</code> (tương thích <code>proxies.txt</code> của <code>muse-protocol</code>)<br />
            · <code>http://user:pass@host:port</code> hoặc <code>host:port</code><br />
            · <code>socks5://user:pass@host:port</code> (tự chuyển thành <code>socks5h://</code> phân giải DNS từ xa)
          </p>
          <el-input
            v-model="draft" type="textarea" :rows="11" class="mono"
            placeholder="jp.proxy.example:8000:user:pass&#10;http://user:pass@1.2.3.4:8080&#10;socks5://127.0.0.1:7897"
          />
          <div style="margin-top: 12px; display: flex; gap: 8px; flex-wrap: wrap">
            <el-button type="primary" @click="save">Lưu ghi đè</el-button>
            <el-button @click="append">Gộp thêm</el-button>
            <el-button @click="editInDraft">Nạp kho hiện tại</el-button>
          </div>
        </el-card>
      </el-col>

      <el-col :md="14" style="margin-bottom: 16px">
        <el-card shadow="never">
          <template #header>
            <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px">
              <span class="section-title" style="margin: 0">
                Kho Proxy hiện tại ({{ count }} dòng<template v-if="zioBoundCount">, <span style="color: var(--el-color-success)">{{ zioBoundCount }} tự xoay ZiOProxy</span></template><template v-if="invalidCount">, <span style="color: var(--el-color-danger)">{{ invalidCount }} dòng sai định dạng</span></template>)
              </span>
              <div style="display: flex; gap: 8px">
                <el-button size="small" type="primary" plain :loading="testingAll" :disabled="!count" @click="testAll">Kiểm tra tất cả</el-button>
                <el-button size="small" :disabled="!count" @click="copyText(proxyStore.text)">Sao chép tất cả</el-button>
                <el-button size="small" type="danger" plain :disabled="!count" @click="clearAll">Xóa hết</el-button>
              </div>
            </div>
          </template>

          <el-table :data="rows" size="small" stripe max-height="440">
            <el-table-column prop="index" label="#" width="44" />
            <el-table-column prop="proxy" label="Địa chỉ Proxy" min-width="190" show-overflow-tooltip>
              <template #default="{ row }">
                <span class="mono">{{ row.proxy }}</span>
                <el-tag v-if="row.zioTarget" size="small" type="success" effect="plain" style="margin-left: 6px">ZiO</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="Định dạng" width="80">
              <template #default="{ row }">
                <el-tag :type="row.valid ? 'success' : 'danger'" size="small" effect="light">
                  {{ row.valid ? 'Hợp lệ' : 'Lỗi' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="Giao thức" width="110">
              <template #default="{ row }">
                <span class="mono" style="font-size: 12px">{{ proxyScheme(row.proxy) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="Kết nối & IP đầu ra" min-width="155">
              <template #default="{ row }">
                <template v-if="!row.result">
                  <span class="hint">Chưa thử</span>
                </template>
                <el-tag v-else-if="row.result.status === 'testing'" type="warning" size="small">Đang thử…</el-tag>
                <template v-else-if="row.result.status === 'ok'">
                  <el-tag type="success" size="small">Tốt {{ row.result.latency_ms }}ms</el-tag>
                  <span v-if="row.result.ip" class="hint mono" style="margin-left: 6px">{{ row.result.ip }}</span>
                </template>
                <el-tooltip v-else :content="row.result.error || 'Kết nối thất bại'" placement="top">
                  <el-tag type="danger" size="small">Thất bại</el-tag>
                </el-tooltip>
              </template>
            </el-table-column>
            <el-table-column label="Thao tác" width="175" fixed="right">
              <template #default="{ row }">
                <el-button
                  v-if="row.zioTarget"
                  size="small" text type="success"
                  :loading="!!zioRotatingMap[row.proxy]"
                  @click="doRotateOne(row.proxy)"
                >Đổi IP</el-button>
                <el-button
                  size="small" text type="primary"
                  :loading="row.result && row.result.status === 'testing'"
                  @click="testOne(row.proxy)"
                >Kiểm tra</el-button>
                <el-button size="small" text type="danger" @click="proxyStore.remove(row.proxy)">Xóa</el-button>
              </template>
            </el-table-column>
            <template #empty>Chưa có proxy, hãy dán vào khung bên trái</template>
          </el-table>
        </el-card>
      </el-col>
    </el-row>

    <el-card shadow="never">
      <template #header>
        <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px">
          <span class="section-title" style="margin: 0">ZiOProxy API v1 — Tự động xoay IP &amp; Sub-proxy</span>
          <el-space wrap :size="16">
            <el-checkbox v-model="zioAutoRotate" @change="updateZioFlags">
              Tự động gọi API đổi IP khi chạy lô (đạt max_per_ip / khi lỗi)
            </el-checkbox>
            <el-checkbox v-model="zioWaitCooldown" @change="updateZioFlags">
              Tự chờ hết cooldown (remainingSeconds)
            </el-checkbox>
          </el-space>
        </div>
      </template>

      <el-tabs v-model="zioTab">
        <el-tab-pane label="1. Xoay IP theo Port (Open Key / Link — không cần Token)" name="open">
          <p class="hint" style="line-height: 1.65; margin-top: 0">
            Dành cho gói <b>Rotating IP Port</b>: dán <code>systemKey</code> (vd: <code>ZP-XXXX</code>) hoặc link Open API (<code>https://api.zioproxy.com/api/v1/open/change-ip/...</code> hoặc <code>/open/get-proxy/...</code>), mỗi dòng một cái.<br />
            Nếu dùng link <code>/open/getip/:accessKey</code>, nhập theo dạng <code>host:port:user:pass|link_getip</code>. Tool sẽ lấy proxy vào kho và tự gọi <code>change-ip</code> để đổi IP khi chạy hàng loạt.
          </p>
          <el-input
            v-model="zioOpenKeys"
            type="textarea"
            :rows="4"
            class="mono"
            placeholder="ZP-XXXXXXXXXXXX&#10;https://api.zioproxy.com/api/v1/open/change-ip/ZP-YYYYYYYY"
          />
          <div style="margin-top: 10px; display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
            <el-select v-model="zioOpenProto" size="small" style="width: 115px">
              <el-option label="HTTP" value="http" />
              <el-option label="SOCKS5" value="socks5" />
            </el-select>
            <el-button type="primary" :loading="zioImportingOpen" @click="doImportZioOpen">
              Lấy Proxy &amp; Gắn tự xoay
            </el-button>
          </div>
        </el-tab-pane>

        <el-tab-pane label="2. Gói Rotating IP GB &amp; Port nâng cao (Bearer Token)" name="gb">
          <p class="hint" style="line-height: 1.65; margin-top: 0">
            Dùng <b>Bearer accessToken</b> từ ZiOProxy để tải danh sách gói đang chạy, lấy/tạo nhanh các sub-proxy <b>Nhật Bản (jp)</b> có Sticky Session.
            Lưu ý: hãy giữ <code>stickIpInMinutes ≥ 5</code> (không để <code>0</code> vì xoay từng request sẽ bị Meta chặn <code>403</code> giữa phiên).
          </p>
          <div style="display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-bottom: 12px">
            <el-input
              v-model="zioToken"
              type="password"
              show-password
              style="max-width: 420px"
              :placeholder="zioHasToken ? 'Đã lưu Bearer Token (bỏ trống nếu dùng token đã lưu)' : 'Dán Bearer accessToken ZiOProxy vào đây'"
            />
            <el-button type="primary" plain :loading="zioLoadingPkgs" @click="doLoadZioPackages">
              Tải danh sách gói
            </el-button>
          </div>

          <div v-if="zioGbPackages.length" style="padding: 12px; border: 1px solid var(--app-border); border-radius: 6px; margin-bottom: 12px">
            <div style="font-weight: 600; margin-bottom: 8px">Tạo / Nạp Sub-proxy từ gói Rotating IP GB</div>
            <el-space wrap :size="12">
              <el-select v-model="zioSelectedUid" placeholder="Chọn gói Rotating GB" style="width: 260px">
                <el-option
                  v-for="g in zioGbPackages"
                  :key="g.uId"
                  :label="`${g.resourceId || g.key || g.uId} (${(g.countryCode || '?').toUpperCase()}) · còn ${g.remainingBandwidth ?? '?'} GB`"
                  :value="g.uId"
                />
              </el-select>
              <el-input v-model="zioCountry" style="width: 160px" placeholder="jp">
                <template #prepend>Quốc gia</template>
              </el-input>
              <span class="hint">Số lượng (1–50):</span>
              <el-input-number v-model="zioQuantity" :min="1" :max="50" />
              <el-select v-model="zioGbProto" style="width: 105px">
                <el-option label="HTTP" value="http" />
                <el-option label="SOCKS5" value="socks5" />
              </el-select>
              <span class="hint">Sticky IP (phút):</span>
              <el-input-number v-model="zioStickMinutes" :min="0" :max="60" />
            </el-space>
            <div style="margin-top: 10px; display: flex; gap: 8px; flex-wrap: wrap">
              <el-button :loading="zioBusyGb" @click="doLoadExistingGbSub">Nạp Sub-proxy có sẵn</el-button>
              <el-button type="primary" :loading="zioBusyGb" @click="doCreateGbSub">Tạo &amp; Nạp Sub-proxy mới</el-button>
            </div>
          </div>

          <div v-if="zioPortPackages.length">
            <div style="font-weight: 600; margin-bottom: 8px">Gói Rotating IP Port đang chạy</div>
            <el-table :data="zioPortPackages" size="small" border>
              <el-table-column prop="key" label="System Key" min-width="150" />
              <el-table-column prop="countryCode" label="Quốc gia" width="90" />
              <el-table-column prop="typeIP" label="Loại IP" width="110" />
              <el-table-column prop="linkChangeIp" label="Link đổi IP" min-width="220" show-overflow-tooltip />
              <el-table-column label="Thao tác" width="160">
                <template #default="{ row }">
                  <el-button size="small" type="success" plain @click="importPortPkgKey(row)">
                    Nạp &amp; Gắn tự xoay
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </el-tab-pane>
      </el-tabs>
    </el-card>
  </div>
</template>
