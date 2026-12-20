import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft } from 'lucide-react'
import { Link, useNavigate, useParams } from 'react-router'
import { Button } from '@/components/ui/button'
import { useAuth } from '@/features/auth/context'
import { activeJob, connectedSource, getJob, getProject, listJobs, startJob, type IngestionJob } from '@/features/projects/ingestion'
import { JobProgress, LoadingStatus, ProjectBadge } from '@/features/projects/indexing-status'
import { RevisionControls } from '@/features/projects/revision-controls'
import { SourceRecovery } from '@/features/projects/source-recovery'
import { ProjectDialog } from '@/features/projects/project-dialog'

function ReadError({ error, retry }: { error: Error; retry: () => void }) {
  return <div className="space-y-2"><p role="alert" className="text-destructive">{error.message}</p>
    <Button variant="outline" onClick={retry}>Retry</Button></div>
}

export function ProjectDetail() {
  const { projectId = '' } = useParams()
  const { user } = useAuth()
  return <ProjectView key={projectId} id={projectId} owner={user!.id} />
}

function ProjectView({ id, owner }: { id: string; owner: string }) {
  const [confirmDelete, setConfirmDelete] = useState(false)
  const navigate = useNavigate()
  const cache = useQueryClient()
  const detailKey = ['project', owner, id]
  const historyKey = ['ingestion-jobs', owner, id]
  const detail = useQuery({ queryKey: detailKey, queryFn: ({ signal }) => getProject(id, signal) })
  const project = detail.data
  const history = useQuery({
    queryKey: historyKey, queryFn: ({ signal }) => listJobs(id, signal), enabled: !!project,
    refetchInterval: query => query.state.data?.some(j => j.cleanup_pending) ? 5000 : false,
  })
  const latest = history.data?.find(job => activeJob(job)) ?? history.data?.[0]
  const tracked = useQuery({
    queryKey: ['ingestion-job', owner, id, latest?.id],
    queryFn: ({ signal }) => getJob(id, latest!.id, signal),
    enabled: !!latest && activeJob(latest),
    initialData: latest,
    refetchInterval: query => activeJob(query.state.data ?? latest) ? 2000 : false,
    refetchIntervalInBackground: true,
    retry: false,
  })
  const job = activeJob(latest) ? tracked.data ?? latest : latest
  const jobStatus = job?.status
  const jobId = job?.id
  useEffect(() => {
    if (!jobId) return
    void cache.invalidateQueries({ queryKey: ['project', owner, id] })
    void cache.invalidateQueries({ queryKey: ['projects', owner] })
    if (jobStatus === 'completed') void cache.invalidateQueries({ queryKey: ['indexed-files', owner, id] })
    if (jobStatus === 'completed' || jobStatus === 'failed') {
      void cache.invalidateQueries({ queryKey: ['ingestion-jobs', owner, id] })
    }
  }, [cache, id, owner, jobId, jobStatus])

  async function refresh() {
    await Promise.all([detailKey, historyKey, ['projects', owner]].map(queryKey => cache.invalidateQueries({ queryKey })))
  }
  const start = useMutation({
    mutationFn: () => startJob(id),
    retry: false,
    onSuccess: async queued => {
      await cache.cancelQueries({ queryKey: historyKey })
      cache.setQueryData<IngestionJob[]>(historyKey, (rows = []) => [queued, ...rows.filter(row => row.id !== queued.id)])
    },
    onSettled: refresh,
  })

  if (detail.error && !(confirmDelete && project)) return <ReadError error={detail.error} retry={() => void detail.refetch()} />
  if (!project) return <LoadingStatus>Loading project…</LoadingStatus>
  const busy = activeJob(job) || project.status === 'processing'
  const ready = project.status === 'ready'
  const connected = connectedSource(project)
  const eligible = (project.status === 'pending' || project.status === 'failed') && !busy
    && !history.data?.some(row => row.status === 'completed') && jobStatus !== 'completed'
  const canStart = eligible && connected && history.isSuccess && !start.isPending
  return <section className="mx-auto max-w-3xl space-y-6">
    <Link to="/dashboard" className="inline-flex items-center gap-2 text-sm text-muted-foreground hover:text-primary"><ArrowLeft size={15} />Your Projects</Link>
    <div className="flex flex-wrap items-center gap-3"><h1 className="break-all text-3xl font-semibold">{project.name}</h1><ProjectBadge status={project.status} /></div>
    {project.description && <p className="break-words text-muted-foreground">{project.description}</p>}
      {project.status === 'deleting' ? <p role="status" className="rounded-xl border bg-card p-5 text-sm">
        Project deletion has started. Retry deletion to finish any remaining cleanup.
      </p> : <div className="space-y-4 rounded-xl border bg-card p-6">
        <h2 className="text-xl font-semibold">Project source</h2>
        <dl className="grid gap-3 text-sm sm:grid-cols-[10rem_1fr]">
          <dt className="text-muted-foreground">Mode</dt><dd className="capitalize">{project.mode}</dd>
          <dt className="text-muted-foreground">Source type</dt><dd>{project.source_type === 'github_repo' ? 'GitHub repository' : 'Uploaded document'}</dd>
          <dt className="text-muted-foreground">Connection</dt><dd>{connected ? 'Connected' : 'Awaiting connection'}</dd>
          {project.source_location && <><dt className="text-muted-foreground">Source location</dt><dd className="break-all font-mono">{project.source_location}</dd></>}
          {project.source_revision && <><dt className="text-muted-foreground">{ready ? 'Indexed revision' : 'Source revision'}</dt><dd className="break-all font-mono">{project.source_revision}</dd></>}
        </dl>
        {!connected && project.status === 'pending' && eligible && history.isSuccess && <SourceRecovery project={project} refresh={refresh} />}
      </div>}
      {project.status !== 'deleting' &&
      <div className="space-y-4 rounded-xl border bg-card p-6">
        <h2 className="text-xl font-semibold">{job && job.kind !== 'initial' ? 'Index update' : 'Initial indexing'}</h2>
        {history.isPending && <LoadingStatus>Loading indexing history…</LoadingStatus>}
        {history.error && <ReadError error={history.error} retry={() => void history.refetch()} />}
        {job && <JobProgress job={job} />}
        {tracked.error && activeJob(latest) && <ReadError error={tracked.error} retry={() => void tracked.refetch()} />}
        {busy && !job && history.isSuccess && <p>No active job was found. <button className="underline" onClick={() => void refresh()}>Refresh status</button></p>}
        {ready && <RevisionControls key={project.source_revision ?? id} project={project} busy={busy || !history.isSuccess} job={job} jobs={history.data ?? []} refresh={refresh} />}
        {start.error && <p role="alert" className="text-destructive">{start.error.message}</p>}
        {ready ? <Link className="inline-block rounded-lg bg-primary px-4 py-2 text-sm font-semibold text-primary-foreground" to={`/projects/${id}/workspace`}>Open Workspace</Link>
          : <Button disabled={!canStart} onClick={() => { if (canStart) start.mutate() }}>
            {start.isPending ? 'Requesting indexing…' : busy ? 'Indexing in progress' : project.status === 'failed' ? 'Retry indexing' : 'Start Indexing'}
          </Button>}
      </div>}
      <Button variant="destructive" disabled={busy || start.isPending} onClick={() => setConfirmDelete(true)}>
        {project.status === 'deleting' ? 'Retry Deletion' : 'Delete project'}
      </Button>
      {confirmDelete && <ProjectDialog project={project} action="delete" close={() => setConfirmDelete(false)}
        onDeleted={() => void navigate('/dashboard', { replace: true })} />}
  </section>
}
