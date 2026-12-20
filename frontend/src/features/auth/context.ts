import { createContext, useContext } from 'react'
import { request } from '@/api/client'
import { setToken } from './session'

export interface User {
  id: string
  username: string
  email: string
  created_at: string
}
interface Credentials { email: string; password: string }

export function register(data: Credentials & { username: string }) {
  return request<User>('/auth/register', { body: data })
}

export async function login(data: Credentials) {
  const result = await request<{ access_token: string; token_type: string }>('/auth/login', { body: data })
  setToken(result.access_token)
}

export const AuthContext = createContext<{
  user?: User
  checking: boolean
  error: Error | null
  retry: () => void
  login: typeof login
  logout: () => void
} | null>(null)

export function useAuth() {
  const value = useContext(AuthContext)
  if (!value) throw new Error('AuthProvider is required.')
  return value
}
