import { useLayoutEffect, useRef, useState } from 'react'
import { useMutation, useMutationState, useQuery, useQueryClient } from '@tanstack/react-query'
import { CornerDownLeft } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { indexedFilesKey, listIndexedFiles, type Project } from '@/features/projects/api'
import { ApiError } from '@/api/client'
import { FileScopeSelector } from './file-scope-selector'
import { AssistantMessage } from './assistant-message'
import { BranchAction } from './branch-action'
import { conversationApi, conversationKey, type Conversation, type Message } from './api'

interface Submission { question: string; previousId?: string; filePath?: string }

export function ChatPanel({ owner, conversation, workspace, select, targetMessage }: {
  owner: string; conversation: Conversation; workspace: Project; select: (id: string) => void; targetMessage: string | null
}) {
  const cache = useQueryClient()
  const { project_id: project, id } = conversation
  const listKey = conversationKey(owner, project)
  const key = [...listKey, id, 'messages']
  const mutationKey = [...listKey, id, 'chat']
  const api = conversationApi(project)
  const [draft, setDraft] = useState('')
  const codeScope = workspace.mode === 'code' && workspace.status === 'ready'
  const filesKey = [...indexedFilesKey(owner, project), workspace.source_revision]
  const files = useQuery({
    queryKey: filesKey, queryFn: ({ signal }) => listIndexedFiles(project, signal),
    enabled: codeScope, staleTime: 300_000,
  })
  const [filePath, setFilePath] = useState<string | null>(null)
  const [scopeReset, setScopeReset] = useState(false)
  if (filePath !== null && files.data && !files.data.some(file => file.file_path === filePath)) {
    setFilePath(null)
    setScopeReset(true)
  }
  const history = useQuery({ queryKey: key, queryFn: ({ signal }) => api.messages(id, signal) })
  const attempts = useMutationState({
    filters: { mutationKey, exact: true },
    select: mutation => ({ status: mutation.state.status, data: mutation.state.variables as Submission, error: mutation.state.error }),
  })
  const last = attempts.at(-1)
  const pending = last?.status === 'pending' ? last.data : undefined
  const send = useMutation({
    mutationKey, retry: false,
    mutationFn: ({ question, filePath }: Submission) => api.chat(id, question, filePath),
    onError: (error, submission) => {
      if (submission.filePath && error instanceof ApiError && error.status === 422) {
        void cache.invalidateQueries({ queryKey: filesKey, exact: true })
      }
    },
    onSuccess: result => {
      if (cache.getQueryData<{ id: string }>(['auth', 'me'])?.id !== owner) return
      void cache.cancelQueries({ queryKey: key, exact: true })
      cache.setQueryData<Message[]>(key, (rows = []) => {
        const persisted = new Map(rows.map(row => [row.id, row]))
        for (const message of [result.user_message, result.assistant_message]) persisted.set(message.id, message)
        return [...persisted.values()]
      })
      cache.setQueryData([...listKey, id, 'turn', result.assistant_message.id], result)
    },
    onSettled: () => {
      void cache.invalidateQueries({ queryKey: key, exact: true })
      void cache.invalidateQueries({ queryKey: listKey, exact: true })
      if (conversation.parent_conversation_id) {
        void cache.invalidateQueries({ queryKey: [...listKey, conversation.parent_conversation_id, 'branches'], exact: true })
      }
    },
  })
  const scroll = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const messages = history.data ?? []
  useLayoutEffect(() => {
    if (follow.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight
  }, [messages.length, pending, last?.status])
  const target = history.data?.find(message => message.id === targetMessage)?.id
  useLayoutEffect(() => {
    if (!target) return
    const element = document.getElementById('message-' + target)
    follow.current = false
    element?.focus({ preventScroll: true })
    element?.scrollIntoView({ block: 'start' })
  }, [target])
  function submit() {
    if (!draft.trim() || !history.isSuccess || cache.isMutating({ mutationKey, exact: true })) return
    follow.current = true
    send.mutate({ question: draft, previousId: messages.at(-1)?.id, filePath: codeScope ? filePath ?? undefined : undefined })
    setDraft('')
  }
  const previousIndex = messages.findIndex(row => row.id === pending?.previousId)
  const showTemporary = pending && !messages.slice(previousIndex + 1).some(row => row.role === 'user' && row.content === pending.question)
  return <>
    <div ref={scroll} role="region" aria-label="Message history" className="min-h-0 flex-1 space-y-5 overflow-y-auto p-5"
      onScroll={e => { const box = e.currentTarget; follow.current = box.scrollHeight - box.scrollTop - box.clientHeight < 64 }}>
      {history.isPending && <p role="status">Loading messages…</p>}
      {history.error && <p role="alert">{history.error.message} <Button onClick={() => void history.refetch()}>Retry</Button></p>}
      {history.isSuccess && !messages.length && !pending && <p className="text-sm text-muted-foreground">No messages yet.</p>}
      {targetMessage && history.isSuccess && !target && <p role="alert">Original message unavailable.</p>}
      {messages.map(message => <article key={message.id} id={'message-' + message.id} tabIndex={-1}
        className={targetMessage === message.id ? 'rounded border-l-2 border-primary pl-3' : undefined}>
        <h3 className="mb-1 text-xs font-semibold text-primary">{message.role === 'user' ? 'You' : 'DevContext AI'}</h3>
        {message.role === 'assistant' ? <AssistantMessage message={message} project={workspace} /> :
          <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{message.content}</p>}
        {message.role === 'assistant' && !conversation.parent_conversation_id && !conversation.parent_message_id &&
          <BranchAction owner={owner} parent={conversation} anchor={message.id} select={select} />}
      </article>)}
      {showTemporary && <article><h3 className="text-xs text-primary">You</h3><p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{pending.question}</p></article>}
      {pending && <p role="status" className="text-sm text-muted-foreground">Processing your question…</p>}
    </div>
    <form className="m-4 mt-0 space-y-2 rounded-xl border bg-card p-3" onSubmit={e => { e.preventDefault(); submit() }}>
      {codeScope && <>
        <FileScopeSelector files={files.data} value={filePath} loading={files.isPending} error={files.error}
          retry={() => void files.refetch()} onChange={path => { setScopeReset(false); setFilePath(path) }} />
        {scopeReset && <p role="status" className="text-xs text-muted-foreground">The selected file is no longer indexed. Scope reset to Entire Repository.</p>}
      </>}
      {last?.status === 'error' && <div role="alert" className="text-sm text-destructive">{last.error?.message}
        {last.data.filePath && <p className="text-xs [overflow-wrap:anywhere]">Submitted file scope: {last.data.filePath}</p>}
        <Button type="button" variant="link" disabled={!!draft} onClick={() => setDraft(last.data.question)}>Restore question</Button>
      </div>}
      <textarea aria-label="Question" placeholder="Ask a question…" rows={2} value={draft}
        onChange={e => setDraft(e.target.value)} onKeyDown={e => {
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit() }
        }} className="block w-full resize-y bg-transparent p-1 text-sm" />
      <div className="flex items-center justify-end border-t pt-2">
        <Button type="submit" disabled={!draft.trim() || !!pending || !history.isSuccess}>Send <CornerDownLeft size={14} /></Button>
      </div>
    </form>
  </>
}
