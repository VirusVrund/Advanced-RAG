import { Braces, ChevronDown } from 'lucide-react'
import { Link, Outlet } from 'react-router'
import { ActionsMenu } from '@/components/actions-menu'
import { useAuth } from '@/features/auth/context'

export function AppHeader() {
  const { user, logout } = useAuth()
  return <header className="shrink-0 border-b bg-card">
      <div className="mx-auto flex max-w-7xl items-center justify-between gap-4 px-5 py-4 sm:px-8">
        <Link to="/dashboard" className="inline-flex items-center gap-2 font-mono font-semibold">
          <Braces aria-hidden className="text-primary" /> DevContext AI
        </Link>
        <ActionsMenu label={`Account menu for ${user?.username}`} trigger={<>
          <span className="max-w-28 truncate text-sm sm:max-w-52">{user?.username}</span><ChevronDown size={15} />
        </>} actions={[{ label: 'Sign out', run: logout }]} />
      </div>
    </header>
}

export function AuthenticatedLayout() {
  return <>
    <AppHeader />
    <main className="mx-auto max-w-7xl px-5 py-10 sm:px-8 sm:py-14"><Outlet /></main>
  </>
}
