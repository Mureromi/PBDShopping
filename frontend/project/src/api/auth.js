import { apiClient } from './client'

export async function loginV1({ username, password, role = null }) {
  const payload = { username, password }
  if (role) payload.role = role
  const res = await apiClient.post('/v1/auth/login', payload, {
    skipAuthRedirect: true,
    skipAuthHeader: true
  })
  return res.data
}

export async function logoutV1(tokenOverride = null) {
  const headers = tokenOverride ? { Authorization: `Bearer ${tokenOverride}` } : undefined
  const res = await apiClient.post('/v1/auth/logout', null, {
    headers,
    skipAuthRedirect: true,
    skipEpochAbort: true
  })
  return res.data
}

export async function fetchMeV1(options = {}) {
  const res = await apiClient.get('/v1/auth/me', {
    skipAuthRedirect: true,
    ...options
  })
  return res.data
}
