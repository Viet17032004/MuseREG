import http from './request'

// 代理连通性测试（后端并发测试，可能耗时，单独放宽超时到 3 分钟）
export const testProxies = (proxies, timeout = 8) =>
  http.post('/api/proxy/test', { proxies, timeout }, { timeout: 180000 })

export const getZioConfig = () => http.get('/api/zioproxy/config')
export const saveZioConfig = (data) => http.post('/api/zioproxy/config', data)
export const importZioOpen = (keys_text, protocol = 'http') =>
  http.post('/api/zioproxy/import_open', { keys_text, protocol })
export const rotateZioIp = (target_or_proxy, wait_cooldown = true) =>
  http.post('/api/zioproxy/rotate', { target_or_proxy, wait_cooldown }, { timeout: 75000 })
export const listZioPackages = (token = '') =>
  http.post('/api/zioproxy/gb/packages', { token })
export const listZioSubProxies = (payload) =>
  http.post('/api/zioproxy/gb/sub_proxies', payload)
export const createZioSubProxies = (payload) =>
  http.post('/api/zioproxy/gb/create_sub_proxies', payload)
