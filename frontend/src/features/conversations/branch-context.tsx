import { useQuery } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { conversationApi, conversationKey, type Conversation } from './api'

export function BranchContext({ owner, branch, parent, select }: {
  owner: string; branch: Conversation; parent?: Conversation; select: (id: string, anchor?: string) => void
}) {
  const parentId = branch.parent_conversation_id!
  const anchorId = branch.parent_message_id
  const anchor = useQuery({
    queryKey: [...conversationKey(owner, branch.project_id), parentId, 'message', anchorId],
    queryFn: ({ signal }) => conversationApi(branch.project_id).message(parentId, anchorId!, signal),
    enabled: !!anchorId, retry: false, staleTime: 300_000,
  })
  const message = anchor.data
  return <section aria-label="Branch origin" className="max-h-40 shrink-0 space-y-1 overflow-y-auto border-b bg-card px-4 py-2 text-sm">
    <p>Main conversation · {parent ? parent.title || 'Untitled conversation' : 'Parent unavailable'}</p>
    {anchor.isLoading ? <p role="status">Loading original message…</p> : anchor.error || !message || message.role !== 'assistant' ?
      <p>Original assistant message unavailable. {anchor.error && <Button size="xs" variant="link" onClick={() => void anchor.refetch()}>Retry</Button>}</p>
      : <blockquote className="line-clamp-2 whitespace-pre-wrap border-l pl-2 text-muted-foreground [overflow-wrap:anywhere]">{message.content}</blockquote>}
    <div className="flex flex-wrap gap-2">
      <Button size="xs" variant="outline" disabled={!parent} onClick={() => select(parentId)}>Return to Main</Button>
      <Button size="xs" variant="outline" disabled={!parent || !message || !!anchor.error || message.role !== 'assistant'} onClick={() => select(parentId, anchorId!)}>View Original Message</Button>
    </div>
  </section>
}
