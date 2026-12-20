import { lazy, Suspense, useState, type CSSProperties } from 'react'
import { GitBranch, Network, PanelLeft } from 'lucide-react'
import { useSearchParams } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { conversationApi, conversationKey } from './api'
import { ChatPanel } from './chat-panel'
import { BranchContext } from './branch-context'
import { ConversationSidebar } from './sidebar'
import type { Project } from '@/features/projects/api'
import { Button } from '@/components/ui/button'

const minWidth = 200
const maxWidth = 400
const ConversationGraph = lazy(() => import('./conversation-graph'))

export function WorkspacePanels({ project }: { project: Project }) {
  const [params, setParams] = useSearchParams()
  const selected = params.get('conversation')
  const list = useQuery({
    queryKey: conversationKey(project.user_id, project.id),
    queryFn: ({ signal }) => conversationApi(project.id).list(signal),
  })
  const rows = list.data ?? []
  const root = rows.find(row => row.id === selected)
  const detail = useQuery({
    queryKey: [...conversationKey(project.user_id, project.id), selected, 'detail'],
    queryFn: ({ signal }) => conversationApi(project.id).detail(selected!, signal),
    enabled: !!selected && !root, retry: false,
  })
  const active = root ?? (selected && !detail.error ? detail.data : undefined)
  function select(id: string | null, anchor?: string) {
    setParams(previous => {
      const next = new URLSearchParams(previous)
      if (id) next.set('conversation', id)
      else next.delete('conversation')
      if (anchor) next.set('message', anchor)
      else next.delete('message')
      return next
    })
    if (id && !window.matchMedia('(min-width: 768px)').matches) setOpen(false)
  }
  const [open, setOpen] = useState(() => window.matchMedia('(min-width: 768px)').matches)
  const [width, setWidth] = useState(260)
  const [graphOpen, setGraphOpen] = useState(false)
  const resize = (next: number) => setWidth(Math.min(maxWidth, Math.max(minWidth, next)))
  return <div className="flex min-h-0 flex-1 flex-col md:flex-row" style={{ '--sidebar-width': width + 'px' } as CSSProperties}>
    {open && <aside id="conversation-sidebar" aria-label="Conversation sidebar"
      className="max-h-44 shrink-0 overflow-y-auto border-b bg-card p-4 md:max-h-none md:w-(--sidebar-width) md:border-b-0">
      <h2 className="mb-3 text-sm font-semibold">Conversations</h2>
      <Button className="mb-2 w-full" variant="outline" aria-haspopup="dialog" onClick={() => setGraphOpen(true)}>
        <Network size={15} />Conversation Graph
      </Button>
      {list.isPending && <p role="status">Loading conversations…</p>}
      {list.error && <p role="alert">{list.error.message} <Button onClick={() => void list.refetch()}>Retry</Button></p>}
      <ConversationSidebar owner={project.user_id} project={project.id} rows={rows} selected={selected} parentId={active?.parent_conversation_id} select={select} />
      {list.isSuccess && !rows.length && <p className="mt-3 text-sm text-muted-foreground">No conversations yet.</p>}
    </aside>}
    {open && <div role="separator" tabIndex={0} aria-label="Resize conversations sidebar" aria-orientation="vertical"
      aria-valuemin={minWidth} aria-valuemax={maxWidth} aria-valuenow={width} aria-controls="conversation-sidebar"
      className="hidden w-1.5 shrink-0 cursor-col-resize touch-none border-l hover:bg-primary/40 focus-visible:bg-primary md:block"
      onPointerDown={e => { if (e.button === 0) e.currentTarget.setPointerCapture(e.pointerId) }}
      onPointerMove={e => {
        if (e.currentTarget.hasPointerCapture(e.pointerId)) {
          const left = e.currentTarget.parentElement!.getBoundingClientRect().left
          resize(e.clientX - left)
        }
      }}
      onKeyDown={e => {
        if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
          e.preventDefault()
          resize(width + (e.key === 'ArrowRight' ? 16 : -16))
        }
      }} />}
    <section aria-label="Conversation panel" className="flex min-h-0 min-w-0 flex-1 flex-col">
      <header className="flex flex-wrap items-center gap-3 border-b px-4 py-3">
        <Button size="icon" variant="ghost" aria-label={open ? 'Collapse conversations' : 'Expand conversations'}
          aria-expanded={open} onClick={() => setOpen(!open)}><PanelLeft size={17} /></Button>
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">{active ? active.title || 'Untitled conversation' : 'Conversation'}</h2>
        {active && <span className="inline-flex items-center gap-2 font-mono text-xs text-muted-foreground">
          <GitBranch size={14} aria-hidden />{active.parent_conversation_id ? 'Branch' : 'Main'}
        </span>}
      </header>
      {active?.parent_conversation_id && <BranchContext owner={project.user_id} branch={active}
        parent={rows.find(row => row.id === active.parent_conversation_id)} select={select} />}
      {active ? <ChatPanel key={active.id} owner={project.user_id} conversation={active}
        workspace={project} select={select} targetMessage={params.get('message')} /> :
        <div className="grid flex-1 place-items-center p-4 text-center text-sm text-muted-foreground">
          {list.isPending ? 'Loading conversations…' : list.error ? <div role="alert">{list.error.message} <Button onClick={() => void list.refetch()}>Retry</Button></div> :
            selected && detail.isLoading ? 'Loading conversation…' :
            selected ? <div role="alert">This conversation is unavailable. <Button onClick={() => select(null)}>Clear selection</Button>
              <Button onClick={() => void detail.refetch()}>Retry</Button></div> : 'Select or create a conversation.'}
        </div>}
    </section>
    {graphOpen && <Suspense fallback={<p role="status" className="absolute bottom-4 right-4 rounded bg-card p-3">Opening graph…</p>}>
      <ConversationGraph owner={project.user_id} project={project.id} rows={rows} active={selected}
        loading={list.isPending} error={list.error} retry={() => void list.refetch()} close={() => setGraphOpen(false)}
        open={(id, anchor) => { select(id, anchor); setGraphOpen(false) }} />
    </Suspense>}
  </div>
}
