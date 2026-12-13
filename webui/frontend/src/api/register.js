import http from './request'

export const startRegister = (payload) => http.post('/api/register', payload)

export const listRuns = (limit = 50) => http.get('/api/runs', { params: { limit } })

export const listRegistered = (params) =>
  http.get('/api/registered', { params })

export const listRegisteredEmails = (filter = 'all') =>
  http.get('/api/registered/emails', { params: { filter } })

export const getRegistered = (email) =>
  http.get(`/api/registered/${encodeURIComponent(email)}`)

export const deleteRegistered = (email, permanent = false) =>
  http.delete(`/api/registered/${encodeURIComponent(email)}`, { params: { permanent } })

export const bulkDeleteRegistered = (payload) =>
  http.post('/api/registered/bulk_delete', payload)

export const restoreRegistered = (payload) =>
  http.post('/api/registered/restore', payload)

export const emptyRegisteredTrash = () =>
  http.post('/api/registered/empty_trash')

export { bulkDeleteAccounts } from './accounts'

export const listExportFormats = () => http.get('/api/registered/export/formats')
export const exportRegistered = (payload) => http.post('/api/registered/export', payload)

export const checkLive = (payload) =>
  http.post('/api/registered/check_live', payload)

export const redeemRegistered = (payload) =>
  http.post('/api/registered/redeem', payload)

export const autoStart = (payload) => http.post('/api/auto/start', payload)
export const autoPause = () => http.post('/api/auto/pause')
export const autoResume = () => http.post('/api/auto/resume')
export const autoStop = () => http.post('/api/auto/stop')
export const autoStatus = () => http.get('/api/auto/status')
export const nordRotateNow = (payload = 'TW,HK,NZ') => {
  const body = typeof payload === 'string' ? { countries: payload } : (payload || {})
  return http.post('/api/nordvpn/rotate', body, { timeout: 60000 })
}
export const piaDisconnect = () => http.post('/api/pia/disconnect', {}, { timeout: 25000 })
export const nordStats = (limit = 100) =>
  http.get('/api/nordvpn/stats', { params: { limit } })
export const nordResetBad = () =>
  http.post('/api/nordvpn/reset_bad')
export const nordClearStats = () =>
  http.post('/api/nordvpn/stats/clear')

export const crossInviteInspect = (payload) =>
  http.post('/api/cross_invite/inspect', payload, { timeout: 180000 })
export const crossInviteStart = (payload) =>
  http.post('/api/cross_invite/start', payload)
export const crossInviteStop = () => http.post('/api/cross_invite/stop')
export const crossInviteStatus = () => http.get('/api/cross_invite/status')

export const getSystemVersion = () => http.get('/api/system/version')
export const saveUpdateConfig = (payload) => http.post('/api/system/update/config', payload)
export const checkSystemUpdate = () => http.get('/api/system/update/check', { timeout: 20000 })
export const applySystemUpdate = (payload = { restart: true }) =>
  http.post('/api/system/update/apply', payload, { timeout: 90000 })
