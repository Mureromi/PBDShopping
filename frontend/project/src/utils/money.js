/**
 * 金额工具 — 统一按整数分运算，避免浮点数精度误差。
 */

export function toCents(value) {
  if (value === null || value === undefined || value === '') return 0
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return 0
    return Math.round(value * 100)
  }
  const str = String(value).trim().replace(/^¥/, '').replace(/,/g, '')
  if (!str || !/^-?\d+(\.\d+)?$/.test(str)) return 0
  const negative = str.startsWith('-')
  const unsigned = negative ? str.slice(1) : str
  const [intPart, fracPart = ''] = unsigned.split('.')
  const padded = (fracPart + '000').slice(0, 3)
  let cents = parseInt(intPart, 10) * 100 + parseInt(padded.slice(0, 2), 10)
  if (parseInt(padded[2], 10) >= 5) {
    cents += 1
  }
  return negative ? -cents : cents
}

export function mulCents(unitCents, quantity) {
  const safeCents = Number.isFinite(Number(unitCents)) ? Math.round(Number(unitCents)) : 0
  const safeQty = Number.isFinite(Number(quantity)) ? Math.max(0, Math.round(Number(quantity))) : 0
  return safeCents * safeQty
}

export function formatYuanFromCents(cents, { withSymbol = true } = {}) {
  const value = Number.isFinite(Number(cents)) ? Math.round(Number(cents)) : 0
  const sign = value < 0 ? '-' : ''
  const abs = Math.abs(value)
  const yuan = Math.floor(abs / 100)
  const fen = String(abs % 100).padStart(2, '0')
  return `${sign}${withSymbol ? '¥' : ''}${yuan}.${fen}`
}

export function formatYuan(value, { withSymbol = true } = {}) {
  return formatYuanFromCents(toCents(value), { withSymbol })
}
