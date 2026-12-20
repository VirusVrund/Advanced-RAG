import { Outlet } from 'react-router'

export function AppLayout() {
  return (
    <main className="grid min-h-svh place-items-center p-6">
      <Outlet />
    </main>
  )
}
