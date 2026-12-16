export function formatTokenCount(value: number | null | undefined): string {
  return value == null ? '未知' : `${value.toLocaleString('zh-CN')} Token`
}
