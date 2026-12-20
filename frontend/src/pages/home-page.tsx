import { Braces } from 'lucide-react'

export function HomePage() {
  return (
    <div className="flex flex-col items-center gap-5 text-center">
      <div className="grid size-14 place-items-center rounded-xl bg-primary text-primary-foreground">
        <Braces aria-hidden="true" className="size-7" strokeWidth={1.75} />
      </div>
      <h1 className="text-4xl font-semibold tracking-tight sm:text-5xl">
        DevContext AI
      </h1>
    </div>
  )
}
