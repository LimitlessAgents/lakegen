import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  ApiError,
  fetchMe,
  login as loginRequest,
  logout as logoutRequest,
  setUnauthorizedHandler,
} from '../api/client';
import type { MeResponse } from '../api/types';
import { useToast } from '../components/ui/Toast';

export type AuthStatus = 'checking' | 'authenticated' | 'unauthenticated';

interface AuthValue {
  status: AuthStatus;
  username: string | null;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const { notify } = useToast();
  const [status, setStatus] = useState<AuthStatus>('checking');
  const [username, setUsername] = useState<string | null>(null);
  const statusRef = useRef<AuthStatus>(status);
  statusRef.current = status;
  // Bumped when a login starts, so the initial session check cannot override
  // its result if its response arrives late.
  const authEpochRef = useRef(0);

  useEffect(() => {
    let active = true;
    const epoch = authEpochRef.current;
    fetchMe()
      .then((me) => {
        if (!active || authEpochRef.current !== epoch) return;
        setUsername(me.username);
        setStatus('authenticated');
      })
      .catch(() => {
        if (active && authEpochRef.current === epoch) setStatus('unauthenticated');
      });
    return () => {
      active = false;
    };
  }, []);

  // A protected request returned 401: the cookie expired or was cleared.
  // Drop the session and let the route guard show the login page.
  useEffect(() => {
    setUnauthorizedHandler(() => {
      if (statusRef.current !== 'authenticated') return;
      setUsername(null);
      setStatus('unauthenticated');
      notify({ tone: 'info', message: 'Your session ended. Sign in again.' });
    });
    return () => setUnauthorizedHandler(null);
  }, [notify]);

  const login = useCallback(async (name: string, password: string): Promise<void> => {
    authEpochRef.current += 1;
    const me: MeResponse = await loginRequest(name, password);
    setUsername(me.username);
    setStatus('authenticated');
  }, []);

  const logout = useCallback(async (): Promise<void> => {
    try {
      await logoutRequest();
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 401)) throw error;
    }
    setUsername(null);
    setStatus('unauthenticated');
  }, []);

  const value = useMemo<AuthValue>(
    () => ({ status, username, login, logout }),
    [status, username, login, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error('useAuth must be used within AuthProvider');
  return context;
}
