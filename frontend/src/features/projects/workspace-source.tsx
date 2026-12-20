import { ExternalLink, FileText, GitCommitHorizontal } from 'lucide-react'
import type { Project } from './api'
import { githubUrl } from './source-validation'

function repositoryPath(location: string) {
  try {
    return new URL(githubUrl(location)).pathname.replace(/\.git$/, '')
  } catch {
    return null
  }
}

export function WorkspaceSource({ project }: { project: Project }) {
  if (project.mode === 'documentation') {
    const filename = project.source_location.split('/').pop()
    return <section aria-label="Document source" className="flex flex-wrap items-center gap-2 border-b px-5 py-3 text-sm">
      <FileText size={16} /> Stored document
      <span className="break-all font-mono text-xs text-muted-foreground">{filename || 'Filename unavailable'}</span>
      {project.source_revision && <span title={project.source_revision} className="font-mono text-xs">Revision {project.source_revision.slice(0, 12)}</span>}
    </section>
  }
  const path = repositoryPath(project.source_location)
  if (!path) return <p className="border-b px-5 py-3 text-sm">Repository URL unavailable.</p>
  const sha = project.source_revision
  const revision = sha && /^[a-f0-9]{40}$/i.test(sha) ? sha : null
  const links = [
    ['View on GitHub', 'https://github.com' + path + (revision ? '/tree/' + revision : '')],
    ['Explore with GitDiagram', 'https://gitdiagram.com' + path],
    ['View with Gitingest', 'https://gitingest.com' + path],
  ]
  return <nav aria-label="Repository exploration" className="flex flex-wrap items-center gap-2 border-b px-5 py-3">
    {revision && <span title={revision} className="mr-1 inline-flex items-center gap-1 font-mono text-xs text-muted-foreground"><GitCommitHorizontal size={15} />{revision.slice(0, 8)}</span>}
    {links.map(([label, href]) => <a key={label} href={href} target="_blank" rel="noopener noreferrer"
      className="inline-flex items-center gap-2 rounded-md border bg-card px-2.5 py-1.5 text-xs hover:bg-secondary">{label}<ExternalLink size={12} aria-hidden /></a>)}
    <p className="text-xs text-muted-foreground">GitDiagram and Gitingest may show a different revision.</p>
  </nav>
}
