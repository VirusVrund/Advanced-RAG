import { request } from '@/api/client'

export interface Project {
  id: string
  user_id: string
  name: string
  description: string | null
  mode: 'code' | 'documentation'
  source_type: 'github_repo' | 'uploaded_file'
  source_location: string
  source_revision: string | null
  status: 'pending' | 'processing' | 'ready' | 'failed' | 'deleting'
  created_at: string
  updated_at: string
}

export type ProjectUpdate = Partial<Pick<Project, 'name' | 'description'>>

export type ProjectCreate = Pick<Project, 'name' | 'description' | 'source_location'> & (
  | { mode: 'code'; source_type: 'github_repo' }
  | { mode: 'documentation'; source_type: 'uploaded_file' }
)

export const createProject = (body: ProjectCreate) =>
  request<Project>('/projects', { authenticated: true, method: 'POST', body })

export const connectRepository = (id: string) =>
  request<Project>(`/projects/${id}/connect-github`, { authenticated: true, method: 'POST' })

export function uploadDocument(id: string, file: File) {
  const body = new FormData()
  body.append('file', file)
  return request<Project>(`/projects/${id}/upload`, { authenticated: true, method: 'POST', body })
}

export const listProjects = (signal: AbortSignal) =>
  request<Project[]>('/projects', { authenticated: true, signal })

export interface IndexedFile {
  file_path: string
  language: string | null
  file_category: string | null
}

export const indexedFilesKey = (owner: string, project: string) =>
  ['indexed-files', owner, project] as const

export const listIndexedFiles = (project: string, signal: AbortSignal) =>
  request<IndexedFile[]>(`/projects/${project}/files`, { authenticated: true, signal })

export const updateProject = (id: string, body: ProjectUpdate) =>
  request<Project>(`/projects/${id}`, { authenticated: true, method: 'PATCH', body })

export const deleteProject = (id: string) =>
  request<void>(`/projects/${id}`, { authenticated: true, method: 'DELETE', expectedStatus: 204 })
