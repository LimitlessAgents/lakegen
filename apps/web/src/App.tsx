import type { ReactNode } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { Loader2Icon } from 'lucide-react';
import { MotionConfig } from 'framer-motion';
import { AuthProvider, useAuth } from './state/AuthContext';
import { LakeGenProvider } from './state/LakeGenContext';
import { Sidebar } from './components/Sidebar';
import { ToastProvider } from './components/ui/Toast';
import { Agent } from './pages/Agent';
import { Catalogs } from './pages/Catalogs';
import { Login } from './pages/Login';

function RequireAuth({ children }: { children: ReactNode }) {
  const { status } = useAuth();
  const location = useLocation();
  if (status === 'checking') {
    return (
      <div
        role="status"
        aria-live="polite"
        className="flex h-full items-center justify-center bg-canvas"
      >
        <Loader2Icon className="h-4 w-4 animate-spin text-ink-faint" strokeWidth={2} />
        <span className="sr-only">Checking your session…</span>
      </div>
    );
  }
  if (status !== 'authenticated') {
    return <Navigate to="/login" replace state={{ from: location }} />;
  }
  return <>{children}</>;
}

function AppShell() {
  return (
    <LakeGenProvider>
      <div className="flex h-full min-h-full w-full flex-col bg-canvas text-ink md:flex-row">
        <Sidebar />
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          <Routes>
            <Route path="/" element={<Navigate to="/agent" replace />} />
            <Route path="/agent" element={<Agent />} />
            <Route path="/catalogs" element={<Catalogs />} />
            <Route path="*" element={<Navigate to="/agent" replace />} />
          </Routes>
        </div>
      </div>
    </LakeGenProvider>
  );
}

export function App() {
  return (
    <MotionConfig reducedMotion="user">
      <ToastProvider>
        <BrowserRouter>
          <AuthProvider>
            <Routes>
              <Route path="/login" element={<Login />} />
              <Route
                path="/*"
                element={
                  <RequireAuth>
                    <AppShell />
                  </RequireAuth>
                }
              />
            </Routes>
          </AuthProvider>
        </BrowserRouter>
      </ToastProvider>
    </MotionConfig>
  );
}
