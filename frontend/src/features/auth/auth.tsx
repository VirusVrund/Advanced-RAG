import { useEffect, useState, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { request } from '@/api/client'
import { AuthContext, login, type User } from './context'
import { readToken, setToken, subscribeSession } from './session'

export function AuthProvider({ children }: { children: ReactNode }) {
  const client = useQueryClient()
  const [token, updateToken] = useState(readToken)
  useEffect(() => {
    const sync = () => {
      client.clear()
      updateToken(readToken())
    }
    const unsubscribe = subscribeSession(sync)
    if (readToken() !== token) sync()
    return unsubscribe
  }, [client, token])
  const me = useQuery({
    queryKey: ['auth', 'me'],
    queryFn: ({ signal }) => request<User>('/auth/me', { authenticated: true, signal }),
    enabled: Boolean(token),
    retry: false,
  })
  return <AuthContext.Provider value={{
    user: token ? me.data : undefined,
    checking: Boolean(token) && me.isPending,
    error: token ? me.error : null,
    retry: () => { void me.refetch() },
    login,
    logout: () => setToken(null),
  }}>{children}</AuthContext.Provider>
}
