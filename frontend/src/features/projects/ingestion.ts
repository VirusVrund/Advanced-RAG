import { request } from '@/api/client'
import type { Project } from './api'

export interface IngestionJob {
  id: string
  project_id: string
  status: 'queued' | 'processing' | 'completed' | 'failed'
  kind: 'initial' | 'sync' | 'replacement'
  target_revision: string | null
  cleanup_pending: boolean
  total_files: number
  processed_files: number
  error_message: string | null
  started_at: string | null
  completed_at: string | null
  created_at: string
}

export const activeJob = (job?: IngestionJob) => job?.status === 'queued' || job?.status === 'processing'

export function connectedSource(project: Project) {
  if (project.mode === 'code') return project.source_type === 'github_repo' && !!project.source_revision
  const prefix = `storage://${project.user_id}/${project.id}/`
  return project.source_type === 'uploaded_file' && project.source_location.startsWith(prefix)
    && /^[0-9a-f]{32}\.(pdf|txt)$/.test(project.source_location.slice(prefix.length))
}

export const getProject = (id: string, signal: AbortSignal) =>
  request<Project>(`/projects/${id}`, { authenticated: true, signal })

export const listJobs = (id: string, signal: AbortSignal) =>
  request<IngestionJob[]>(`/projects/${id}/ingestion-jobs`, { authenticated: true, signal })

export const getJob = (id: string, job: string, signal: AbortSignal) =>
  request<IngestionJob>(`/projects/${id}/ingestion-jobs/${job}`, { authenticated: true, signal })

export const startJob = (id: string) =>
  request<IngestionJob>(`/projects/${id}/ingest`, { authenticated: true, method: 'POST' })
