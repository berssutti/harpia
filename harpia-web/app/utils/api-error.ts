export const apiErrorMessage = (error: any, fallback: string): string => {
  const detail = error?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (typeof item === 'string') return item
        const message = typeof item?.msg === 'string' ? item.msg : ''
        const location = Array.isArray(item?.loc)
          ? item.loc.filter((part: unknown) => typeof part === 'string' || typeof part === 'number').join('.')
          : ''
        return message ? (location ? `${location}: ${message}` : message) : ''
      })
      .filter(Boolean)
    if (messages.length) return messages.join('; ')
  }
  return fallback
}
