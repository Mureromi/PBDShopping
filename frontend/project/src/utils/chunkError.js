export function isChunkLoadError(error) {
  if (!error) return false
  const msg = String(error?.message || error || '')
  return (
    error?.name === 'ChunkLoadError' ||
    /Loading chunk .* failed|ChunkLoadError|Failed to fetch dynamically imported module/i.test(msg)
  )
}

/**
 * 在编程式导航调用处仅拦截已识别的分包加载失败（交由 router.onError 与 RouteErrorBanner 处理），
 * 避免未处理的 Promise 拒绝触发开发环境全屏红框遮挡重试按钮；其余程序错误继续抛出。
 */
export function navigateWithChunkGuard(navPromise) {
  return Promise.resolve(navPromise).catch(err => {
    if (isChunkLoadError(err)) {
      return undefined
    }
    throw err
  })
}
