<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { ElMessage } from 'element-plus'
import { useThemeStore } from '@/stores/theme'
import { useStatsStore } from '@/stores/stats'
import { useRuntimeStore } from '@/stores/runtime'
import {
  getSystemVersion, saveUpdateConfig, checkSystemUpdate, applySystemUpdate,
  autoStatus, crossInviteStatus,
} from '@/api/register'
import museregLogo from '@/assets/musereg-logo.png'

const route = useRoute()
const router = useRouter()
const theme = useThemeStore()
const statsStore = useStatsStore()
const runtime = useRuntimeStore()
const { stats, invites, registered } = storeToRefs(statsStore)
const { banner } = storeToRefs(runtime)

const collapse = ref(false)
const tipDismissed = ref(false)

const GROUP_ORDER = ['Tổng quan', 'Đăng ký', 'Dữ liệu', 'Cài đặt']
const groups = computed(() => {
  const map = {}
  for (const r of router.getRoutes()) {
    if (!r.meta?.title) continue
    const g = r.meta.group || 'Khác'
    ;(map[g] ||= []).push(r)
  }
  return GROUP_ORDER.filter((g) => map[g]).map((g) => ({ name: g, items: map[g] }))
})

const activeMenu = computed(() => route.path)
const crumb = computed(() => [route.meta.group, route.meta.title].filter(Boolean))

const menuOptions = computed(() =>
  router.getRoutes()
    .filter((r) => r.meta?.title)
    .map((r) => ({ value: r.path, label: `${r.meta.group} / ${r.meta.title}` })),
)
const search = ref('')
function onSearch(path) {
  if (path) router.push(path)
  search.value = ''
}

const statPills = computed(() => [
  { label: 'Email sẵn sàng', value: stats.value.available, type: 'success' },
  { label: 'Đang chạy', value: stats.value.in_use, type: 'warning' },
  { label: 'Đã tạo TK', value: registered.value.total, type: 'primary' },
  { label: 'Lượt mã mời', value: invites.value.remaining_uses, type: 'info' },
])

// ── Tự cập nhật từ GitHub ──
const updateVisible = ref(false)
const updateSaving = ref(false)
const updateChecking = ref(false)
const updateApplying = ref(false)
const sysInfo = ref({
  version: '2.2.0', sha: '', repo: '', branch: 'main',
  has_token: false, supervisor: false, auto_update: false,
})
const updateForm = ref({ repo: '', branch: 'main', token: '', auto_update: false })
const updateCheckRes = ref(null)

async function loadSysVersion() {
  try {
    const r = await getSystemVersion()
    sysInfo.value = r
    updateForm.value.repo = r.repo || ''
    updateForm.value.branch = r.branch || 'main'
    updateForm.value.auto_update = !!r.auto_update
    return r
  } catch (_) {
    return null
  }
}

function openUpdateModal() {
  updateVisible.value = true
  loadSysVersion()
}

async function onSaveUpdateConfig() {
  updateSaving.value = true
  try {
    const r = await saveUpdateConfig({
      repo: updateForm.value.repo.trim(),
      branch: updateForm.value.branch.trim() || 'main',
      token: updateForm.value.token.trim() ? updateForm.value.token.trim() : undefined,
      auto_update: !!updateForm.value.auto_update,
    })
    sysInfo.value = { ...sysInfo.value, ...r }
    updateForm.value.token = ''
    ElMessage.success('Đã lưu cấu hình tự cập nhật GitHub')
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    updateSaving.value = false
  }
}

async function onCheckUpdate(silent = false) {
  updateChecking.value = true
  try {
    const r = await checkSystemUpdate()
    updateCheckRes.value = r
    if (!silent) {
      if (!r.ok) ElMessage.warning(r.error || 'Không kiểm tra được bản mới')
      else if (r.update_available) ElMessage.success(`Có bản mới: v${r.remote_version} (${r.remote_sha || 'new'})`)
      else ElMessage.info('Bạn đang dùng phiên bản mới nhất')
    }
    return r
  } catch (e) {
    if (!silent) ElMessage.error('Kiểm tra cập nhật thất bại: ' + e.message)
    return null
  } finally {
    updateChecking.value = false
  }
}

async function waitForServerAndReload() {
  for (let i = 0; i < 30; i++) {
    await new Promise((res) => setTimeout(res, 700))
    try {
      const resp = await fetch('/api/health', { cache: 'no-store' })
      if (resp.ok) {
        window.location.reload()
        return
      }
    } catch (_) {}
  }
  window.location.reload()
}

async function onApplyUpdate() {
  updateApplying.value = true
  try {
    const r = await applySystemUpdate({ restart: true })
    if (r.will_restart) {
      ElMessage.success(`Đã cập nhật ${r.updated_files} tệp lên v${r.version}! Server đang tự tắt để mở lại...`)
      await waitForServerAndReload()
    } else {
      ElMessage.success(`Đã cập nhật ${r.updated_files} tệp lên v${r.version}!`)
      await loadSysVersion()
      await onCheckUpdate(true)
    }
  } catch (e) {
    ElMessage.error('Cập nhật thất bại: ' + e.message)
  } finally {
    updateApplying.value = false
  }
}

async function checkAutoUpdateOnMount() {
  const info = await loadSysVersion()
  const chk = await onCheckUpdate(true)
  if (!info?.auto_update || !chk?.ok || !chk?.update_available) return
  try {
    const [a, c] = await Promise.all([
      autoStatus().catch(() => ({ state: 'idle' })),
      crossInviteStatus().catch(() => ({ state: 'idle' })),
    ])
    if (['running', 'paused', 'stopping'].includes(a.state) || ['running', 'stopping'].includes(c.state)) {
      ElMessage.info(`Có bản mới v${chk.remote_version} — chờ phiên đang chạy hoàn tất rồi cập nhật.`)
      return
    }
  } catch (_) {}
  ElMessage.info(`Phát hiện bản mới v${chk.remote_version} — đang tự tắt để cập nhật & khởi động lại...`)
  await onApplyUpdate()
}

onMounted(() => {
  theme.apply()
  statsStore.startPolling()
  runtime.connectAutoStream()
  checkAutoUpdateOnMount()
})
</script>
<template>
  <el-container class="admin">
    <el-aside :width="collapse ? '64px' : '220px'" class="sidebar">
      <div class="brand" :class="{ mini: collapse }">
        <span class="logo">
          <img :src="museregLogo" alt="MuseReg logo" class="logo-img" />
        </span>
        <span v-if="!collapse" class="brand-name">MuseReg</span>
      </div>
      <el-scrollbar>
        <el-menu :default-active="activeMenu" router :collapse="collapse" class="side-menu">
          <el-menu-item-group v-for="grp in groups" :key="grp.name" :title="collapse ? '' : grp.name">
            <el-menu-item v-for="r in grp.items" :key="r.path" :index="r.path">
              <el-icon><component :is="r.meta.icon" /></el-icon>
              <template #title>{{ r.meta.title }}</template>
            </el-menu-item>
          </el-menu-item-group>
        </el-menu>
      </el-scrollbar>
    </el-aside>

    <el-container>
      <el-header class="topbar">
        <div class="left">
          <el-button text @click="collapse = !collapse">
            <el-icon :size="18"><Fold v-if="!collapse" /><Expand v-else /></el-icon>
          </el-button>
          <el-breadcrumb separator="/">
            <el-breadcrumb-item v-for="c in crumb" :key="c">{{ c }}</el-breadcrumb-item>
          </el-breadcrumb>
        </div>
        <div class="right">
          <el-select
            v-model="search" filterable clearable placeholder="Tìm menu"
            size="small" class="search-box" @change="onSearch"
          >
            <el-option v-for="o in menuOptions" :key="o.value" :label="o.label" :value="o.value" />
          </el-select>
          <div class="pills">
            <el-tag v-for="p in statPills" :key="p.label" :type="p.type" size="small" effect="plain">
              {{ p.label }} <b>{{ p.value }}</b>
            </el-tag>
          </div>
          <el-tooltip content="Kiểm tra & Cập nhật phiên bản từ GitHub">
            <el-button size="small" plain :type="updateCheckRes?.update_available ? 'warning' : 'default'" @click="openUpdateModal">
              <el-icon><Download /></el-icon>
              <span style="margin-left: 4px">v{{ sysInfo.version }}</span>
            </el-button>
          </el-tooltip>
          <el-tooltip :content="theme.dark ? 'Giao diện sáng' : 'Giao diện tối'">
            <el-button circle text @click="theme.toggle">
              <el-icon :size="18"><Moon v-if="!theme.dark" /><Sunny v-else /></el-icon>
            </el-button>
          </el-tooltip>
        </div>
      </el-header>

      <el-main class="content">
        <div v-if="!tipDismissed" class="tip-banner">
          <div class="tip-content">
            <el-icon :size="16" style="color: #409eff; flex-shrink: 0"><InfoFilled /></el-icon>
            <span>
              <b>Lưu ý giao thức</b>: Khi đăng ký <code>muse.ai</code>, hãy ưu tiên dùng <b>Proxy Nhật Bản (JP)</b> (vượt qua không cần thẻ); khu vực chưa mở sau khi kích hoạt sẽ rơi vào trạng thái chờ <code>waitlist</code>.
            </span>
          </div>
          <el-button text size="small" class="tip-close" @click="tipDismissed = true">
            <el-icon :size="14"><Close /></el-icon>
          </el-button>
        </div>
        <el-alert
          v-if="banner" :title="banner" type="warning" show-icon
          class="circuit-banner" @close="runtime.dismissBanner"
        />
        <router-view v-slot="{ Component }">
          <keep-alive>
            <component :is="Component" />
          </keep-alive>
        </router-view>
      </el-main>

      <el-dialog v-model="updateVisible" title="Cập nhật hệ thống & Đồng bộ đa máy" width="560px">
        <div style="margin-bottom: 12px; font-size: 13px; color: var(--el-text-color-regular)">
          Phiên bản hiện tại: <el-tag size="small" type="primary">v{{ sysInfo.version }}</el-tag>
          <el-tag v-if="sysInfo.sha" size="small" type="info" style="margin-left: 6px" class="mono">{{ sysInfo.sha }}</el-tag>
          <el-tag size="small" :type="sysInfo.supervisor ? 'success' : 'info'" style="margin-left: 6px">
            {{ sysInfo.supervisor ? 'Tự khởi động lại: Bật' : 'Chạy trực tiếp' }}
          </el-tag>
        </div>

        <el-form label-position="top" size="small">
          <el-form-item label="GitHub Repo (nguồn cập nhật)">
            <el-input v-model="updateForm.repo" placeholder="https://github.com/tenban/RegMuse" />
          </el-form-item>
          <div style="display: grid; grid-template-columns: 1fr 2fr; gap: 10px">
            <el-form-item label="Nhánh (Branch)">
              <el-input v-model="updateForm.branch" placeholder="main" />
            </el-form-item>
            <el-form-item :label="sysInfo.has_token ? 'GitHub Token (đã lưu — để trống nếu giữ nguyên)' : 'GitHub Token (chỉ cần nếu Repo Private)'">
              <el-input v-model="updateForm.token" type="password" show-password placeholder="ghp_... (tùy chọn)" />
            </el-form-item>
          </div>
          <el-form-item>
            <el-checkbox v-model="updateForm.auto_update">
              Tự động tắt, cập nhật &amp; khởi động lại khi phát hiện bản mới
            </el-checkbox>
          </el-form-item>
        </el-form>

        <el-alert
          v-if="updateCheckRes"
          :type="!updateCheckRes.ok ? 'warning' : (updateCheckRes.update_available ? 'success' : 'info')"
          :closable="false"
          style="margin-top: 4px; margin-bottom: 8px"
        >
          <template #title>
            <span v-if="!updateCheckRes.ok">{{ updateCheckRes.error }}</span>
            <span v-else-if="updateCheckRes.update_available">
              Có bản mới v{{ updateCheckRes.remote_version }} ({{ updateCheckRes.remote_sha }})
              <span v-if="updateCheckRes.remote_message"> — {{ updateCheckRes.remote_message }}</span>
            </span>
            <span v-else>
              Đã ở bản mới nhất (v{{ updateCheckRes.remote_version }} · {{ updateCheckRes.remote_sha || 'up-to-date' }})
            </span>
          </template>
        </el-alert>

        <div class="hint" style="font-size: 12px">
          Quá trình cập nhật tự động bỏ qua <code>webui.db</code>, logs và <code>.venv</code> nên toàn bộ Kho Muse &amp; cấu hình máy hiện tại luôn được bảo toàn.
        </div>

        <template #footer>
          <el-button :loading="updateSaving" @click="onSaveUpdateConfig">Lưu cấu hình</el-button>
          <el-button :loading="updateChecking" type="primary" plain @click="onCheckUpdate(false)">Kiểm tra bản mới</el-button>
          <el-button :loading="updateApplying" type="success" @click="onApplyUpdate">Tự tắt, Cập nhật &amp; Mở lại</el-button>
        </template>
      </el-dialog>
    </el-container>
  </el-container>
</template>

<style scoped>
.admin { height: 100vh; }
.sidebar {
  background: var(--app-sidebar-bg);
  border-right: 1px solid var(--app-border);
  display: flex;
  flex-direction: column;
  transition: width 0.2s;
}
.brand {
  height: 56px;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 18px;
  font-size: 16px;
  font-weight: 600;
  color: var(--app-title);
  border-bottom: 1px solid var(--app-border);
  white-space: nowrap;
  overflow: hidden;
}
.brand .logo {
  width: 32px;
  height: 32px;
  border-radius: 6px;
  background: #0a1128;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  overflow: hidden;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.15);
}
.brand .logo .logo-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.brand.mini { justify-content: center; padding: 0; }
.side-menu { border-right: none; }
.topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: var(--app-header-bg);
  border-bottom: 1px solid var(--app-border);
  padding: 0 16px;
}
.topbar .left { display: flex; align-items: center; gap: 12px; }
.topbar .right { display: flex; align-items: center; gap: 14px; }
.search-box { width: 180px; }
.pills { display: flex; gap: 6px; }
.pills b { color: inherit; }
.content { background: var(--app-content-bg); padding: 16px; }
.circuit-banner { margin-bottom: 14px; }
.tip-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 14px;
  margin-bottom: 14px;
  border-radius: 6px;
  background: var(--el-color-primary-light-9);
  border: 1px solid var(--el-color-primary-light-7);
  font-size: 13px;
  color: var(--el-text-color-primary);
}
.tip-content {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.tip-close { flex-shrink: 0; }
@media (max-width: 768px) {
  .pills, .search-box { display: none; }
}
</style>
