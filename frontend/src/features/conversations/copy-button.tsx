import { useEffect, useRef, useState } from 'react'
import { Copy } from 'lucide-react'

export function CopyButton({ text, label }: { text: string; label: string }) {
  const [feedback, setFeedback] = useState('')
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(timer.current), [])
  async function copy() {
    try {
      await navigator.clipboard.writeText(text)
      setFeedback('Copied')
    } catch {
      setFeedback('Copy failed')
    }
    clearTimeout(timer.current)
    timer.current = setTimeout(() => setFeedback(''), 2000)
  }
  return <button type="button" className="inline-flex items-center gap-1.5 rounded px-2 py-1 text-xs text-muted-foreground hover:bg-secondary hover:text-foreground" onClick={copy}>
    <Copy size={13} aria-hidden /><span aria-live="polite">{feedback || label}</span>
  </button>
}
