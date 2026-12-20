import { lazy, Suspense } from 'react'
import { BrowserRouter, Navigate, Outlet, Route, Routes } from 'react-router'
import { Button } from '@/components/ui/button'
import { AuthProvider } from '@/features/auth/auth'
import { useAuth } from '@/features/auth/context'
import { AppLayout } from '@/layouts/app-layout'
import { AuthenticatedLayout } from '@/layouts/authenticated-layout'
import { ProjectDetail } from '@/pages/project-detail'
import { LoadingStatus } from '@/features/projects/indexing-status'
import { AuthPage } from '@/pages/auth-page'
import { Dashboard } from '@/pages/dashboard'
import { NewProject } from '@/pages/new-project'

const ProjectWorkspace = lazy(() => import('@/pages/project-workspace'))

function SessionGate({ protectedRoute = false }: { protectedRoute?: boolean }) {
  const auth = useAuth()
  if (auth.checking) return <p role="status">Checking your session…</p>
  if (auth.error) return <div className="space-y-4">
    <p role="alert">{auth.error.message}</p>
    <Button onClick={auth.retry}>Retry</Button>{' '}
    <Button variant="outline" onClick={auth.logout}>Sign out</Button>
  </div>
  if (protectedRoute && !auth.user) return <Navigate replace to="/login" />
  if (!protectedRoute && auth.user) return <Navigate replace to="/dashboard" />
  return <Outlet />
}

export default function App() {
  return <BrowserRouter>
    <AuthProvider>
      <Routes>
        <Route element={<AppLayout />}>
          <Route index element={<Navigate replace to="/dashboard" />} />
          <Route element={<SessionGate />}>
            <Route path="login" element={<AuthPage key="login" />} />
            <Route path="register" element={<AuthPage key="register" registering />} />
          </Route>
        </Route>
        <Route element={<SessionGate protectedRoute />}>
          <Route path="projects/:projectId/workspace" element={
            <Suspense fallback={<LoadingStatus>Loading workspace…</LoadingStatus>}><ProjectWorkspace /></Suspense>
          } />
          <Route element={<AuthenticatedLayout />}>
            <Route path="dashboard" element={<Dashboard />} />
            <Route path="projects/new" element={<NewProject />} />
            <Route path="projects/:projectId" element={<ProjectDetail />} />
          </Route>
        </Route>
      </Routes>
    </AuthProvider>
  </BrowserRouter>
}
