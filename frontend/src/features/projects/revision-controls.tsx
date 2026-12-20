import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { request } from '@/api/client'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { Project } from './api'
import { activeJob, listJobs, type IngestionJob } from './ingestion'
import { JobProgress } from './indexing-status'
import { validateContent, uploadLimitMiB } from './source-validation'

export function WorkspaceUpdates({ project }: { project: Project }) {
  const [open, setOpen] = useState(false)
  const cache = useQueryClient()
  const owner = project.user_id
  const id = project.id
  const historyKey = ['ingestion-jobs', owner, id]
  const history = useQuery({
    queryKey: historyKey, enabled: open, queryFn: ({ signal }) => listJobs(id, signal),
    refetchInterval: query => open && query.state.data?.some(job => activeJob(job) || job.cleanup_pending) ? 2000 : false,
  })
  const job = history.data?.find(activeJob) ?? history.data?.[0]
  const activated = job?.kind !== 'initial' && job?.status === 'completed' ? job.id : null
  useEffect(() => {
    if (!activated) return
    for (const queryKey of [['project', owner, id], ['projects', owner], ['indexed-files', owner, id]]) {
      void cache.invalidateQueries({ queryKey })
    }
  }, [activated, owner, id, cache])
  return <details className="max-h-[35dvh] overflow-auto border-b px-5 py-2 text-sm"
    onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer font-medium">Source updates</summary>
    {open && <div className="space-y-2 py-2">
      {history.isPending && <p role="status">Loading update history…</p>}
      {history.error && <p role="alert">{history.error.message} <Button size="xs" onClick={() => void history.refetch()}>Retry</Button></p>}
      {job && job.kind !== 'initial' && <JobProgress job={job} />}
      <RevisionControls key={project.source_revision} project={project} job={job} jobs={history.data ?? []}
        busy={!history.isSuccess || activeJob(job)} refresh={async () => { await history.refetch() }} />
    </div>}
  </details>
}

export function RevisionControls({ project, busy, job, jobs, refresh }: {
  project: Project; busy: boolean; job?: IngestionJob; jobs: IngestionJob[]; refresh: () => Promise<void>
}) {
  const base = `/projects/${project.id}/updates`
  const [file, setFile] = useState<File | null>(null)
  const [notice, setNotice] = useState('')
  const check = useMutation({
    mutationFn: () => request<{ latest_revision: string; update_available: boolean }>(base + '/availability', { authenticated: true }),
  })
  const submit = useMutation({
    retry: false,
    mutationFn: async () => {
      let body: FormData | undefined
      if (project.mode === 'documentation') {
        if (!file) throw new Error('Choose a replacement PDF or TXT file.')
        await validateContent(file)
        body = new FormData()
        body.append('file', file)
      }
      return request<IngestionJob | undefined>(base + (body ? '/document' : '/sync'),
        { authenticated: true, method: 'POST', body })
    },
    onSuccess: result => {
      check.reset()
      setNotice(result ? '' : 'The indexed source is already up to date.')
    },
    onSettled: refresh,
  })
  const recovery = useMutation({
    retry: false,
    mutationFn: (id: string) => request(base + '/' + id + '/recover', { authenticated: true, method: 'POST' }),
    onSettled: refresh,
  })
  const disabled = busy || check.isPending || submit.isPending
  const retry = job?.kind !== 'initial' && job?.status === 'failed'
  return <div className="space-y-3 border-t pt-3 text-sm">
    {project.mode === 'code' ? <>
      <Button disabled={disabled} variant="outline" onClick={() => { setNotice(''); check.mutate() }}>
        {check.isPending ? 'Checking…' : 'Check for Updates'}
      </Button>
      {check.data && <p role="status">{check.data.update_available
        ? 'New revision available · ' + check.data.latest_revision : 'Repository is up to date.'}</p>}
      {(check.data?.update_available || retry) && <Button disabled={disabled} onClick={() => submit.mutate()}>Sync and Reindex</Button>}
    </> : <>
      <label className="grid gap-2">Replacement PDF or TXT (up to {uploadLimitMiB} MiB)
        <Input type="file" accept=".pdf,.txt" disabled={disabled} onChange={e => { setNotice(''); setFile(e.target.files?.[0] ?? null) }} />
      </label>
      <Button variant="outline" disabled={disabled || !file} onClick={() => {
        if (file && window.confirm(`Replace the active document with ${file.name} after successful indexing?`)) submit.mutate()
      }}>Replace Document</Button>
    </>}
    {activeJob(job) && <p role="status">The current revision remains available in the workspace during this update.</p>}
    {jobs.filter(row => row.cleanup_pending).map(row => <p key={row.id}>Revision cleanup pending.{' '}
      <Button size="xs" variant="outline" disabled={recovery.isPending} onClick={() => recovery.mutate(row.id)}>Retry cleanup</Button>
    </p>)}
    {job && activeJob(job) && job.kind !== 'initial' && <Button size="xs" variant="outline" disabled={recovery.isPending}
      onClick={() => recovery.mutate(job.id)}>Recover interrupted update</Button>}
    {notice && <p role="status">{notice}</p>}
    {(check.error || submit.error || recovery.error) && <p role="alert" className="text-destructive">{(submit.error || recovery.error || check.error)?.message}</p>}
  </div>
}
