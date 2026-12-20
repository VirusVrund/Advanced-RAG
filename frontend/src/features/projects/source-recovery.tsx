import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { connectRepository, uploadDocument, type Project } from './api'
import { validateContent, uploadLimitMiB } from './source-validation'

export function SourceRecovery({ project, refresh }: { project: Project; refresh: () => Promise<void> }) {
  const [file, setFile] = useState<File | null>(null)
  const code = project.mode === 'code'
  const recovery = useMutation({
    mutationFn: async () => {
      if (code) return connectRepository(project.id)
      if (!file) throw new Error('Choose a PDF or TXT document.')
      await validateContent(file)
      return uploadDocument(project.id, file)
    },
    onSettled: refresh,
  })
  return <div className="grid justify-items-start gap-3">
    {!code && <label className="grid gap-2 text-sm">Select a PDF or TXT file (up to {uploadLimitMiB} MiB)
      <Input type="file" accept=".pdf,.txt" disabled={recovery.isPending} onChange={e => setFile(e.target.files?.[0] ?? null)} />
    </label>}
    <Button variant="outline" disabled={recovery.isPending || (!code && !file)} onClick={() => recovery.mutate()}>
      {recovery.isPending ? 'Connecting source…' : code ? 'Connect repository' : 'Upload document'}
    </Button>
    {recovery.error && <p role="alert" className="text-sm text-destructive">{recovery.error.message}</p>}
  </div>
}
