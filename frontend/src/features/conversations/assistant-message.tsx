import { memo, useRef } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Project } from '@/features/projects/api'
import type { Message } from './api'
import { citationPlugin } from './citation-plugin'
import { CodeBlock } from './code-block'
import { CopyButton } from './copy-button'
import { githubSource } from './github-source'
import { SourceCards } from './source-cards'
import './markdown.css'

const coverage = {
  sufficient: ['Sufficient evidence', 'Selected sources support the requested information.', 'text-emerald-300'],
  partial: ['Partial evidence', 'Selected sources support only part of the requested information.', 'text-amber-300'],
  missing: ['Insufficient evidence', 'The available sources do not adequately support the requested information.', 'text-muted-foreground'],
} as const

export const AssistantMessage = memo(function AssistantMessage({ message, project }: { message: Message; project: Project }) {
  const disclosure = useRef<HTMLDetailsElement>(null)
  const references = new Map(message.sources.flatMap(source => source.reference ? [[source.reference, source] as const] : []))
  const indicator = message.coverage_status && coverage[message.coverage_status]
  return <div className="min-w-0">
    <div className="answer-markdown">
      <Markdown remarkPlugins={[remarkGfm]} rehypePlugins={[citationPlugin(new Set(references.keys()))]} skipHtml
        components={{
          img: ({ alt }) => <span>{alt}</span>,
          a: ({ href, children }) => href && /^https?:\/\//i.test(href)
            ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <>{children}</>,
          table: ({ children }) => <div className="max-w-full overflow-x-auto"><table>{children}</table></div>,
          pre: ({ node }) => {
            const code = node?.children[0]
            if (code?.type !== 'element' || code.tagName !== 'code') return null
            const classes = code.properties.className
            const language = Array.isArray(classes) ? classes.map(String).find(name => name.startsWith('language-'))?.slice(9) : undefined
            const text = code.children.map(child => child.type === 'text' ? child.value : '').join('').replace(/\n$/, '')
            return <CodeBlock text={text} language={language} />
          },
          button: ({ node, children }) => {
            const source = references.get(String(node?.properties.dataReference))
            if (!source) return <>{children}</>
            const url = githubSource(project, source)
            const title = source.file_path
            if (url) return <a className="citation" title={title} href={url} target="_blank" rel="noopener noreferrer">{children}</a>
            return <button type="button" className="citation" title={title} onClick={() => {
              if (disclosure.current) disclosure.current.open = true
              document.getElementById('source-' + source.id)?.focus()
            }}>{children}</button>
          },
        }}>{message.content}</Markdown>
    </div>
    <SourceCards sources={message.sources} project={project} disclosure={disclosure} />
    <div className="mt-2 flex flex-wrap items-center gap-3">
      {indicator && <span tabIndex={0} title={indicator[1]} aria-label={indicator[0] + '. ' + indicator[1]}
        className={`rounded-full border px-2 py-0.5 text-xs ${indicator[2]}`}>{indicator[0]}</span>}
      <CopyButton text={message.content} label="Copy response" />
    </div>
  </div>
})

