import { useEffect, useState, type FormEvent } from 'react';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion';
import { AlertCircleIcon, Loader2Icon } from 'lucide-react';
import { useAuth } from '../state/AuthContext';
import { useToast } from '../components/ui/Toast';
import { Field } from '../components/ui/Field';
import { Button } from '../components/ui/Button';

interface LoginLocationState {
  from?: { pathname?: string; search?: string };
}

export function Login() {
  const { status, login } = useAuth();
  const { notify } = useToast();
  const navigate = useNavigate();
  const location = useLocation();
  const reduceMotion = useReducedMotion();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    document.title = 'Sign in · LakeGen';
  }, []);

  const from = (location.state as LoginLocationState | null)?.from;
  const target =
    from?.pathname && from.pathname !== '/login'
      ? `${from.pathname}${from.search ?? ''}`
      : '/agent';
  const checking = status === 'checking';

  if (status === 'authenticated') {
    return <Navigate to={target} replace />;
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    setError(null);
    setSubmitting(true);
    try {
      await login(username, password);
      notify({ tone: 'success', message: 'Signed in.' });
      navigate(target, { replace: true });
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Could not sign in. Try again.';
      setError(message);
      notify({ tone: 'error', message });
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="relative flex min-h-full items-center justify-center overflow-hidden bg-canvas px-4 py-10">
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 bg-[radial-gradient(900px_420px_at_50%_-8%,rgba(15,111,99,0.08),transparent_62%)]"
      />
      <motion.div
        initial={reduceMotion ? false : { opacity: 0, y: 10 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, ease: [0.22, 1, 0.36, 1] }}
        className="relative w-full max-w-[380px]"
      >
        <div className="flex items-center justify-center gap-2.5">
          <picture aria-hidden="true" className="flex shrink-0">
            <source media="(prefers-color-scheme: dark)" srcSet="/images/brand/lakegen-mark-light.svg" />
            <source media="(prefers-color-scheme: light)" srcSet="/images/brand/lakegen-mark-light.svg" />
            <img
              src="/images/brand/lakegen-mark-light.svg"
              alt=""
              className="h-7 w-7 rounded-[6px] object-contain"
            />
          </picture>
          <span className="text-[18px] font-semibold tracking-[-0.01em] text-ink">LakeGen</span>
        </div>

        {checking ? (
          <div
            role="status"
            aria-live="polite"
            className="mt-7 flex items-center justify-center gap-2 text-[13px] text-ink-muted"
          >
            <Loader2Icon className="h-4 w-4 animate-spin" strokeWidth={2} />
            <span>Checking your session…</span>
          </div>
        ) : (
          <div className="mt-6 rounded-xl border border-line bg-panel p-6 shadow-raised sm:p-7">
            <h1 className="text-[17px] font-semibold tracking-[-0.01em] text-ink">Sign in</h1>

            <form onSubmit={handleSubmit} className="mt-5">
              <div className="space-y-3.5">
                <Field
                  label="Username"
                  value={username}
                  onChange={setUsername}
                  placeholder="Enter your username"
                  autoComplete="username"
                  autoFocus
                  required
                />
                <Field
                  label="Password"
                  value={password}
                  onChange={setPassword}
                  placeholder="Enter your password"
                  secret
                  autoComplete="current-password"
                  required
                />
              </div>

              <AnimatePresence initial={false}>
                {error && (
                  <motion.div
                    key="login-error"
                    initial={reduceMotion ? false : { opacity: 0, height: 0 }}
                    animate={{ opacity: 1, height: 'auto' }}
                    exit={{ opacity: 0, height: 0 }}
                    transition={{ duration: 0.18, ease: 'easeOut' }}
                    className="overflow-hidden"
                  >
                    <div
                      role="alert"
                      className="mt-3.5 flex items-start gap-2 rounded-md border border-err-border bg-err-soft px-3 py-2 text-[12.5px] leading-snug text-err-strong"
                    >
                      <AlertCircleIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" strokeWidth={2} />
                      <span>{error}</span>
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>

              <Button
                type="submit"
                variant="primary"
                disabled={submitting}
                className="mt-5 !h-9 w-full"
              >
                {submitting && <Loader2Icon className="h-3.5 w-3.5 animate-spin" strokeWidth={2} />}
                {submitting ? 'Signing in…' : 'Sign in'}
              </Button>
            </form>
          </div>
        )}
      </motion.div>
    </main>
  );
}
