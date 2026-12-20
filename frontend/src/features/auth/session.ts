const key = 'devcontext.access_token'
const changeEvent = 'devcontext:session'

export function readToken() {
  return localStorage.getItem(key)
}

export function setToken(token: string | null) {
  if (token === null) localStorage.removeItem(key)
  else localStorage.setItem(key, token)
  window.dispatchEvent(new Event(changeEvent))
}

export function subscribeSession(onChange: () => void) {
  const onStorage = (event: StorageEvent) => {
    if (event.key === key || event.key === null) onChange()
  }
  window.addEventListener('storage', onStorage)
  window.addEventListener(changeEvent, onChange)
  return () => {
    window.removeEventListener('storage', onStorage)
    window.removeEventListener(changeEvent, onChange)
  }
}
