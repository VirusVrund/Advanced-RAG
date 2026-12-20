import { readToken, setToken } from '@/features/auth/session'

export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown

  constructor(status: number, detail: unknown) {
    const fields = Array.isArray(detail)
      ? detail.map(issue => [issue.loc?.at(-1), issue.msg].filter(Boolean).join(': ')).join('. ')
      : ''
    super(typeof detail === 'string' ? detail : fields || 'The request could not be completed.')
    this.status = status
    this.detail = detail
  }
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE'
  body?: unknown
  authenticated?: boolean
  signal?: AbortSignal
  expectedStatus?: number
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const base = import.meta.env.VITE_API_BASE_URL?.replace(/\/+$/, '')
  if (!base) throw new Error('The API address is missing from the frontend configuration.')
  const headers = new Headers({ Accept: 'application/json' })
  const token = options.authenticated ? readToken() : null
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const body = options.body instanceof FormData ? options.body : JSON.stringify(options.body)
  if (typeof body === 'string') headers.set('Content-Type', 'application/json')
  let response: Response
  try {
    response = await fetch(base + path, {
      method: options.method ?? (options.body === undefined ? 'GET' : 'POST'),
      body,
      headers,
      signal: options.signal,
    })
  } catch (error) {
    if (options.signal?.aborted) throw error
    throw new Error('Unable to reach DevContext AI. Check your connection and try again.')
  }
  if (response.status === 401 && token && token === readToken()) setToken(null)
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    throw new ApiError(response.status, data?.detail)
  }
  if (options.expectedStatus !== undefined && response.status !== options.expectedStatus) {
    throw new ApiError(response.status, 'The server did not confirm completion of the request.')
  }
  return response.status === 204 ? undefined as T : response.json()
}
