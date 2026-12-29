import type {
  AgentTurnInfo,
  CatalogCreateRequest,
  CatalogResponse,
  CreateSessionResponse,
  ErrorBody,
  MeResponse,
  SessionResponse,
} from './types';

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly body: ErrorBody | null,
  ) {
    super(body?.message ?? `Request failed (${status})`);
    this.name = 'ApiError';
  }
}

type UnauthorizedHandler = () => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler;
}

/** Call the session-expired handler for a failed protected request. */
export function handleUnauthorized(path: string, status: number): void {
  if (status === 401 && !path.startsWith('/v1/auth/')) {
    unauthorizedHandler?.();
  }
}

async function parseError(response: Response): Promise<ApiError> {
  try {
    const body = (await response.json()) as ErrorBody;
    if (body && typeof body.message === 'string') {
      return new ApiError(response.status, body);
    }
  } catch {
    /* ignore non-JSON */
  }
  return new ApiError(response.status, null);
}

async function request<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const response = await fetch(path, {
    ...init,
    credentials: 'same-origin',
    headers: {
      Accept: 'application/json',
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...init.headers,
    },
  });
  if (!response.ok) {
    if (response.status === 401) handleUnauthorized(path, response.status);
    throw await parseError(response);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export function fetchMe(): Promise<MeResponse> {
  return request('/v1/auth/me');
}

export function login(username: string, password: string): Promise<MeResponse> {
  return request('/v1/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  });
}

export function logout(): Promise<void> {
  return request('/v1/auth/logout', { method: 'POST' });
}

export function listCatalogs(): Promise<CatalogResponse[]> {
  return request('/v1/catalogs');
}

export function addCatalog(
  body: CatalogCreateRequest,
  signal?: AbortSignal,
): Promise<CatalogResponse> {
  return request('/v1/catalogs', {
    method: 'POST',
    body: JSON.stringify(body),
    signal,
  });
}

export function deleteCatalog(name: string): Promise<void> {
  return request(`/v1/catalogs/${encodeURIComponent(name)}`, {
    method: 'DELETE',
  });
}

export function createSession(): Promise<CreateSessionResponse> {
  return request('/v1/sessions', { method: 'POST' });
}

export function listSessions(offset = 0): Promise<SessionResponse[]> {
  return request(`/v1/sessions?offset=${offset}`);
}

export function renameSession(sessionId: string, name: string): Promise<void> {
  return request(`/v1/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'PATCH',
    body: JSON.stringify({ name }),
  });
}

export function deleteSession(sessionId: string): Promise<void> {
  return request(`/v1/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
  });
}

export function listSessionTurns(
  sessionId: string,
  offset = 0,
  limit = 20,
  signal?: AbortSignal,
): Promise<AgentTurnInfo[]> {
  return request(
    `/v1/sessions/${encodeURIComponent(sessionId)}/turns?offset=${offset}&limit=${limit}`,
    { signal },
  );
}
