import { LoaderCircle } from 'lucide-react'
import type { Project } from './api'
import type { IngestionJob } from './ingestion'

const colors = { pending: 'text-muted-foreground', processing: 'text-primary', ready: 'text-emerald-300', failed: 'text-destructive', deleting: 'border-destructive/40 text-destructive' }

export function ProjectBadge({ status }: { status: Project['status'] }) {
  return <span className={`rounded-full border px-2 py-1 text-xs font-medium capitalize ${colors[status]}`}>{status}</span>
}

export function LoadingStatus({ children }: { children: string }) {
  return <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
    <LoaderCircle size={16} aria-hidden className="motion-safe:animate-spin" />{children}
  </p>
}

export function JobProgress({ job }: { job: IngestionJob }) {
  return <div className="space-y-2">
    <p className="text-sm capitalize">Job status · {job.status}</p>
    {job.total_files > 0 ? <>
      <progress aria-label="Files indexed" className="h-2 w-full accent-primary" max={job.total_files} value={job.processed_files} />
      <p className="text-sm">{job.processed_files} of {job.total_files} files processed</p>
    </> : <>
      <p className="text-sm">{job.processed_files} files processed</p>
      {(job.status === 'queued' || job.status === 'processing') && <LoadingStatus>Waiting for the file total…</LoadingStatus>}
    </>}
    {job.status === 'failed' && job.error_message && <p role="alert" className="text-sm text-destructive">{job.error_message}</p>}
  </div>
}
