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
  addCatalog as addCatalogRequest,
  ApiError,
  createSession,
  deleteCatalog as deleteCatalogRequest,
  deleteSession as deleteSessionRequest,
  listCatalogs,
  listSessions,
  listSessionTurns,
  renameSession as renameSessionRequest,
  updateCatalog as updateCatalogRequest,
} from '../api/client';
import { runTurn } from '../api/sse';
import { readLocal, removeLocal, writeLocal } from '../lib/storage';
import { useToast } from '../components/ui/Toast';
import type {
  AgentTurnInfo,
  CatalogCreateRequest,
  CatalogResponse,
  Message,
  SessionResponse,
} from '../api/types';

const ACTIVE_CATALOG_KEY = 'lakegen.activeCatalog';
const RETAINED_TURNS_KEY = 'lakegen.retainedTurns';
const EMPTY_MESSAGES: Message[] = [];
const SESSION_PAGE_SIZE = 10;
const TURN_PAGE_SIZE = 20;
const MAX_RETAINED_TURNS_BYTES = 200_000;
const SESSION_EXPIRED_MESSAGE = 'This agent session expired. Retry to continue in a new session.';

interface Conversation {
  id: string;
  sessionId: string | null;
  messages: Message[];
  isStreaming: boolean;
  updatedAt: number;
  historyTurnOffset: number;
  historyHasMore: boolean;
  boundCatalogName: string | null;
}

interface LakeGenValue {
  catalogs: CatalogResponse[];
  catalogsError: string | null;
  catalogsLoading: boolean;
  catalogsRefreshing: boolean;
  refreshCatalogs: () => Promise<CatalogResponse[] | null>;
  addCatalog: (body: CatalogCreateRequest, signal?: AbortSignal) => Promise<void>;
  updateCatalog: (
    name: string,
    body: CatalogCreateRequest,
    version: number,
    signal?: AbortSignal,
  ) => Promise<void>;
  removeCatalog: (name: string) => Promise<void>;
  activeCatalogName: string | null;
  setActiveCatalogName: (name: string) => void;
  activeCatalog: CatalogResponse | null;
  isActiveCatalogLocked: boolean;
  sessions: SessionResponse[];
  sessionsLoading: boolean;
  sessionsLoadingMore: boolean;
  sessionsError: string | null;
  sessionsHasMore: boolean;
  loadMoreSessions: () => Promise<void>;
  selectedSessionId: string | null;
  selectSession: (session: SessionResponse) => Promise<void>;
  renameSession: (session: SessionResponse, name: string) => Promise<boolean>;
  deleteSession: (session: SessionResponse) => Promise<boolean>;
  sessionHistoryLoading: boolean;
  sessionHistoryLoadingMore: boolean;
  sessionHistoryHasMore: boolean;
  sessionHistoryError: string | null;
  loadMoreSessionHistory: () => Promise<void>;
  messages: Message[];
  isStreaming: boolean;
  sendError: string | null;
  sendMessage: (text: string) => Promise<boolean>;
  stopStreaming: () => void;
  newConversation: () => void;
}

const LakeGenContext = createContext<LakeGenValue | null>(null);

function uid(prefix: string): string {
  return `${prefix}_${crypto.randomUUID()}`;
}

function isMessage(value: unknown): value is Message {
  if (!value || typeof value !== 'object') return false;
  const message = value as Partial<Message>;
  if (typeof message.id !== 'string' || typeof message.text !== 'string' || typeof message.createdAt !== 'number') {
    return false;
  }
  if (message.role === 'user') return true;
  return message.role === 'assistant' && typeof message.status === 'string';
}

function readRetainedTurns(): Record<string, Message[]> {
  try {
    const stored = JSON.parse(readLocal(RETAINED_TURNS_KEY) ?? '{}') as unknown;
    if (!stored || typeof stored !== 'object' || Array.isArray(stored)) return {};
    return Object.fromEntries(
      Object.entries(stored).flatMap(([sessionId, messages]) => {
        if (!Array.isArray(messages)) return [];
        const valid = messages.filter(isMessage);
        return valid.length > 0 ? [[sessionId, valid] as const] : [];
      }),
    );
  } catch {
    return {};
  }
}

function writeRetainedTurns(sessionId: string, messages: Message[]) {
  const next = { ...readRetainedTurns(), [sessionId]: messages };
  const latest = (msgs: Message[]) => msgs.reduce((t, m) => Math.max(t, m.createdAt), 0);
  const pieces = Object.fromEntries(
    Object.entries(next).map(([id, msgs]) => [id, `${JSON.stringify(id)}:${JSON.stringify(msgs)}`]),
  );
  let size = 2 + Object.values(pieces).join(',').length;
  for (const id of Object.keys(pieces)
    .filter((key) => key !== sessionId)
    .sort((a, b) => latest(next[a]) - latest(next[b]))) {
    if (size <= MAX_RETAINED_TURNS_BYTES) break;
    size -= pieces[id].length + (Object.keys(pieces).length > 1 ? 1 : 0);
    delete pieces[id];
    delete next[id];
  }
  writeLocal(RETAINED_TURNS_KEY, JSON.stringify(next));
}

function clearRetainedTurns(sessionId: string) {
  const next = readRetainedTurns();
  if (!(sessionId in next)) return;
  delete next[sessionId];
  writeLocal(RETAINED_TURNS_KEY, JSON.stringify(next));
}

function retainConversation(conversation: Conversation | undefined) {
  if (!conversation?.sessionId || conversation.messages.length === 0) return;
  writeRetainedTurns(conversation.sessionId, conversation.messages);
}

function messagesFromTurns(turns: AgentTurnInfo[]): Message[] {
  return turns.slice().reverse().flatMap((turn) => {
    const result = turn.result;
    const turnMessages =
      result && typeof result === 'object' && 'turn_messages' in result
        ? result.turn_messages
        : null;
    const rawMessages =
      turnMessages && typeof turnMessages === 'object' && 'messages' in turnMessages
        ? turnMessages.messages
        : null;
    if (!Array.isArray(rawMessages)) return [];

    const parsedCreatedAt = Date.parse(turn.created_at);
    const createdAt = Number.isNaN(parsedCreatedAt) ? Date.now() : parsedCreatedAt;
    const userParts: string[] = [];
    const assistantParts: string[] = [];

    for (const value of rawMessages) {
      if (!value || typeof value !== 'object') continue;
      if ('is_summary' in value && value.is_summary === true) continue;
      const role = 'role' in value ? value.role : null;
      const content = 'content' in value ? value.content : null;
      if ((role !== 'user' && role !== 'assistant') || typeof content !== 'string') continue;
      if (content.trim().length === 0) continue;
      if (role === 'user') userParts.push(content);
      else assistantParts.push(content);
    }

    // The agent records one assistant entry per tool-loop iteration (preamble,
    // intermediate reasoning, final answer). A turn is still a single reply, so
    // merge those entries into one message instead of repeating the role label.
    const finalMessage =
      result && typeof result === 'object' && 'final_message' in result
        && typeof result.final_message === 'string'
        ? result.final_message.trim()
        : '';
    const assistantText = assistantParts.join('\n\n').trim() || finalMessage;

    const messages: Message[] = [];
    if (userParts.length > 0) {
      messages.push({
        id: `history_${turn.id}_user`,
        role: 'user',
        text: userParts.join('\n\n'),
        createdAt,
      });
    }
    if (assistantText.length > 0) {
      messages.push({
        id: `history_${turn.id}_assistant`,
        role: 'assistant',
        text: assistantText,
        status: result.stop_reason === 'completed' ? 'done' : 'incomplete',
        stopReason: typeof result.stop_reason === 'string' ? result.stop_reason : undefined,
        createdAt: createdAt + 1,
      });
    }
    return messages;
  });
}

export function LakeGenProvider({ children }: { children: React.ReactNode }) {
  const { notify } = useToast();
  const [catalogs, setCatalogs] = useState<CatalogResponse[]>([]);
  const [catalogsError, setCatalogsError] = useState<string | null>(null);
  const [catalogsLoading, setCatalogsLoading] = useState(true);
  const [catalogsRefreshing, setCatalogsRefreshing] = useState(false);
  const [activeCatalogName, setActiveCatalogNameState] = useState<string | null>(
    () => readLocal(ACTIVE_CATALOG_KEY),
  );
  const [sessions, setSessions] = useState<SessionResponse[]>([]);
  const [sessionsLoading, setSessionsLoading] = useState(true);
  const [sessionsLoadingMore, setSessionsLoadingMore] = useState(false);
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [sessionsHasMore, setSessionsHasMore] = useState(false);
  const [sessionHistoryLoading, setSessionHistoryLoading] = useState(false);
  const [sessionHistoryLoadingMore, setSessionHistoryLoadingMore] = useState(false);
  const [sessionHistoryError, setSessionHistoryError] = useState<string | null>(null);
  const [conversations, setConversations] = useState<Record<string, Conversation>>({});
  const [activeConversationId, setActiveConversationId] = useState<string | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);
  const catalogsRef = useRef<CatalogResponse[]>([]);
  const hasLoadedCatalogsRef = useRef(false);
  const activeCatalogNameRef = useRef<string | null>(activeCatalogName);
  const sessionsRef = useRef<SessionResponse[]>([]);
  // Titles known locally, keyed by session id. A ``session_named`` event can
  // arrive before the session is in the list, and a list response served before
  // the naming write still carries ``name: null``; merging this map on every
  // commit keeps the title from being dropped or clobbered.
  const sessionNamesRef = useRef<Map<string, string>>(new Map());
  // Renames that have not settled yet, keyed by session id. While one is
  // pending its title stays on screen, and ``fallbackName`` remembers the last
  // title the server is known to hold so a failure can restore it.
  const pendingRenamesRef = useRef<
    Map<string, { name: string; fallbackName: string | null }>
  >(new Map());
  // When each session's rename was saved. Only list responses requested before
  // that moment can still carry the old title and are overruled.
  const confirmedRenamesRef = useRef<Map<string, number>>(new Map());
  // Sessions deleted in this tab. A list response requested before the delete
  // can still contain one, and ids are never reused, so they stay hidden.
  const deletedSessionIdsRef = useRef<Set<string>>(new Set());
  // One in-flight rename per session: the editor closes before the request
  // finishes, so later renames queue behind earlier ones.
  const renameChainsRef = useRef<Map<string, Promise<boolean>>>(new Map());
  const sessionsRevisionRef = useRef(0);
  const sessionsLoadingMoreRef = useRef(false);
  const historyMoreInFlightSessionRef = useRef<string | null>(null);
  const historyMoreAbortRef = useRef<AbortController | null>(null);
  const conversationsRef = useRef(conversations);
  const activeConversationIdRef = useRef(activeConversationId);
  const selectedSessionIdRef = useRef(selectedSessionId);
  const historyAbortRef = useRef<AbortController | null>(null);
  const pendingSessionRef = useRef<Map<string, Promise<string>>>(new Map());
  const abortsRef = useRef(new Map<string, AbortController>());
  const mountedRef = useRef(true);

  // The provider unmounts on sign-out. Stop every active stream and history
  // request so the server stops generating replies for a session nobody sees.
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      for (const controller of abortsRef.current.values()) controller.abort();
      abortsRef.current.clear();
      historyAbortRef.current?.abort();
      historyAbortRef.current = null;
      historyMoreAbortRef.current?.abort();
      historyMoreAbortRef.current = null;
    };
  }, []);

  const activeConversation = activeConversationId ? conversations[activeConversationId] : undefined;
  const messages = activeConversation?.messages ?? EMPTY_MESSAGES;
  const isStreaming = activeConversation?.isStreaming ?? false;
  const sessionHistoryHasMore = activeConversation?.historyHasMore ?? false;
  const updateConversations = useCallback(
    (update: (current: Record<string, Conversation>) => Record<string, Conversation>) => {
      const next = update(conversationsRef.current);
      conversationsRef.current = next;
      setConversations(next);
    },
    [],
  );

  const createConversation = useCallback((): Conversation => {
    const conversation: Conversation = {
      id: uid('conversation'),
      sessionId: null,
      messages: [],
      isStreaming: false,
      updatedAt: Date.now(),
      historyTurnOffset: 0,
      historyHasMore: false,
      boundCatalogName: null,
    };
    updateConversations((current) => ({ ...current, [conversation.id]: conversation }));
    activeConversationIdRef.current = conversation.id;
    setActiveConversationId(conversation.id);
    return conversation;
  }, [updateConversations]);

  const replaceSessions = useCallback((next: SessionResponse[], requestedAt?: number) => {
    const knownNames = sessionNamesRef.current;
    const pendingRenames = pendingRenamesRef.current;
    const confirmedRenames = confirmedRenamesRef.current;
    const deletedSessions = deletedSessionIdsRef.current;
    const visible = next.filter((session) => !deletedSessions.has(session.id));
    const merged = visible.map((session) => {
      const known = knownNames.get(session.id);
      const pending = pendingRenames.get(session.id);
      if (pending) return { ...session, name: pending.name };
      // A response requested before the rename was saved can still carry the
      // previous title, so the local one wins. Responses requested afterwards
      // are taken at face value, which lets a rename made elsewhere show up.
      const confirmedAt = confirmedRenames.get(session.id);
      if (
        known !== undefined &&
        confirmedAt !== undefined &&
        requestedAt !== undefined &&
        requestedAt < confirmedAt
      ) {
        return { ...session, name: known };
      }
      if (session.name != null) {
        knownNames.set(session.id, session.name);
        return session;
      }
      return known === undefined ? session : { ...session, name: known };
    });
    sessionsRef.current = merged;
    setSessions(merged);
  }, []);

  const commitSessions = useCallback(
    (next: SessionResponse[], requestedAt?: number) => {
      sessionsRevisionRef.current += 1;
      replaceSessions(next, requestedAt);
    },
    [replaceSessions],
  );

  const refreshSessionHead = useCallback(async () => {
    const requestedAt = Date.now();
    const page = await listSessions();
    const pageIds = new Set(page.map((session) => session.id));
    const tail = sessionsRef.current.filter((session) => !pageIds.has(session.id));
    commitSessions([...page, ...tail], requestedAt);
    setSessionsHasMore((current) => (
      tail.length > 0 ? current : page.length === SESSION_PAGE_SIZE
    ));
    setSessionsError(null);
  }, [commitSessions]);

  const loadMoreSessions = useCallback(async () => {
    if (sessionsLoadingMoreRef.current) return;
    sessionsLoadingMoreRef.current = true;
    setSessionsLoadingMore(true);
    try {
      // The offset is implied by the rows already loaded, so it is only valid
      // while that set is unchanged. A delete during the request shifts every
      // later server offset, and the page can then skip a session entirely, so
      // drop such a page and ask again from the offset that now applies.
      for (let attempt = 0; attempt < 3; attempt += 1) {
        const loaded = sessionsRef.current;
        const requestedAt = Date.now();
        const page = await listSessions(loaded.length);
        const current = sessionsRef.current;
        const stable =
          current === loaded ||
          (current.length === loaded.length &&
            current.every((session, index) => session.id === loaded[index].id));
        if (!stable) continue;
        const ids = new Set(loaded.map((session) => session.id));
        commitSessions([...current, ...page.filter((session) => !ids.has(session.id))], requestedAt);
        setSessionsHasMore(page.length === SESSION_PAGE_SIZE);
        setSessionsError(null);
        return;
      }
      // Still changing under us; leave “Load more” available to try again.
    } catch (error) {
      setSessionsError(error instanceof Error ? error.message : 'Failed to load sessions');
    } finally {
      sessionsLoadingMoreRef.current = false;
      setSessionsLoadingMore(false);
    }
  }, [commitSessions]);

  const renameSession = useCallback(
    async (session: SessionResponse, name: string): Promise<boolean> => {
      const sessionId = session.id;
      const trimmed = name.trim();
      if (!trimmed || trimmed === (session.name ?? '').trim()) return false;
      // Patch the list in place so the new title shows before the round trip;
      // revert just this row if the server rejects the rename.
      const applyName = (value: string | null) => {
        if (value === null) sessionNamesRef.current.delete(sessionId);
        else sessionNamesRef.current.set(sessionId, value);
        commitSessions(
          sessionsRef.current.map((item) =>
            item.id === sessionId ? { ...item, name: value } : item,
          ),
        );
      };
      // Keep the title the server is known to hold so a failed rename can
      // restore it, including an automatic title that arrives while pending.
      // A rename already queued ahead keeps its fallback, so failing twice
      // still lands on the last saved title.
      const queued = pendingRenamesRef.current.get(sessionId);
      const pending = {
        name: trimmed,
        // An unnamed session keeps its ``null`` fallback when a second rename
        // queues behind the first; only a fresh rename starts from ``session.name``.
        fallbackName: queued ? queued.fallbackName : session.name,
      };
      pendingRenamesRef.current.set(sessionId, pending);
      applyName(trimmed);
      // Only a request that still owns the displayed name may touch it, so an
      // older failure cannot undo a newer rename.
      const ownsName = () => pendingRenamesRef.current.get(sessionId) === pending;
      const chains = renameChainsRef.current;
      const previous = chains.get(sessionId) ?? Promise.resolve(false);
      const request: Promise<boolean> = previous.then(async () => {
        try {
          await renameSessionRequest(sessionId, trimmed);
          if (ownsName()) {
            pendingRenamesRef.current.delete(sessionId);
            confirmedRenamesRef.current.set(sessionId, Date.now());
            // Claim the name back in case a list refresh raced the PATCH.
            applyName(trimmed);
          } else {
            // A newer rename is waiting; if it fails it falls back to this one.
            const newer = pendingRenamesRef.current.get(sessionId);
            if (newer) newer.fallbackName = trimmed;
          }
          return true;
        } catch (error) {
          if (ownsName()) {
            pendingRenamesRef.current.delete(sessionId);
            applyName(pending.fallbackName);
          }
          notify({
            tone: 'error',
            message: error instanceof Error ? error.message : 'Failed to rename session',
          });
          return false;
        }
      });
      chains.set(sessionId, request);
      try {
        return await request;
      } finally {
        if (chains.get(sessionId) === request) chains.delete(sessionId);
      }
    },
    [commitSessions, notify],
  );

  useEffect(() => {
    let active = true;
    const revision = sessionsRevisionRef.current;
    const requestedAt = Date.now();
    listSessions()
      .then((page) => {
        if (!active || sessionsRevisionRef.current !== revision) return;
        replaceSessions(page, requestedAt);
        setSessionsHasMore(page.length === SESSION_PAGE_SIZE);
        setSessionsError(null);
      })
      .catch((error: unknown) => {
        if (active) {
          setSessionsError(error instanceof Error ? error.message : 'Failed to load sessions');
        }
      })
      .finally(() => {
        if (active) setSessionsLoading(false);
      });
    return () => {
      active = false;
    };
  }, [replaceSessions]);

  const selectSession = useCallback(async (session: SessionResponse) => {
    historyAbortRef.current?.abort();
    historyMoreAbortRef.current?.abort();
    historyMoreAbortRef.current = null;
    historyMoreInFlightSessionRef.current = null;
    setSessionHistoryLoadingMore(false);
    const controller = new AbortController();
    historyAbortRef.current = controller;
    selectedSessionIdRef.current = session.id;
    setSelectedSessionId(session.id);
    setSessionHistoryError(null);
    setSendError(null);
    if (session.catalog_name) {
      activeCatalogNameRef.current = session.catalog_name;
      setActiveCatalogNameState(session.catalog_name);
      writeLocal(ACTIVE_CATALOG_KEY, session.catalog_name);
    }

    const existing = Object.values(conversationsRef.current).find(
      (conversation) => conversation.sessionId === session.id,
    );
    if (existing) {
      updateConversations((current) => {
        const conversation = current[existing.id];
        if (!conversation) return current;
        return current;
      });
      activeConversationIdRef.current = existing.id;
      setActiveConversationId(existing.id);
    } else {
      activeConversationIdRef.current = null;
      setActiveConversationId(null);
      setSessionHistoryLoading(true);
    }

    try {
      const page = await listSessionTurns(
        session.id,
        0,
        TURN_PAGE_SIZE,
        controller.signal,
      );
      if (controller.signal.aborted || selectedSessionIdRef.current !== session.id) return;
      const history = messagesFromTurns(page);
      const historyTurnOffset = page.length;
      const historyHasMore = page.length === TURN_PAGE_SIZE;
      const retained = history.length > 0 ? [] : readRetainedTurns()[session.id] ?? [];
      if (history.length > 0) clearRetainedTurns(session.id);
      updateConversations((current) => {
        const previous = Object.values(current).find(
          (conversation) => conversation.sessionId === session.id,
        );
        if (previous?.isStreaming) {
          return {
            ...current,
            [previous.id]: {
              ...previous,
              boundCatalogName: session.catalog_name ?? previous.boundCatalogName,
              historyTurnOffset,
              historyHasMore,
            },
          };
        }
        const id = previous?.id ?? `session_${session.id}`;
        const messages = history.length > 0
          ? history
          : previous && previous.messages.length > 0
            ? previous.messages
            : retained;
        return {
          ...current,
          [id]: {
            id,
            sessionId: session.id,
            messages,
            isStreaming: false,
            updatedAt: Date.parse(session.created_at) || Date.now(),
            boundCatalogName: session.catalog_name ?? previous?.boundCatalogName ?? null,
            historyTurnOffset,
            historyHasMore,
          },
        };
      });
      const applied = Object.values(conversationsRef.current).find(
        (conversation) => conversation.sessionId === session.id,
      );
      if (applied && selectedSessionIdRef.current === session.id) {
        activeConversationIdRef.current = applied.id;
        setActiveConversationId(applied.id);
      }
    } catch (error) {
      if (controller.signal.aborted || selectedSessionIdRef.current !== session.id) return;
      if (error instanceof ApiError && error.body?.code === 'SESSION_NOT_FOUND') {
        deletedSessionIdsRef.current.add(session.id);
        clearRetainedTurns(session.id);
        commitSessions(sessionsRef.current.filter((item) => item.id !== session.id));
        selectedSessionIdRef.current = null;
        setSelectedSessionId(null);
        activeConversationIdRef.current = null;
        setActiveConversationId(null);
        notify({
          tone: 'info',
          message: 'This session expired. Start a new conversation to continue.',
        });
        return;
      }
      if (existing) {
        notify({
          tone: 'error',
          message: error instanceof Error ? error.message : 'Failed to refresh session history',
        });
      } else {
        setSessionHistoryError(
          error instanceof Error ? error.message : 'Failed to load session history',
        );
      }
    } finally {
      if (historyAbortRef.current === controller) {
        historyAbortRef.current = null;
        setSessionHistoryLoading(false);
      }
    }
  }, [notify, updateConversations]);

  const loadMoreSessionHistory = useCallback(async () => {
    const sessionId = selectedSessionIdRef.current;
    const conversationId = activeConversationIdRef.current;
    if (!sessionId || !conversationId || historyMoreInFlightSessionRef.current === sessionId) {
      return;
    }
    const conversation = conversationsRef.current[conversationId];
    if (!conversation?.sessionId || conversation.sessionId !== sessionId) return;
    if (!conversation.historyHasMore) return;

    historyMoreAbortRef.current?.abort();
    const controller = new AbortController();
    historyMoreAbortRef.current = controller;
    historyMoreInFlightSessionRef.current = sessionId;
    setSessionHistoryLoadingMore(true);
    try {
      const page = await listSessionTurns(
        sessionId,
        conversation.historyTurnOffset,
        TURN_PAGE_SIZE,
        controller.signal,
      );
      if (controller.signal.aborted || selectedSessionIdRef.current !== sessionId) return;
      const older = messagesFromTurns(page);
      updateConversations((current) => {
        const currentConversation = current[conversationId];
        if (!currentConversation || currentConversation.sessionId !== sessionId) {
          return current;
        }
        return {
          ...current,
          [conversationId]: {
            ...currentConversation,
            messages: [...older, ...currentConversation.messages],
            historyTurnOffset: currentConversation.historyTurnOffset + page.length,
            historyHasMore: page.length === TURN_PAGE_SIZE,
          },
        };
      });
    } catch (error) {
      if (controller.signal.aborted || selectedSessionIdRef.current !== sessionId) return;
      notify({
        tone: 'error',
        message: error instanceof Error ? error.message : 'Failed to load older messages',
      });
    } finally {
      if (historyMoreAbortRef.current === controller) {
        historyMoreAbortRef.current = null;
        historyMoreInFlightSessionRef.current = null;
        if (selectedSessionIdRef.current === sessionId) {
          setSessionHistoryLoadingMore(false);
        }
      }
    }
  }, [notify, updateConversations]);

  const ensureSession = useCallback((conversationId: string): Promise<string> => {
    const conversation = conversationsRef.current[conversationId];
    if (conversation?.sessionId) return Promise.resolve(conversation.sessionId);

    const pending = pendingSessionRef.current.get(conversationId);
    if (pending) return pending;

    const promise = createSession()
      .then(({ id }) => {
        if (!mountedRef.current) return id;
        updateConversations((current) => {
          const currentConversation = current[conversationId];
          if (!currentConversation) return current;
          return {
            ...current,
            [conversationId]: { ...currentConversation, sessionId: id },
          };
        });
        retainConversation(conversationsRef.current[conversationId]);
        if (activeConversationIdRef.current === conversationId) {
          selectedSessionIdRef.current = id;
          setSelectedSessionId(id);
        }
        void refreshSessionHead().catch((error: unknown) => {
          setSessionsError(error instanceof Error ? error.message : 'Failed to refresh sessions');
        });
        return id;
      })
      .finally(() => {
        pendingSessionRef.current.delete(conversationId);
      });

    pendingSessionRef.current.set(conversationId, promise);
    return promise;
  }, [refreshSessionHead, updateConversations]);

  const updateConversation = useCallback(
    (conversationId: string, update: (conversation: Conversation) => Conversation) => {
      updateConversations((current) => {
        const conversation = current[conversationId];
        if (!conversation) return current;
        return { ...current, [conversationId]: update(conversation) };
      });
    },
    [updateConversations],
  );

  const activeCatalog = useMemo(
    () => catalogs.find((c) => c.name === activeCatalogName) ?? null,
    [catalogs, activeCatalogName],
  );
  const isActiveCatalogLocked = Boolean(activeConversation?.boundCatalogName);

  const updateActiveCatalog = useCallback((name: string | null) => {
    activeCatalogNameRef.current = name;
    setActiveCatalogNameState(name);
    if (name) writeLocal(ACTIVE_CATALOG_KEY, name);
    else removeLocal(ACTIVE_CATALOG_KEY);
  }, []);

  const setActiveCatalogName = useCallback(
    (name: string) => {
      const conversationId = activeConversationIdRef.current;
      const boundCatalogName = conversationId
        ? conversationsRef.current[conversationId]?.boundCatalogName
        : null;
      if (boundCatalogName) return;
      updateActiveCatalog(name);
    },
    [updateActiveCatalog],
  );

  const refreshCatalogs = useCallback(async (): Promise<CatalogResponse[] | null> => {
    const isInitialLoad = !hasLoadedCatalogsRef.current;
    if (isInitialLoad) setCatalogsLoading(true);
    else setCatalogsRefreshing(true);
    try {
      const next = await listCatalogs();
      catalogsRef.current = next;
      setCatalogs(next);
      setCatalogsError(null);
      const current = activeCatalogNameRef.current;
      const nextActive =
        current && next.some((catalog) => catalog.name === current)
          ? current
          : next.length === 1
            ? next[0].name
            : null;
      updateActiveCatalog(nextActive);
      if (current && current !== nextActive) {
        notify({
          tone: 'info',
          message: 'The active catalog is no longer available. Select a catalog before sending a request.',
        });
      }
      hasLoadedCatalogsRef.current = true;
      return next;
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Failed to load catalogs';
      setCatalogsError(message);
      if (!isInitialLoad) notify({ tone: 'error', message });
      return null;
    } finally {
      if (isInitialLoad) setCatalogsLoading(false);
      else setCatalogsRefreshing(false);
    }
  }, [notify, updateActiveCatalog]);

  useEffect(() => {
    void refreshCatalogs();
  }, [refreshCatalogs]);

  const addCatalog = useCallback(async (body: CatalogCreateRequest, signal?: AbortSignal) => {
    const created = await addCatalogRequest(body, signal);
    const next = [...catalogsRef.current.filter((catalog) => catalog.name !== created.name), created];
    catalogsRef.current = next;
    setCatalogs(next);
    if (!activeCatalogNameRef.current && next.length === 1) updateActiveCatalog(created.name);
  }, [updateActiveCatalog]);

  const updateCatalog = useCallback(
    async (
      name: string,
      body: CatalogCreateRequest,
      version: number,
      signal?: AbortSignal,
    ) => {
      const updated = await updateCatalogRequest(name, body, version, signal);
      const existing = catalogsRef.current.some(
        (catalog) => catalog.name === updated.name,
      );
      const next = existing
        ? catalogsRef.current.map((catalog) =>
            catalog.name === updated.name ? updated : catalog,
          )
        : [...catalogsRef.current, updated];
      catalogsRef.current = next;
      setCatalogs(next);
    },
    [],
  );

  const removeCatalog = useCallback(async (name: string) => {
    await deleteCatalogRequest(name);
    const next = catalogsRef.current.filter((catalog) => catalog.name !== name);
    catalogsRef.current = next;
    setCatalogs(next);
    if (activeCatalogNameRef.current === name) {
      updateActiveCatalog(next.length === 1 ? next[0].name : null);
      notify({
        tone: 'info',
        message: 'Select a catalog before sending a request.',
      });
    }
  }, [notify, updateActiveCatalog]);

  const stopStreaming = useCallback(() => {
    const conversationId = activeConversationIdRef.current;
    if (conversationId) abortsRef.current.get(conversationId)?.abort();
  }, []);

  const newConversation = useCallback(() => {
    historyAbortRef.current?.abort();
    historyAbortRef.current = null;
    historyMoreAbortRef.current?.abort();
    historyMoreAbortRef.current = null;
    historyMoreInFlightSessionRef.current = null;
    setSessionHistoryLoadingMore(false);
    activeConversationIdRef.current = null;
    setActiveConversationId(null);
    selectedSessionIdRef.current = null;
    setSelectedSessionId(null);
    setSessionHistoryError(null);
    setSessionHistoryLoading(false);
    setSendError(null);
  }, []);

  const deleteSession = useCallback(
    async (session: SessionResponse): Promise<boolean> => {
      const sessionId = session.id;
      const bound = Object.values(conversationsRef.current).filter(
        (conversation) => conversation.sessionId === sessionId,
      );
      if (bound.some((conversation) => conversation.isStreaming)) {
        notify({
          tone: 'error',
          message: 'Wait for the response to finish before deleting this session.',
        });
        return false;
      }
      try {
        await deleteSessionRequest(sessionId);
      } catch (error) {
        notify({
          tone: 'error',
          message: error instanceof Error ? error.message : 'Failed to delete session',
        });
        return false;
      }
      // The session is gone: keep it out of every later list response, drop the
      // bookkeeping tied to it, and forget its cached turns.
      deletedSessionIdsRef.current.add(sessionId);
      sessionNamesRef.current.delete(sessionId);
      pendingRenamesRef.current.delete(sessionId);
      confirmedRenamesRef.current.delete(sessionId);
      renameChainsRef.current.delete(sessionId);
      clearRetainedTurns(sessionId);
      if (bound.length > 0) {
        updateConversations((current) => {
          const next = { ...current };
          for (const conversation of bound) delete next[conversation.id];
          return next;
        });
      }
      commitSessions(sessionsRef.current.filter((item) => item.id !== sessionId));
      if (
        selectedSessionIdRef.current === sessionId ||
        bound.some((conversation) => conversation.id === activeConversationIdRef.current)
      ) {
        newConversation();
      }
      notify({ tone: 'success', message: 'Session deleted.' });
      return true;
    },
    [commitSessions, newConversation, notify, updateConversations],
  );

  const patchAssistant = useCallback(
    (conversationId: string, id: string, patch: (message: Message) => Message) => {
      updateConversation(conversationId, (conversation) => ({
        ...conversation,
        updatedAt: Date.now(),
        messages: conversation.messages.map((message) => (message.id === id ? patch(message) : message)),
      }));
    },
    [updateConversation],
  );

  const sendMessage = useCallback(
    async (text: string): Promise<boolean> => {
      const trimmed = text.trim();
      if (!trimmed) return false;

      const conversation =
        activeConversationIdRef.current && conversationsRef.current[activeConversationIdRef.current]
          ? conversationsRef.current[activeConversationIdRef.current]
          : createConversation();
      if (conversation.isStreaming) {
        setSendError('A response is already being generated.');
        return false;
      }
      const catalogName = conversation.boundCatalogName ?? activeCatalogNameRef.current;
      if (!catalogName) {
        setSendError('Select an active catalog before sending a message.');
        return false;
      }

      const assistantId = uid('msg');
      updateConversation(conversation.id, (current) => ({
        ...current,
        isStreaming: true,
        updatedAt: Date.now(),
        boundCatalogName: current.boundCatalogName ?? catalogName,
        messages: [
          ...current.messages,
          { id: uid('msg'), role: 'user', text: trimmed, createdAt: Date.now() },
          { id: assistantId, role: 'assistant', text: '', status: 'streaming', createdAt: Date.now() },
        ],
      }));

      let sessionId: string;
      try {
        sessionId = await ensureSession(conversation.id);
      } catch (err) {
        if (!mountedRef.current) return true;
        const message = err instanceof Error ? err.message : 'Could not start a conversation.';
        setSendError(message);
        notify({ tone: 'error', message });
        patchAssistant(conversation.id, assistantId, (item) => ({
          ...item,
          role: 'assistant',
          status: 'error',
          errorMessage: message,
          errorCode: err instanceof ApiError ? err.body?.code : undefined,
        }));
        updateConversation(conversation.id, (current) => ({
          ...current,
          isStreaming: false,
          boundCatalogName: conversation.boundCatalogName,
        }));
        return true;
      }

      // The provider unmounted while the session was being created. Do not
      // start a stream for a provider that no longer exists.
      if (!mountedRef.current) return true;

      setSendError(null);
      const controller = new AbortController();
      abortsRef.current.set(conversation.id, controller);

      const expireSession = () => {
        updateConversation(conversation.id, (current) => ({ ...current, sessionId: null }));
        if (mountedRef.current) {
          notify({ tone: 'info', message: 'The agent session expired. Retry the request to continue.' });
        }
      };

      try {
        let streamError = false;
        const { turnDone } = await runTurn(
          sessionId,
          {
            text: trimmed,
            catalog_name: catalogName,
          },
          (event) => {
            if (!mountedRef.current) return;
            if (event.type === 'text_delta') {
              patchAssistant(conversation.id, assistantId, (m) => ({
                ...m,
                text: m.text + event.data.text,
              }));
            } else if (event.type === 'session_named') {
              // The server titled the session from this turn's first message.
              // Record the name before committing: the sessions list may not
              // contain the row yet, and the commit applies it when it does.
              // A rename in flight owns the title, but remembers this automatic
              // one so a failure can fall back to it. A saved rename means the
              // event is stale, so drop it.
              const pending = pendingRenamesRef.current.get(event.data.id);
              if (pending) {
                pending.fallbackName = event.data.name;
              } else if (!confirmedRenamesRef.current.has(event.data.id)) {
                sessionNamesRef.current.set(event.data.id, event.data.name);
                commitSessions(sessionsRef.current);
              }
            } else if (event.type === 'turn_done') {
              clearRetainedTurns(sessionId);
              updateConversation(conversation.id, (current) => ({
                ...current,
                updatedAt: Date.now(),
                historyTurnOffset: current.historyTurnOffset + 1,
                messages: current.messages.map((message) =>
                  message.id === assistantId
                    ? {
                      ...message,
                      role: 'assistant',
                      status: event.data.stop_reason === 'completed' ? 'done' : 'incomplete',
                      stopReason: event.data.stop_reason,
                    }
                    : message,
                ),
              }));
            } else if (event.type === 'error') {
              streamError = true;
              const sessionExpired = event.data.code === 'SESSION_NOT_FOUND';
              if (sessionExpired) expireSession();
              patchAssistant(conversation.id, assistantId, (m) => ({
                ...m,
                role: 'assistant',
                status: 'error',
                errorMessage: sessionExpired ? SESSION_EXPIRED_MESSAGE : event.data.message,
                errorCode: event.data.code,
                retryText: sessionExpired ? trimmed : undefined,
              }));
            }
          },
          controller.signal,
        );
        if (!streamError && !turnDone) {
          patchAssistant(conversation.id, assistantId, (m) => ({
            ...m,
            role: 'assistant',
            status: 'incomplete',
          }));
        }
      } catch (err) {
        if (controller.signal.aborted) {
          patchAssistant(conversation.id, assistantId, (m) => ({
            ...m,
            role: 'assistant',
            status: 'stopped',
          }));
        } else {
          const sessionExpired = err instanceof ApiError && err.body?.code === 'SESSION_NOT_FOUND';
          if (sessionExpired) expireSession();
          patchAssistant(conversation.id, assistantId, (m) => ({
            ...m,
            role: 'assistant',
            status: 'error',
            errorMessage: sessionExpired
              ? SESSION_EXPIRED_MESSAGE
              : err instanceof ApiError
                ? err.message
                : err instanceof Error
                  ? err.message
                  : 'Turn failed',
            errorCode: err instanceof ApiError ? err.body?.code : undefined,
            retryText: sessionExpired ? trimmed : undefined,
          }));
        }
      } finally {
        if (abortsRef.current.get(conversation.id) === controller) {
          abortsRef.current.delete(conversation.id);
          updateConversation(conversation.id, (current) => ({ ...current, isStreaming: false }));
        }
        const current = conversationsRef.current[conversation.id];
        const last = current?.messages[current.messages.length - 1];
        const persisted = last?.role === 'assistant' && last.status === 'done';
        if (current?.sessionId && !persisted) retainConversation(current);
      }
      return true;
    },
    [createConversation, commitSessions, ensureSession, notify, patchAssistant, updateConversation],
  );

  const value: LakeGenValue = {
    catalogs,
    catalogsError,
    catalogsLoading,
    catalogsRefreshing,
    refreshCatalogs,
    addCatalog,
    updateCatalog,
    removeCatalog,
    activeCatalogName,
    setActiveCatalogName,
    activeCatalog,
    isActiveCatalogLocked,
    sessions,
    sessionsLoading,
    sessionsLoadingMore,
    sessionsError,
    sessionsHasMore,
    loadMoreSessions,
    selectedSessionId,
    selectSession,
    renameSession,
    deleteSession,
    sessionHistoryLoading,
    sessionHistoryLoadingMore,
    sessionHistoryHasMore,
    sessionHistoryError,
    loadMoreSessionHistory,
    messages,
    isStreaming,
    sendError,
    sendMessage,
    stopStreaming,
    newConversation,
  };

  return <LakeGenContext.Provider value={value}>{children}</LakeGenContext.Provider>;
}

export function useLakeGen(): LakeGenValue {
  const context = useContext(LakeGenContext);
  if (!context) throw new Error('useLakeGen must be used within LakeGenProvider');
  return context;
}

