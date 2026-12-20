import { Link } from 'react-router'

export function ProjectPlaceholder({ title }: { title: string }) {
  return <section>
    <Link to="/dashboard" className="text-sm text-primary hover:underline">Back to projects</Link>
    <h1 className="mt-4 text-3xl font-semibold">{title}</h1>
  </section>
}
