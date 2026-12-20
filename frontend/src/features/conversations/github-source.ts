import type { Project } from '@/features/projects/api'
import { githubUrl } from '@/features/projects/source-validation'
import type { MessageSource } from './api'

export function githubSource(project: Project, source: MessageSource) {
  const revision = source.source_revision
  if (project.mode !== 'code' || !revision || !/^[a-f0-9]{40}(?:[a-f0-9]{24})?$/i.test(revision)) return null
  const parts = source.file_path.split('/')
  if (parts.some(part => !part || part === '.' || part === '..' || part.includes('\\'))) return null
  try {
    const base = githubUrl(project.source_location).replace(/\.git$/, '')
    const start = source.start_line
    const end = source.end_line
    const lines = start && start > 0 ? '#L' + start + (end && end > start ? '-L' + end : '') : ''
    return base + '/blob/' + revision + '/' + parts.map(encodeURIComponent).join('/') + lines
  } catch {
    return null
  }
}
