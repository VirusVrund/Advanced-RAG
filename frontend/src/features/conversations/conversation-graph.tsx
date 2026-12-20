import { useEffect, useRef, useState } from 'react'
import { useQueries } from '@tanstack/react-query'
import {
  Background, Controls, Handle, MarkerType, MiniMap, Position, ReactFlow,
  type Edge, type Node, type NodeProps, type XYPosition,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { Button } from '@/components/ui/button'
import { conversationApi, conversationKey, type Conversation } from './api'
import { BranchContext } from './branch-context'

type GraphNode = Node<{
  conversation: Conversation
  active: boolean
  count?: number
  inspect: (id: string) => void
}, 'conversation'>

function ConversationNode({ id, data, selected }: NodeProps<GraphNode>) {
  const branch = !!data.conversation.parent_conversation_id
  const title = data.conversation.title || 'Untitled conversation'
  return <div className={`flex h-full flex-col justify-center gap-1 rounded-lg border bg-card px-3 text-foreground shadow-sm ${data.active ? 'border-primary ring-2 ring-primary' : selected ? 'border-foreground' : ''}`}>
    {branch && <Handle type="target" position={Position.Top} isConnectable={false} />}
    <span className={`font-mono text-xs ${branch ? 'text-muted-foreground' : 'text-primary'}`}>
      {branch ? 'Branch' : 'Main'}{data.active && ' · Active'}
      {data.count !== undefined && ` · ${data.count} ${data.count === 1 ? 'branch' : 'branches'}`}
    </span>
    <button className="nodrag nopan truncate text-left text-sm font-semibold hover:underline" title={title}
      onClick={() => data.inspect(id)}>{title}</button>
    {!branch && <Handle type="source" position={Position.Bottom} isConnectable={false} />}
  </div>
}

const nodeTypes = { conversation: ConversationNode }
const byId = (a: Conversation, b: Conversation) => a.id.localeCompare(b.id)
type Tree = { root: Conversation; branches?: Conversation[] }

// Each tree owns one column per leaf. Centre the root above its leaf row,
// then wrap whole trees onto shelves to keep independent trees near each other.
function layout(trees: Tree[], active: string | null, inspected: string | null, inspect: (id: string) => void) {
  const nodes: GraphNode[] = []
  const edges: Edge[] = []
  const columns = Math.ceil(Math.sqrt(trees.reduce((n, t) => n + Math.max(1, t.branches?.length ?? 0), 0)))
  let column = 0
  let y = 0
  function add(conversation: Conversation, x: number, top: number, count?: number) {
    nodes.push({ id: conversation.id, type: 'conversation', selected: conversation.id === inspected,
      position: { x: x * 254, y: top },
      width: 222, height: 76, ariaLabel: conversation.title || 'Untitled conversation',
      data: { conversation, count, active: active === conversation.id, inspect } })
  }
  for (const { root, branches } of trees) {
    const width = Math.max(1, branches?.length ?? 0)
    if (column && column + width > columns) { column = 0; y += 290 }
    add(root, column + (width - 1) / 2, y, branches?.length)
    branches?.forEach((child, i) => {
      add(child, column + i, y + 140)
      edges.push({ id: root.id + '/' + child.id, source: root.id, target: child.id,
        markerEnd: { type: MarkerType.ArrowClosed } })
    })
    column += width
  }
  return { nodes, edges }
}

function Canvas({ nodes, edges, inspect }: { nodes: GraphNode[]; edges: Edge[]; inspect: (id: string) => void }) {
  const [positions, setPositions] = useState<Record<string, XYPosition>>({})
  return <ReactFlow<GraphNode> nodes={nodes.map(node => positions[node.id] ? { ...node, position: positions[node.id] } : node)}
    edges={edges} nodeTypes={nodeTypes} className="dark" fitView fitViewOptions={{ padding: 0.12, maxZoom: 1 }}
    minZoom={0.03} nodesConnectable={false} edgesReconnectable={false} edgesFocusable={false}
    deleteKeyCode={null} nodesFocusable={false} onNodeClick={(_, node) => inspect(node.id)}
    onNodesChange={changes => {
      const moved = changes.getByType('position')
      if (moved.length) setPositions(previous => {
        const next = { ...previous }
        for (const change of moved) if (change.position) next[change.id] = change.position
        return next
      })
    }}>
    <Background /><Controls showInteractive={false} />
    <MiniMap pannable zoomable style={{ width: 110, height: 72 }}
      nodeColor={node => node.data.active ? 'var(--primary)' : 'var(--muted-foreground)'} />
  </ReactFlow>
}

export default function ConversationGraph({ owner, project, rows, active, loading, error, retry, close, open }: {
  owner: string; project: string; rows: Conversation[]; active: string | null; loading: boolean
  error: Error | null; retry: () => void; close: () => void; open: (id: string, anchor?: string) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])
  const [inspection, inspect] = useState(active)
  const roots = rows.filter(row => !row.parent_conversation_id).sort(byId)
  const branches = useQueries({ queries: roots.map(root => ({
    queryKey: [...conversationKey(owner, project), root.id, 'branches'],
    queryFn: ({ signal }: { signal: AbortSignal }) => conversationApi(project).branches(root.id, signal),
    staleTime: 300_000, retry: false,
  })) })
  const trees = roots.map((root, i) => ({ root, branches: branches[i].data?.filter(
    child => child.parent_conversation_id === root.id).sort(byId) }))
  const { nodes, edges } = layout(trees, active, inspection, inspect)
  const inspected = nodes.find(node => node.id === inspection)?.data.conversation
  const waiting = loading || branches.some(query => query.isPending)
  return <dialog ref={dialog} aria-labelledby="graph-heading" onCancel={event => { event.preventDefault(); close() }}
    className="fixed inset-0 m-auto h-[92dvh] max-h-none w-[96vw] max-w-[96rem] rounded-xl border bg-background p-0 text-foreground backdrop:bg-black/70">
    <div className="flex h-full flex-col">
      <header className="flex items-center justify-between gap-3 border-b p-3">
        <h2 id="graph-heading" className="font-semibold">Conversation Graph</h2>
        <Button variant="outline" onClick={close}>Return to chat</Button>
      </header>
      {error && <p role="alert" className="p-2 text-sm">Conversations unavailable. <Button size="xs" onClick={retry}>Retry</Button></p>}
      {branches.some(query => query.isError) && <div className="max-h-24 overflow-auto border-b p-2">{branches.map((query, i) => query.isError &&
        <p key={roots[i].id} role="alert" className="text-sm">Could not load branches for {roots[i].title || 'Untitled conversation'}. <Button size="xs" onClick={() => void query.refetch()}>Retry</Button></p>)}</div>}
      {waiting ? <p role="status" className="p-4">Loading conversation trees…</p> : nodes.length ?
        <div className="min-h-0 flex-1"><Canvas nodes={nodes} edges={edges} inspect={inspect} /></div> :
        !error && <p className="p-4">No conversations yet.</p>}
      {inspected && <section aria-label="Inspected conversation" className="max-h-[38%] shrink-0 overflow-auto border-t">
        <div className="flex items-center justify-between gap-3 p-3">
          <h3 className="min-w-0 truncate text-sm font-medium">{inspected.title || 'Untitled conversation'}</h3>
          <Button size="sm" onClick={() => open(inspected.id)}>Open Conversation</Button>
        </div>
        {inspected.parent_conversation_id && <BranchContext owner={owner} branch={inspected}
          parent={roots.find(root => root.id === inspected.parent_conversation_id)} select={open} />}
      </section>}
    </div>
  </dialog>
}
