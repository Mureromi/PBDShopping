import { apiClient } from '@/api/client'

export async function fetchDemoAccountsV1() {
  const res = await apiClient.get('/v1/auth/demo-accounts', {
    skipAuthRedirect: true
  })
  return res.data
}
