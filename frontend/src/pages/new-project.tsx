import { useRef, useState, type FormEvent } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Code2, FileText, Upload } from 'lucide-react'
import { Link, useNavigate } from 'react-router'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { createProject, connectRepository, uploadDocument, type Project } from '@/features/projects/api'
import { checkFile, githubUrl, uploadLimitMiB, validateContent } from '@/features/projects/source-validation'

export function NewProject() {
  const navigate = useNavigate()
  const cache = useQueryClient()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [mode, setMode] = useState<Project['mode']>('code')
  const [url, setUrl] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [created, setCreated] = useState<Project | null>(null)
  const [fileError, setFileError] = useState('')
  const [dragging, setDragging] = useState(false)
  const [stage, setStage] = useState('')
  const submitting = useRef(false)
  const input = useRef<HTMLInputElement>(null)
  const code = mode === 'code'

  const submission = useMutation({
    retry: false,
    mutationFn: async () => {
      let project = created
      if (!project) {
        const fields = { name: name.trim(), description: description.trim() || null }
        if (!fields.name) throw new Error('Enter a project name.')
        if (!code) {
          if (!file) throw new Error('Select a document to upload.')
          setStage('Checking document…')
          await validateContent(file)
        }
        setStage('Creating project…')
        project = await createProject(code
          ? { ...fields, mode: 'code', source_type: 'github_repo', source_location: githubUrl(url) }
          : { ...fields, mode: 'documentation', source_type: 'uploaded_file', source_location: '' })
        setCreated(project)
        void cache.invalidateQueries({ queryKey: ['projects', project.user_id] })
      }
      setStage(code ? 'Connecting repository…' : 'Uploading document…')
      if (code) await connectRepository(project.id)
      else {
        if (!file) throw new Error('Select a document to upload.')
        await uploadDocument(project.id, file)
      }
      void cache.invalidateQueries({ queryKey: ['projects', project.user_id] })
      return project.id
    },
    onSettled: () => { submitting.current = false },
  })
  const locked = submission.isPending || !!created

  function selectFiles(files: FileList) {
    if (locked) return
    submission.reset()
    setFileError('')
    try {
      if (files.length !== 1) throw new Error('Select exactly one document.')
      checkFile(files[0])
      setFile(files[0])
    } catch (error) {
      setFile(null)
      setFileError(error instanceof Error ? error.message : 'Unable to select this file.')
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (submitting.current) return
    submitting.current = true
    submission.mutate(undefined, { onSuccess: id => { void navigate(`/projects/${id}`, { replace: true }) } })
  }

  return <section className="mx-auto max-w-2xl">
    <Link to="/dashboard" className="inline-flex items-center gap-2 text-sm text-muted-foreground hover:text-primary"><ArrowLeft size={15} />Your Projects</Link>
    <h1 className="my-6 text-3xl font-semibold tracking-tight">New Project</h1>
    <form className="rounded-xl border bg-card p-5 sm:p-8" onSubmit={submit}>
      <fieldset disabled={locked} className="grid min-w-0 gap-5">
        <label className="grid gap-2 text-sm font-medium">Project name
          <Input required maxLength={255} value={name} onChange={e => setName(e.target.value)} />
        </label>
        <label className="grid gap-2 text-sm font-medium">Description (optional)
          <textarea rows={2} className="rounded-lg border bg-background p-2 text-sm" value={description} onChange={e => setDescription(e.target.value)} />
        </label>
        <fieldset><legend className="mb-2 text-sm font-medium">Project mode</legend>
          <div className="grid gap-3 sm:grid-cols-2">
            {(['code', 'documentation'] as const).map(option => {
              const Icon = option === 'code' ? Code2 : FileText
              return <label key={option} className="flex cursor-pointer items-center gap-3 rounded-lg border p-4 has-checked:border-primary has-checked:bg-primary/5 focus-within:ring-2 focus-within:ring-ring">
                <Icon className="text-primary" size={20} />
                <span className="flex-1 text-sm font-medium capitalize">{option}</span>
                <input type="radio" name="mode" checked={mode === option} className="accent-primary" onChange={() => { setMode(option); submission.reset(); setFileError('') }} />
              </label>
            })}
          </div>
        </fieldset>
        {code ? <label className="grid gap-2 text-sm font-medium">GitHub repository URL
          <Input required type="url" placeholder="https://github.com/owner/repository" value={url} onChange={e => setUrl(e.target.value)} />
          <span className="text-xs font-normal text-muted-foreground">Only public GitHub repositories are supported.</span>
        </label> : <div className="space-y-2">
          <p className="text-sm font-medium">Source document</p>
          <div onDragOver={e => { e.preventDefault(); if (!locked) setDragging(true) }} onDragLeave={() => setDragging(false)}
            onDrop={e => { e.preventDefault(); setDragging(false); selectFiles(e.dataTransfer.files) }}
            className={`grid justify-items-center gap-2 rounded-lg border border-dashed px-4 py-6 text-center ${dragging ? 'border-primary bg-primary/5' : ''}`}>
            <Upload size={22} className="text-primary" />
            {file ? <>
              <span className="max-w-full break-all text-sm">{file.name}</span>
              <span className="text-xs text-muted-foreground">{file.size.toLocaleString()} bytes</span>
              <Button type="button" variant="outline" onClick={() => { setFile(null); submission.reset() }}>Remove file</Button>
            </> : <>
              <p className="text-sm">Drop one PDF or TXT file here</p>
              <span className="text-xs text-muted-foreground">Up to {uploadLimitMiB} MiB</span>
              <Button type="button" variant="outline" onClick={() => input.current?.click()}>Browse files</Button>
            </>}
            <input hidden ref={input} type="file" accept=".pdf,.txt" onChange={e => {
              if (e.target.files?.length) selectFiles(e.target.files)
              e.target.value = ''
            }} />
          </div>
          {fileError && <p role="alert" className="text-sm text-destructive">{fileError}</p>}
        </div>}
      </fieldset>
      {submission.error && <div role="alert" className="mt-5 space-y-1 text-sm">
        {created && <p>Project created. Retry the source connection for this project.</p>}
        <p className="text-destructive">{submission.error.message}</p>
      </div>}
      <div className="mt-6 flex flex-wrap justify-end gap-2 border-t pt-5">
        <Button type="button" variant="outline" disabled={submission.isPending} onClick={() => void navigate('/dashboard')}>{created ? 'Back to projects' : 'Cancel'}</Button>
        <Button type="submit" disabled={submission.isPending || !name.trim() || (!code && !file)}>
          {submission.isPending ? (stage || 'Preparing…') : created ? 'Retry source connection' : 'Create Project'}
        </Button>
      </div>
    </form>
  </section>
}
