export const IMAGE_BASE_URL = process.env.VUE_APP_IMAGE_BASE_URL || ''
export const PLACEHOLDER_PRODUCT_IMAGE = '/placeholder-product.svg'

export function formatImageUrl(url) {
  if (!url || typeof url !== 'string' || url.trim() === '') return ''
  const trimmed = url.trim()
  if (
    trimmed.startsWith('http://') ||
    trimmed.startsWith('https://') ||
    trimmed.startsWith('data:')
  ) {
    return trimmed
  }
  if (!IMAGE_BASE_URL) {
    return trimmed.startsWith('/') ? trimmed : `/${trimmed}`
  }
  const base = IMAGE_BASE_URL.replace(/\/+$/, '')
  return trimmed.startsWith('/') ? `${base}${trimmed}` : `${base}/${trimmed}`
}
