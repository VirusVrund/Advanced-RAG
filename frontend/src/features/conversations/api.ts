import { request } from '@/api/client'

export interface Conversation {
  id: string
  project_id: string
  title: string | null
  parent_conversation_id: string | null
  parent_message_id: string | null
  created_at: string
  updated_at: string
}

export interface MessageSource {
  source_revision: string | null
  reference: string | null
  id: string
  message_id: string
  chunk_id: string
  file_path: string
  start_line: number | null
  end_line: number | null
  page_number: number | null
  relevance_score: number | null
}

export interface Message {
  coverage_status: CoverageStatus | null
  id: string
  conversation_id: string
  role: 'user' | 'assistant'
  content: string
  created_at: string
  sources: MessageSource[]
}

export interface Citation extends MessageSource { reference: string }
export type CoverageStatus = 'sufficient' | 'partial' | 'missing'
export interface ChatResponse {
  user_message: Message
  assistant_message: Message
  citations: Citation[]
  coverage_status: CoverageStatus
}

export function conversationApi(project: string) {
  const base = `/projects/${project}/conversations`
  const auth = { authenticated: true }
  return {
    list: (signal: AbortSignal) => request<Conversation[]>(base, { ...auth, signal }),
    detail: (id: string, signal: AbortSignal) => request<Conversation>(`${base}/${encodeURIComponent(id)}`, { ...auth, signal }),
    branches: (parent: string, signal: AbortSignal) => request<Conversation[]>(`${base}/${parent}/branches`, { ...auth, signal }),
    branch: (parent: string, anchor: string, title: string | null) =>
      request<Conversation>(`${base}/${parent}/branches`, { ...auth, body: { parent_message_id: anchor, title } }),
    message: (parent: string, anchor: string, signal: AbortSignal) =>
      request<Message>(`${base}/${parent}/messages/${anchor}`, { ...auth, signal }),
    create: () => request<Conversation>(base, { ...auth, body: {} }),
    rename: (id: string, title: string) => request<Conversation>(`${base}/${id}`, { ...auth, method: 'PATCH', body: { title } }),
    remove: (id: string) => request<void>(`${base}/${id}`, { ...auth, method: 'DELETE' }),
    messages: (id: string, signal: AbortSignal) => request<Message[]>(`${base}/${id}/messages`, { ...auth, signal }),
    chat: (id: string, question: string, filePath?: string) =>
      request<ChatResponse>(`${base}/${id}/chat`, { ...auth, body: { question, file_path: filePath } }),
  }
}

export const conversationKey = (owner: string, project: string) => ['conversations', owner, project] as const
