import Highlighter from 'react-syntax-highlighter/dist/esm/light'
import theme from 'react-syntax-highlighter/dist/esm/styles/hljs/atom-one-dark'
import javascript from 'react-syntax-highlighter/dist/esm/languages/hljs/javascript'
import typescript from 'react-syntax-highlighter/dist/esm/languages/hljs/typescript'
import python from 'react-syntax-highlighter/dist/esm/languages/hljs/python'
import bash from 'react-syntax-highlighter/dist/esm/languages/hljs/bash'
import sql from 'react-syntax-highlighter/dist/esm/languages/hljs/sql'
import json from 'react-syntax-highlighter/dist/esm/languages/hljs/json'
import yaml from 'react-syntax-highlighter/dist/esm/languages/hljs/yaml'
import xml from 'react-syntax-highlighter/dist/esm/languages/hljs/xml'
import css from 'react-syntax-highlighter/dist/esm/languages/hljs/css'
import java from 'react-syntax-highlighter/dist/esm/languages/hljs/java'
import cpp from 'react-syntax-highlighter/dist/esm/languages/hljs/cpp'
import go from 'react-syntax-highlighter/dist/esm/languages/hljs/go'
import rust from 'react-syntax-highlighter/dist/esm/languages/hljs/rust'
import csharp from 'react-syntax-highlighter/dist/esm/languages/hljs/csharp'
import markdown from 'react-syntax-highlighter/dist/esm/languages/hljs/markdown'
import plaintext from 'react-syntax-highlighter/dist/esm/languages/hljs/plaintext'
import { CopyButton } from './copy-button'

const languages = { javascript, typescript, python, bash, sql, json, yaml, xml, css, java, cpp, go, rust, csharp, markdown, plaintext }
for (const [name, grammar] of Object.entries(languages)) Highlighter.registerLanguage(name, grammar)
const aliases: Record<string, string> = {
  js: 'javascript', jsx: 'javascript', ts: 'typescript', tsx: 'typescript', py: 'python',
  sh: 'bash', shell: 'bash', yml: 'yaml', html: 'xml', cs: 'csharp', md: 'markdown', txt: 'plaintext',
}

export function CodeBlock({ text, language }: { text: string; language?: string }) {
  const name = language?.toLowerCase() ?? 'text'
  const grammar = Object.hasOwn(aliases, name) ? aliases[name] : name
  return <div className="min-w-0 overflow-hidden rounded-lg border bg-card">
    <div className="flex items-center justify-between gap-2 border-b px-3 py-1">
      <span className="min-w-0 truncate font-mono text-xs text-muted-foreground">{language || 'Plain text'}</span>
      <CopyButton text={text} label="Copy code" />
    </div>
    {Object.hasOwn(languages, grammar)
      ? <Highlighter language={grammar} style={theme} wrapLongLines={false}
          customStyle={{ margin: 0, padding: '0.875rem', overflowX: 'auto', fontSize: '0.875rem' }}>{text}</Highlighter>
      : <pre className="overflow-x-auto p-3.5 text-sm"><code>{text}</code></pre>}
  </div>
}
