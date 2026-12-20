import { useState } from 'react'
import { useIsMutating, useMutation, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { conversationApi, conversationKey, type Conversation } from './api'

export function BranchAction({ owner, parent, anchor, select }: {
  owner: string; parent: Conversation; anchor: string; select: (id: string) => void
}) {
  const [editing, setEditing] = useState(false)
  const [title, setTitle] = useState('')
  const cache = useQueryClient()
  const root = conversationKey(owner, parent.project_id)
  const mutationKey = [...root, parent.id, 'create-branch', anchor]
  const pending = useIsMutating({ mutationKey, exact: true }) > 0
  const create = useMutation({
    mutationKey, retry: false,
    mutationFn: () => conversationApi(parent.project_id).branch(parent.id, anchor, title.trim() || null),
    onSuccess: branch => {
      if (cache.getQueryData<{ id: string }>(['auth', 'me'])?.id !== owner) return
      cache.setQueryData([...root, branch.id, 'detail'], branch)
      void cache.invalidateQueries({ queryKey: [...root, parent.id, 'branches'], exact: true })
      void cache.invalidateQueries({ queryKey: root, exact: true })
    },
  })
  if (!editing) return <Button size="sm" variant="ghost" disabled={pending} onClick={() => setEditing(true)}>Create Branch</Button>
  return <form className="my-2 grid max-w-sm gap-2" onSubmit={event => {
    event.preventDefault()
    if (!cache.isMutating({ mutationKey, exact: true })) create.mutate(undefined, { onSuccess: branch => select(branch.id) })
  }}>
    <label className="grid gap-1 text-sm">Branch title (optional)
      <Input autoFocus maxLength={255} value={title} disabled={pending} onChange={e => setTitle(e.target.value)} />
    </label>
    {create.error && <p role="alert" className="text-sm text-destructive">{create.error.message}</p>}
    <div className="flex gap-2"><Button type="submit" size="sm" disabled={pending}>{pending ? 'Creating…' : 'Create Branch'}</Button>
      <Button type="button" size="sm" variant="ghost" disabled={pending} onClick={() => setEditing(false)}>Cancel</Button></div>
  </form>
}
