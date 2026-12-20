import { useState } from 'react'
import { useIsMutating, useMutation, useQueries, useQueryClient } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, Ellipsis, GitBranch, Plus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ActionsMenu } from '@/components/actions-menu'
import { conversationApi, conversationKey, type Conversation } from './api'

export function ConversationSidebar({ owner, project, rows, selected, parentId, select }: {
  owner: string; project: string; rows: Conversation[]; selected: string | null; parentId?: string | null; select: (id: string | null) => void
}) {
  const cache = useQueryClient()
  const key = conversationKey(owner, project)
  const api = conversationApi(project)
  const [edit, setEdit] = useState<string | null>(null)
  const [title, setTitle] = useState('')
  const [expanded, setExpanded] = useState<string[]>([])
  const activeBranch = parentId ? selected : null
  const [previousBranch, setPreviousBranch] = useState<string | null>(null)
  if (previousBranch !== activeBranch) {
    setPreviousBranch(activeBranch)
    if (parentId && !expanded.includes(parentId)) setExpanded([...expanded, parentId])
  }
  const parents = rows.filter(row => expanded.includes(row.id))
  const queries = useQueries({ queries: parents.map(parent => ({
    queryKey: [...key, parent.id, 'branches'],
    queryFn: ({ signal }: { signal: AbortSignal }) => api.branches(parent.id, signal),
  })) })
  const children = new Map(parents.map((parent, index) => [parent.id, queries[index]]))
  type Action = { kind: 'create' } | { kind: 'rename' | 'delete'; id: string; parent: string | null }
  const mutation = useMutation({
    mutationFn: async (action: Action) => {
      if (action.kind === 'create') return api.create()
      if (action.kind === 'rename') return api.rename(action.id, title.trim())
      await api.remove(action.id)
    },
    onSuccess: (result, action) => {
      if (cache.getQueryData<{ id: string }>(['auth', 'me'])?.id !== owner) return
      const listKey = action.kind !== 'create' && action.parent ? [...key, action.parent, 'branches'] : key
      if (action.kind === 'delete') {
        for (const child of cache.getQueryData<Conversation[]>([...key, action.id, 'branches']) ?? []) {
          cache.removeQueries({ queryKey: [...key, child.id] })
        }
        cache.removeQueries({ queryKey: [...key, action.id] })
        cache.setQueryData<Conversation[]>(listKey, rows => rows?.filter(row => row.id !== action.id))
      } else if (result) {
        cache.setQueryData([...key, result.id, 'detail'], result)
        cache.setQueryData<Conversation[]>(listKey, (rows = []) => [result, ...rows.filter(row => row.id !== result.id)])
      }
      void cache.invalidateQueries({ queryKey: listKey, exact: true })
    },
  })
  const activeChats = useIsMutating({ mutationKey: key })
  function renderRow(row: Conversation) {
    return edit === row.id ? <form className="space-y-1" onSubmit={e => {
        e.preventDefault()
        if (title.trim() && !mutation.isPending) mutation.mutate({ kind: 'rename', id: row.id, parent: row.parent_conversation_id }, { onSuccess: () => setEdit(null) })
      }}>
        <Input autoFocus aria-label="Conversation title" value={title} maxLength={255} required onChange={e => setTitle(e.target.value)} />
        <Button type="submit" size="sm" disabled={!title.trim() || mutation.isPending}>Save</Button>
        <Button size="sm" type="button" variant="ghost" onClick={() => setEdit(null)}>Cancel</Button>
      </form> : <div className={`flex items-center rounded-md ${row.id === selected ? 'bg-secondary text-primary' : ''}`}>
        {row.parent_conversation_id ? <GitBranch size={14} aria-label="Branch" /> :
          <button type="button" aria-label={'Show branches for ' + (row.title || 'untitled conversation')} aria-expanded={expanded.includes(row.id)}
            className="p-1" onClick={() => setExpanded(ids => ids.includes(row.id) ? ids.filter(id => id !== row.id) : [...ids, row.id])}>
            {expanded.includes(row.id) ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          </button>}
        <button className="min-w-0 flex-1 truncate p-2 text-left text-sm" aria-current={row.id === selected ? 'page' : undefined}
          onClick={() => select(row.id)}>{row.title || 'Untitled conversation'}</button>
        <ActionsMenu label={`Options for ${row.title || 'untitled conversation'}`} trigger={<Ellipsis size={16} />} actions={[
          { label: 'Rename', disabled: mutation.isPending, run: () => { setTitle(row.title ?? ''); setEdit(row.id) } },
          { label: 'Delete', disabled: mutation.isPending || (activeChats > 0 && cache.isMutating({ mutationKey: [...key, row.id, 'chat'] }) > 0), run: () => {
            if (window.confirm(row.parent_conversation_id ? 'Delete this branch and its messages?' : 'Delete this conversation, its messages, and all associated branches?')) {
              mutation.mutate({ kind: 'delete', id: row.id, parent: row.parent_conversation_id }, { onSuccess: () => {
                const current = new URLSearchParams(window.location.search).get('conversation')
                if (current === row.id || (current === selected && parentId === row.id)) select(row.parent_conversation_id)
              } })
            }
          } },
        ]} />
      </div>
  }
  return <>
    <Button disabled={mutation.isPending} variant="outline" className="w-full" onClick={() => mutation.mutate({ kind: 'create' }, {
      onSuccess: result => { if (result) select(result.id) },
    })}><Plus size={14} />New Conversation</Button>
    {mutation.error && <p role="alert" className="mt-2 text-sm text-destructive">{mutation.error.message}</p>}
    <ul className="mt-4 space-y-1">{rows.map(row => {
      const branches = children.get(row.id)
      return <li key={row.id}>{renderRow(row)}
        {branches && <div className="ml-3 border-l pl-2 text-sm">
          {branches.isPending && <p role="status">Loading branches…</p>}
          {branches.error && <p role="alert">{branches.error.message} <Button size="xs" onClick={() => void branches.refetch()}>Retry</Button></p>}
          {branches.isSuccess && !branches.data.length && <p className="p-2 text-muted-foreground">No branches yet.</p>}
          <ul>{branches.data?.map(child => <li key={child.id}>{renderRow(child)}</li>)}</ul>
        </div>}
      </li>
    })}</ul>
  </>
}
