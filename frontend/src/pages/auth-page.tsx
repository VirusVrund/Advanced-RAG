import { useState, type FormEvent } from 'react'
import { Link, useLocation, useNavigate } from 'react-router'
import { useMutation } from '@tanstack/react-query'
import { ArrowRight, Braces, Eye, EyeOff } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { register, useAuth } from '@/features/auth/context'

export function AuthPage({ registering = false }: { registering?: boolean }) {
  const auth = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [visible, setVisible] = useState(false)
  const title = registering ? 'Create an account' : 'Sign in'
  const submission = useMutation({
    mutationFn: async (form: FormData) => {
      const email = String(form.get('email')).trim()
      const password = String(form.get('password'))
      if (registering) {
        await register({ email, password, username: String(form.get('username')).trim() })
        await navigate('/login', { replace: true, state: { registered: true } })
      } else {
        await auth.login({ email, password })
      }
    },
  })

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!submission.isPending) submission.mutate(new FormData(event.currentTarget))
  }

  return (
    <section className="w-full max-w-sm">
      <div className="mb-8 flex items-center gap-2 font-mono text-sm font-semibold">
        <Braces aria-hidden="true" className="text-primary" /> DevContext AI
      </div>
      <div className="rounded-xl border bg-card p-6 sm:p-8">
        <h1 className="mb-6 text-2xl font-semibold tracking-tight">{title}</h1>
        {!registering && location.state?.registered && <p role="status" className="mb-4 text-sm">Account created. Sign in to continue.</p>}
        <form onSubmit={submit} className="space-y-4">
          {registering && <label className="grid gap-2 text-sm" htmlFor="username">Username
            <Input id="username" name="username" autoComplete="username" required minLength={3} maxLength={100}
              onInput={event => event.currentTarget.setCustomValidity(event.currentTarget.value.trim().length < 3 ? 'Enter at least three characters.' : '')} />
          </label>}
          <label className="grid gap-2 text-sm" htmlFor="email">Email address
            <Input id="email" name="email" type="email" autoComplete="email" required />
          </label>
          <div className="grid gap-2 text-sm">
            <label htmlFor="password">Password</label>
            <div className="relative">
              <Input className="pr-11" id="password" name="password" type={visible ? 'text' : 'password'}
                autoComplete={registering ? 'new-password' : 'current-password'} minLength={registering ? 8 : undefined}
                aria-describedby={registering ? 'password-hint' : undefined} required />
              <button type="button" aria-label={visible ? 'Hide password' : 'Show password'}
                className="absolute inset-y-0 right-0 grid w-10 place-items-center rounded-md text-muted-foreground focus-visible:outline-ring"
                onClick={() => setVisible(!visible)}>
                {visible ? <EyeOff size={16} /> : <Eye size={16} />}
              </button>
            </div>
            {registering && <span id="password-hint" className="text-xs text-muted-foreground">Use at least 8 characters.</span>}
          </div>
          {submission.error && <p role="alert" className="text-sm text-destructive">{submission.error.message}</p>}
          <Button type="submit" className="w-full" disabled={submission.isPending}>
            {submission.isPending ? (registering ? 'Creating account…' : 'Signing in…') : title}
            <ArrowRight aria-hidden="true" />
          </Button>
        </form>
      </div>
      <p className="mt-5 text-center text-sm text-muted-foreground">
        {registering ? 'Already have an account?' : 'New to DevContext AI?'}{' '}
        <Link className="font-medium text-primary underline-offset-4 hover:underline" to={registering ? '/login' : '/register'}>
          {registering ? 'Sign in' : 'Create an account'}
        </Link>
      </p>
    </section>
  )
}
