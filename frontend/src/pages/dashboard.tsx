import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Folder, Plus, Search } from 'lucide-react'
import { Link } from 'react-router'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { useAuth } from '@/features/auth/context'
import { listProjects } from '@/features/projects/api'
import { ProjectCard } from '@/features/projects/project-card'
import { ProjectDialog } from '@/features/projects/project-dialog'

const modes = ['all', 'code', 'documentation'] as const
const grid = 'grid gap-5 sm:grid-cols-2 xl:grid-cols-3'

export function Dashboard() {
  const { user } = useAuth()
  const projects = useQuery({ queryKey: ['projects', user?.id], queryFn: ({ signal }) => listProjects(signal), enabled: !!user })
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<typeof modes[number]>('all')
  const [dialog, setDialog] = useState<{ id: string; action: 'edit' | 'delete' } | null>(null)
  const selected = projects.data?.find(row => row.id === dialog?.id)
  const term = search.trim().toLowerCase()
  const matches = projects.data?.filter(project => (filter === 'all' || project.mode === filter)
    && [project.name, project.description ?? ''].some(text => text.toLowerCase().includes(term)))

  return <>
    <div className="mb-8 flex flex-wrap items-center justify-between gap-4">
      <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">Your Projects</h1>
      <Link to="/projects/new" className="inline-flex items-center gap-2 rounded-lg bg-primary px-4 py-2 text-sm font-semibold text-primary-foreground hover:bg-primary/90"><Plus size={16} />New Project</Link>
    </div>
    <div className="mb-6 flex flex-wrap items-center justify-between gap-4 border-b pb-5">
      <div role="group" aria-label="Filter by mode" className="flex rounded-lg border bg-card p-1">
        {modes.map(mode => <button key={mode} aria-pressed={filter === mode} onClick={() => setFilter(mode)}
          className="rounded-md px-3 py-1.5 text-sm capitalize text-muted-foreground aria-pressed:bg-secondary aria-pressed:text-foreground">{mode}</button>)}
      </div>
      <div className="relative w-full sm:w-72">
        <Search size={16} aria-hidden className="pointer-events-none absolute inset-y-0 left-3 my-auto text-muted-foreground" />
        <Input type="search" aria-label="Search projects" placeholder="Search projects…" className="pl-9" value={search} onChange={event => setSearch(event.target.value)} />
      </div>
    </div>
    {projects.isPending ? <div role="status" className={grid}><span className="sr-only">Loading projects…</span>
      {[1, 2, 3].map(i => <div key={i} aria-hidden className="h-56 rounded-xl border bg-card p-5 motion-safe:animate-pulse"><div className="size-10 rounded-lg bg-secondary" /><div className="mt-6 h-4 w-2/3 rounded bg-secondary" /><div className="mt-3 h-3 w-1/2 rounded bg-secondary" /></div>)}
    </div> : projects.error ? <section role="alert" className="space-y-3 rounded-xl border p-6">
      <h2 className="font-semibold">Couldn’t load projects</h2><p>{projects.error.message}</p>
      <Button disabled={projects.isFetching} onClick={() => void projects.refetch()}>Retry</Button>
    </section> : matches?.length ? <div className={grid}>
      {matches.map(project => <ProjectCard key={project.id} project={project}
        edit={() => setDialog({ id: project.id, action: 'edit' })} remove={() => setDialog({ id: project.id, action: 'delete' })} />)}
    </div> : <section className="grid justify-items-center gap-3 rounded-xl border border-dashed py-16 text-center">
      <Folder className="text-muted-foreground" />
      <h2 className="text-lg font-semibold">{projects.data?.length ? 'No matching projects' : 'No projects yet'}</h2>
      {projects.data?.length ? <Button variant="outline" onClick={() => { setSearch(''); setFilter('all') }}>Clear filters</Button>
        : <Link to="/projects/new" className="text-sm text-primary hover:underline">Create your first project</Link>}
    </section>}
    {dialog && selected && <ProjectDialog project={selected} action={dialog.action} close={() => setDialog(null)} />}
  </>
}
