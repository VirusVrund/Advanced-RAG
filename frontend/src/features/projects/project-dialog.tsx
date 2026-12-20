import { useEffect, useRef, useState } from 'react'
import { useIsMutating, useMutation, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '@/api/client'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { deleteProject, updateProject, type Project } from './api'
import { ProjectBadge } from './indexing-status'

export function ProjectDialog({ project, action, close, onDeleted }: { project: Project; action: 'edit' | 'delete'; close: () => void; onDeleted?: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [name, setName] = useState(project.name)
  const [description, setDescription] = useState(project.description ?? '')
  const cache = useQueryClient()
  const editing = action === 'edit'
  const { user_id: owner, id } = project
  const listKey = ['projects', owner]
  const mutationKey = ['project-action', owner, id, action]
  const pending = useIsMutating({ mutationKey, exact: true }) > 0
  const blocked = editing ? project.status === 'deleting' : project.status === 'processing'
  const deleteLabel = project.status === 'deleting' ? 'Retry Deletion' : 'Delete project'
  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])
  const save = useMutation({
    mutationKey, retry: false,
    mutationFn: async () => {
      if (editing) await updateProject(project.id, { name: name.trim(), description: description.trim() || null })
      else await deleteProject(project.id)
    },
    onSuccess: async () => {
      if (cache.getQueryData<{ id: string }>(['auth', 'me'])?.id !== owner) return
      if (!editing) {
        await cache.cancelQueries({ queryKey: listKey, exact: true })
        for (const group of ['project', 'ingestion-jobs', 'ingestion-job', 'indexed-files', 'conversations']) {
          cache.removeQueries({ queryKey: [group, owner, id] })
        }
        if (dialog.current?.isConnected) onDeleted?.()
        cache.setQueryData<Project[]>(listKey, rows => rows?.filter(row => row.id !== id))
      }
      if (dialog.current?.isConnected) close()
      await cache.invalidateQueries({ queryKey: listKey, exact: true })
    },
    onError: async () => {
      if (!editing && cache.getQueryData<{ id: string }>(['auth', 'me'])?.id === owner) {
        await Promise.all([listKey, ['project', owner, id], ['ingestion-jobs', owner, id]].map(queryKey =>
          cache.invalidateQueries({ queryKey, exact: true, refetchType: 'all' })))
      }
    },
  })

  return <dialog ref={dialog} aria-labelledby="project-action" onCancel={event => {
    event.preventDefault()
    if (!pending) close()
  }} className="fixed inset-0 m-auto w-[min(28rem,90vw)] rounded-xl border bg-card p-6 text-foreground backdrop:bg-black/65">
    <h2 id="project-action" className="mb-5 text-xl font-semibold">{editing ? 'Edit project' : deleteLabel}</h2>
    <form className="space-y-4" onSubmit={event => {
      event.preventDefault()
      if (!blocked && !cache.isMutating({ mutationKey, exact: true })) save.mutate()
    }}>
      {editing ? <>
        <label className="grid gap-2 text-sm">Project name<Input required maxLength={255} value={name} onChange={event => setName(event.target.value)} /></label>
        <label className="grid gap-2 text-sm">Description<textarea rows={4} className="rounded-md border bg-background p-2" value={description} onChange={event => setDescription(event.target.value)} /></label>
      </> : <div className="space-y-2 text-sm">
        <p className="break-words">Deleting <strong>{project.name}</strong> permanently removes:</p>
        <ul className="list-disc space-y-1 pl-5">
          <li>The stored {project.mode === 'code' ? 'repository' : 'document'}</li>
          <li>Indexed chunks and embeddings</li>
          <li>Conversations and branches</li>
          <li>Messages and citations</li>
          <li>Ingestion history</li>
        </ul>
        <p className="flex items-center gap-2">Last known status <ProjectBadge status={project.status} /></p>
      </div>}
      {save.error && <p role="alert" className="text-sm text-destructive">
        {!editing && save.error instanceof ApiError && save.error.status === 409
          ? 'Project activity is preventing deletion. Wait for ingestion, chat, or source operations to finish, then retry.'
          : !editing && save.error instanceof ApiError && save.error.status === 503
            ? 'Cleanup could not finish. Retry deletion to remove the remaining project data.'
            : save.error.message}
      </p>}
      <div className="flex justify-end gap-2">
        <Button type="button" variant="outline" disabled={pending} onClick={close}>Cancel</Button>
        <Button type="submit" variant={editing ? 'default' : 'destructive'} disabled={pending || blocked || (editing && !name.trim())}>
          {pending ? (editing ? 'Saving…' : 'Deleting…') : editing ? 'Save changes' : deleteLabel}
        </Button>
      </div>
    </form>
  </dialog>
}
