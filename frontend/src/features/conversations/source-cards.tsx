import type { RefObject } from 'react'
import type { Project } from '@/features/projects/api'
import { githubSource } from './github-source'
import type { MessageSource } from './api'

export function SourceCards({ sources, project, disclosure }: {
  sources: MessageSource[]; project: Project; disclosure: RefObject<HTMLDetailsElement | null>
}) {
  if (!sources.length) return null
  return <details ref={disclosure} className="mt-3 min-w-0 rounded-lg border bg-card px-3 py-2">
    <summary className="cursor-pointer text-sm font-medium">Sources ({sources.length})</summary>
    <ul className="mt-2 grid gap-2">{sources.map(source => {
      const url = githubSource(project, source)
      return <li key={source.id} id={'source-' + source.id} tabIndex={-1}
        className="min-w-0 rounded border bg-background p-2 text-xs focus:outline-ring">
        <div className="flex flex-wrap items-baseline gap-2">
          {source.reference && <span className="font-mono text-primary">[{source.reference}]</span>}
          <span className="min-w-0 font-mono [overflow-wrap:anywhere]">{source.file_path}</span>
        </div>
        <p className="break-all text-muted-foreground">{source.source_revision ? 'Cited revision ? ' + source.source_revision : 'Original revision unknown'}</p>
        {source.page_number != null && <p>Page {source.page_number}</p>}
        {source.start_line != null && <p>Line {source.start_line}{source.end_line && source.end_line !== source.start_line ? '–' + source.end_line : ''}</p>}
        {project.mode === 'code' && (url
          ? <a href={url} target="_blank" rel="noopener noreferrer" className="text-primary underline">View on GitHub</a>
          : <p className="text-muted-foreground">Exact revision navigation unavailable.</p>)}
      </li>
    })}</ul>
  </details>
}
