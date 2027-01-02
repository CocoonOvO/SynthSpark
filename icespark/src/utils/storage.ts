export function hasLocalStorage(): boolean {
  if (typeof window !== 'undefined') return true
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  return Boolean(descriptor && 'value' in descriptor && descriptor.value)
}
