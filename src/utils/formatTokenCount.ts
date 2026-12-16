const compactTokens = new Intl.NumberFormat('en-US', {
  notation: 'compact',
  maximumFractionDigits: 2,
})
const exactTokens = new Intl.NumberFormat('zh-CN')

export function formatTokenCount(value: number | null | undefined, exact = false): string {
  if (value == null) return '未知'
  const format = exact ? exactTokens : compactTokens
  return `${format.format(value)} Token`
}
