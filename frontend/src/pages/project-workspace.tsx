import { useQuery } from '@tanstack/react-query'
import { Link, Navigate, useParams } from 'react-router'
import { ApiError } from '@/api/client'
import { Button } from '@/components/ui/button'
import { useAuth } from '@/features/auth/context'
import { WorkspacePanels } from '@/features/conversations/workspace-panels'
import { ProjectBadge, LoadingStatus } from '@/features/projects/indexing-status'
import { getProject } from '@/features/projects/ingestion'
import { WorkspaceSource } from '@/features/projects/workspace-source'
import { WorkspaceUpdates } from '@/features/projects/revision-controls'
import { AppHeader } from '@/layouts/authenticated-layout'

export default function ProjectWorkspace() {
  const { projectId = '' } = useParams()
  const { user } = useAuth()
  const detail = useQuery({
    queryKey: ['project', user?.id, projectId],
    queryFn: ({ signal }) => getProject(projectId, signal),
    retry: false, refetchInterval: 15000,
  })
  const project = detail.data
  if (detail.error || !project) {
    const missing = detail.error instanceof ApiError && [403, 404].includes(detail.error.status)
    return <><AppHeader /><main className="mx-auto max-w-2xl space-y-4 p-6">
      <Link className="text-sm text-primary" to="/dashboard">Back to dashboard</Link>
      {detail.error ? <>
        <p role="alert">{missing ? 'This project is unavailable to your account.' : detail.error.message}</p>
        {!missing && <Button variant="outline" onClick={() => void detail.refetch()}>Retry</Button>}
      </> : <LoadingStatus>Loading workspace…</LoadingStatus>}
    </main></>
  }
  if (project.status !== 'ready') return <Navigate replace to={`/projects/${projectId}`} />
  return <div className="flex h-dvh flex-col overflow-y-auto">
    <AppHeader />
    <main className="flex min-h-[28rem] flex-1 flex-col">
      <header className="border-b px-5 py-3">
        <nav aria-label="Project navigation" className="mb-2 flex gap-2 text-xs text-muted-foreground">
          <Link className="hover:text-primary" to="/dashboard">Dashboard</Link><span aria-hidden>/</span>
          <Link className="hover:text-primary" to={`/projects/${projectId}`}>Project details</Link>
        </nav>
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="break-all text-xl font-semibold tracking-tight">{project.name}</h1>
          <span className="font-mono text-xs capitalize text-muted-foreground">{project.mode}</span><ProjectBadge status={project.status} />
        </div>
      </header>
      <WorkspaceSource project={project} />
      <WorkspaceUpdates key={project.id} project={project} />
      <WorkspacePanels key={project.id} project={project} />
    </main>
  </div>
}
