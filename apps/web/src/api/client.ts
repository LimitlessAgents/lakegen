import type {
  AgentTurnInfo,
  CatalogCreateRequest,
  CatalogResponse,
  CatalogSettingsResponse,
  CreateSessionResponse,
  ErrorBody,
  MeResponse,
  SessionResponse,
} from './types';

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly body: ErrorBody | null,
    message?: string,
  ) {
    super(message ?? body?.message ?? `Request failed (${status})`);
    this.name = 'ApiError';
  }
}

/** Stop waiting after this long so a stuck connection cannot hang the UI. */
const REQUEST_TIMEOUT_MS = 10_000;

interface RequestOptions {
  /** Set to `null` when the caller owns the timeout through `init.signal`. */
  timeoutMs?: number | null;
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
  options: RequestOptions = {},
): Promise<T> {
  const controller = new AbortController();
  const externalSignal = init.signal;
  const abortFromExternal = () => controller.abort();
  externalSignal?.addEventListener('abort', abortFromExternal);
  const timeoutMs =
    options.timeoutMs === undefined ? REQUEST_TIMEOUT_MS : options.timeoutMs;
  let timedOut = false;
  const timer =
    timeoutMs === null
      ? null
      : window.setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs);

  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      signal: controller.signal,
      credentials: 'same-origin',
      headers: {
        Accept: 'application/json',
        ...(init.body ? { 'Content-Type': 'application/json' } : {}),
        ...init.headers,
      },
    });
  } catch (error) {
    if (externalSignal?.aborted) throw error;
    if (timedOut) {
      throw new ApiError(
        0,
        null,
        'The server is not responding. Try again in a moment.',
      );
    }
    throw new ApiError(0, null, 'Cannot reach the server. Try again in a moment.');
  } finally {
    if (timer !== null) window.clearTimeout(timer);
    externalSignal?.removeEventListener('abort', abortFromExternal);
  }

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
  // The add form owns the 30-second timeout and its recovery path, so this
  // call must not be cut off by the default request timeout.
  return request(
    '/v1/catalogs',
    {
      method: 'POST',
      body: JSON.stringify(body),
      signal,
    },
    { timeoutMs: null },
  );
}

export function updateCatalog(
  name: string,
  body: CatalogCreateRequest,
  version: number,
  signal?: AbortSignal,
): Promise<CatalogResponse> {
  return request(
    `/v1/catalogs/${encodeURIComponent(name)}`,
    {
      method: 'PUT',
      headers: { 'If-Match': String(version) },
      body: JSON.stringify(body),
      signal,
    },
    { timeoutMs: null },
  );
}

export function getCatalogSettings(
  name: string,
  signal?: AbortSignal,
): Promise<CatalogSettingsResponse> {
  return request(`/v1/catalogs/${encodeURIComponent(name)}/settings`, { signal });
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
