import { ArrowUpRight, Code2, Ellipsis, FileText } from 'lucide-react'
import { Link } from 'react-router'
import { ActionsMenu } from '@/components/actions-menu'
import type { Project } from './api'
import { ProjectBadge } from './indexing-status'

const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' })

export function ProjectCard({ project, edit, remove }: { project: Project; edit: () => void; remove: () => void }) {
  const code = project.mode === 'code'
  const Icon = code ? Code2 : FileText
  return <article className="flex min-w-0 flex-col rounded-xl border bg-card">
    <div className="flex flex-1 flex-col p-5">
      <div className="flex items-center gap-2">
        <span className="grid size-10 place-items-center rounded-lg border bg-secondary text-primary"><Icon size={20} /></span>
        <span className="mr-auto font-mono text-xs text-muted-foreground">{code ? 'Code' : 'Documentation'}</span>
        <ActionsMenu label={`Options for ${project.name}`} trigger={<Ellipsis size={18} />} actions={[
          { label: 'Edit project', disabled: project.status === 'deleting', run: edit },
          { label: project.status === 'deleting' ? 'Retry Deletion' : 'Delete project', disabled: project.status === 'processing', run: remove },
        ]} />
      </div>
      <h2 className="mt-5 break-words text-xl font-semibold">{project.name}</h2>
      {project.description && <p className="mt-2 line-clamp-3 break-words text-sm text-muted-foreground">{project.description}</p>}
      <div className="mt-auto flex flex-wrap items-center gap-3 pt-6 text-xs">
        <ProjectBadge status={project.status} />
        <span className="text-muted-foreground">{project.source_type === 'github_repo' ? 'GitHub repository' : 'Uploaded file'}</span>
      </div>
    </div>
    <div className="flex flex-wrap items-center justify-between gap-3 border-t px-5 py-4">
      <time className="text-xs text-muted-foreground" dateTime={project.updated_at}>Updated {date.format(new Date(project.updated_at))}</time>
      <Link className="inline-flex items-center gap-1 text-sm font-medium text-primary hover:underline" to={`/projects/${project.id}`}>View project <ArrowUpRight size={14} /></Link>
    </div>
  </article>
}
