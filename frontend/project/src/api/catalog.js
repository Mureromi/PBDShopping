import { apiClient } from './client'

export async function fetchCategoriesV1() {
  const res = await apiClient.get('/v1/catalog/categories')
  return res.data
}

export async function fetchCategoryProductsV1(categoryId) {
  const res = await apiClient.get(`/v1/catalog/categories/${categoryId}/products`)
  return res.data
}

export async function fetchProductDetailV1(productId) {
  const res = await apiClient.get(`/v1/catalog/products/${productId}`)
  return res.data
}
