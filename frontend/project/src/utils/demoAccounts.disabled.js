// 默认生产构建不包含任何演示账号请求路径或实现。
export async function fetchDemoAccountsV1() {
  return { enabled: false, accounts: [] }
}
