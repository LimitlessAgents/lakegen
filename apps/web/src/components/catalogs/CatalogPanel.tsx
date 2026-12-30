import React, { useEffect, useRef, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { Loader2Icon, XIcon } from 'lucide-react';
import type {
  CatalogCreateRequest,
  CatalogResponse,
  CatalogSettingsResponse,
  CatalogType,
  ErrorCode,
  SqlDatabaseType,
} from '../../api/types';
import { ApiError, getCatalogSettings } from '../../api/client';
import { presentError } from '../../api/errors';
import { useLakeGen } from '../../state/LakeGenContext';
import { Button } from '../ui/Button';
import { Checkbox } from '../ui/Checkbox';
import { Field } from '../ui/Field';
import { IconButton } from '../ui/IconButton';
import { useToast } from '../ui/Toast';
import { TypeBadge } from '../ui/TypeBadge';
import { ConnectStatusDialog, type ConnectStatus } from './ConnectStatusDialog';

const CONNECTION_TIMEOUT_MS = 30_000;

const typeOptions: { value: CatalogType; title: string; description: string }[] = [
  { value: 'glue', title: 'Glue', description: 'AWS Glue Data Catalog' },
  { value: 'rest', title: 'REST', description: 'Iceberg REST catalog' },
  { value: 'sql', title: 'SQL', description: 'JDBC-backed catalog' },
];

interface CatalogPanelProps {
  open: boolean;
  catalog: CatalogResponse | null;
  onClose: () => void;
}

function omitEmpty(value: string): string | undefined {
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : undefined;
}

/** Preserve credentials exactly, while treating whitespace-only input as blank. */
function secretValue(value: string): string | undefined {
  return value.trim().length > 0 ? value : undefined;
}

function parsePort(raw: string, fallback: number): number | undefined {
  const trimmed = raw.trim();
  if (trimmed.length === 0) return fallback;
  const n = Number(trimmed);
  if (!Number.isInteger(n) || n < 1 || n > 65535) return undefined;
  return n;
}

export function CatalogPanel({ open, catalog, onClose }: CatalogPanelProps) {
  const { addCatalog, updateCatalog, catalogs, refreshCatalogs } = useLakeGen();
  const { notify } = useToast();
  const editing = catalog !== null;
  const catalogName = catalog?.name ?? null;
  const [type, setType] = useState<CatalogType>('glue');
  const [name, setName] = useState('');
  const [warehouse, setWarehouse] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<ErrorCode | null>(null);
  const [connectStatus, setConnectStatus] = useState<ConnectStatus | null>(null);
  const [loadingSettings, setLoadingSettings] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [configuredSecrets, setConfiguredSecrets] = useState<Set<string>>(new Set());
  const [clearedSecrets, setClearedSecrets] = useState<Set<string>>(new Set());
  const connectAbortRef = useRef<AbortController | null>(null);
  const timeoutRef = useRef<number | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLElement>(null);

  const [region, setRegion] = useState('');
  const [endpoint, setEndpoint] = useState('');
  const [accessKey, setAccessKey] = useState('');
  const [secretKey, setSecretKey] = useState('');

  const [glueId, setGlueId] = useState('');
  const [glueEndpoint, setGlueEndpoint] = useState('');
  const [glueRegion, setGlueRegion] = useState('');

  const [uri, setUri] = useState('');
  const [token, setToken] = useState('');
  const [credential, setCredential] = useState('');
  const [oauth2Uri, setOauth2Uri] = useState('');
  const [scope, setScope] = useState('');
  const [signingName, setSigningName] = useState('');
  const [signingRegion, setSigningRegion] = useState('');
  const [signingV4, setSigningV4] = useState(false);

  const [host, setHost] = useState('');
  const [port, setPort] = useState('5432');
  const [database, setDatabase] = useState('');
  const [user, setUser] = useState('');
  const [password, setPassword] = useState('');
  const [databaseType, setDatabaseType] = useState<SqlDatabaseType>('postgresql');

  const sqlPort = parsePort(port, 5432);
  const sqlite = type === 'sql' && databaseType === 'sqlite';
  const duplicateName =
    !editing && catalogs.some((item) => item.name === name.trim());
  const effectiveName = editing ? (catalogName ?? '') : name.trim();
  const canSubmit =
    effectiveName.length > 0 &&
    !duplicateName &&
    warehouse.trim().length > 0 &&
    (type !== 'rest' || uri.trim().length > 0) &&
    (type !== 'sql' ||
      (database.trim().length > 0 &&
        (sqlite ||
          (host.trim().length > 0 &&
            user.trim().length > 0 &&
            sqlPort !== undefined))));

  function reset() {
    setName('');
    setWarehouse('');
    setError(null);
    setErrorCode(null);
    setConnectStatus(null);
    setConfiguredSecrets(new Set());
    setClearedSecrets(new Set());
    setRegion('');
    setEndpoint('');
    setAccessKey('');
    setSecretKey('');
    setGlueId('');
    setGlueEndpoint('');
    setGlueRegion('');
    setUri('');
    setToken('');
    setCredential('');
    setOauth2Uri('');
    setScope('');
    setSigningName('');
    setSigningRegion('');
    setSigningV4(false);
    setHost('');
    setPort('5432');
    setDatabase('');
    setUser('');
    setPassword('');
    setDatabaseType('postgresql');
  }

  function applySettings(settings: CatalogSettingsResponse) {
    setType(settings.catalog_type as CatalogType);
    setName(settings.name);
    setWarehouse(settings.warehouse);
    setRegion(settings.region ?? '');
    setEndpoint(settings.endpoint ?? '');
    setGlueId(settings.glue_catalog_id ?? '');
    setGlueEndpoint(settings.glue_endpoint ?? '');
    setGlueRegion(settings.glue_region ?? '');
    setUri(settings.rest_catalog_url ?? '');
    setOauth2Uri(settings.oauth2_uri ?? '');
    setScope(settings.scope ?? '');
    setSigningName(settings.rest_signing_name ?? '');
    setSigningRegion(settings.rest_signing_region ?? '');
    setSigningV4(settings.rest_signing_v_4 ?? false);
    setHost(settings.host ?? '');
    setPort(String(settings.port ?? 5432));
    setDatabase(settings.database ?? '');
    setUser(settings.username ?? '');
    setDatabaseType(
      settings.database_type === 'sqlite' ? 'sqlite' : 'postgresql',
    );
    setConfiguredSecrets(new Set(settings.configured_secrets));
    setClearedSecrets(new Set());
  }

  function cancelConnection() {
    connectAbortRef.current?.abort('cancelled');
    setConnectStatus(null);
  }

  useEffect(() => {
    if (open) {
      previousFocusRef.current = document.activeElement as HTMLElement;
      window.setTimeout(() => closeButtonRef.current?.focus(), 0);
      return;
    }

    reset();
    setLoadingSettings(false);
    setLoadError(null);
    setReloadKey(0);
    previousFocusRef.current?.focus();
  }, [open]);

  useEffect(() => {
    if (!open) return;

    reset();
    setLoadError(null);
    if (!catalogName) {
      setLoadingSettings(false);
      return;
    }

    const controller = new AbortController();
    setLoadingSettings(true);
    void (async () => {
      try {
        const settings = await getCatalogSettings(catalogName, controller.signal);
        if (controller.signal.aborted) return;
        applySettings(settings);
        setLoadingSettings(false);
      } catch (err) {
        if (controller.signal.aborted) return;
        setLoadError(
          err instanceof Error ? err.message : 'Could not load catalog settings.',
        );
        setLoadingSettings(false);
      }
    })();

    return () => controller.abort();
  }, [open, catalogName, reloadKey]);

  useEffect(() => {
    if (!open) return;

    function onKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape' && !connectStatus) onClose();
    }

    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [connectStatus, onClose, open]);

  useEffect(() => {
    return () => {
      connectAbortRef.current?.abort();
      if (timeoutRef.current !== null) window.clearTimeout(timeoutRef.current);
    };
  }, []);

  function trapFocus(event: React.KeyboardEvent<HTMLElement>) {
    if (event.key !== 'Tab') return;
    const focusable = panelRef.current?.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    );
    if (!focusable || focusable.length === 0) return;

    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function markCleared(field: string, cleared: boolean) {
    setClearedSecrets((current) => {
      const next = new Set(current);
      if (cleared) next.add(field);
      else next.delete(field);
      return next;
    });
  }

  function changeSecret(
    field: string,
    value: string,
    setValue: (next: string) => void,
  ) {
    setValue(value);
    if (value.length > 0 && clearedSecrets.has(field)) {
      markCleared(field, false);
    }
  }

  function toggleClearSecret(field: string, setValue: (next: string) => void) {
    if (clearedSecrets.has(field)) {
      markCleared(field, false);
      return;
    }
    setValue('');
    markCleared(field, true);
  }

  function secretFieldValue(field: string, value: string): string | null | undefined {
    const provided = secretValue(value);
    if (provided !== undefined) return provided;
    return clearedSecrets.has(field) ? null : undefined;
  }

  function secretHint(field: string, fallback?: string): string | undefined {
    if (editing && configuredSecrets.has(field)) {
      return clearedSecrets.has(field)
        ? 'Saved value will be removed when you save.'
        : 'A value is saved. Leave blank to keep it, or enter a new value to replace it.';
    }
    return fallback;
  }

  function secretAction(field: string, setValue: (next: string) => void) {
    if (!editing || !configuredSecrets.has(field)) return undefined;
    return {
      label: clearedSecrets.has(field) ? 'Undo remove' : 'Remove saved value',
      onClick: () => toggleClearSecret(field, setValue),
    };
  }

  function secretPlaceholder(field: string, fallback: string): string {
    return editing && configuredSecrets.has(field) && !clearedSecrets.has(field)
      ? 'Leave blank to keep saved value'
      : fallback;
  }

  function s3Fields() {
    return {
      region: omitEmpty(region),
      endpoint: omitEmpty(endpoint),
      access_key: secretFieldValue('access_key', accessKey),
      secret_key: secretFieldValue('secret_key', secretKey),
    };
  }

  function buildBody(): CatalogCreateRequest {
    const base = {
      lakehouse: 'iceberg' as const,
      name: effectiveName,
      warehouse: warehouse.trim(),
      ...s3Fields(),
    };
    if (type === 'glue') {
      return {
        ...base,
        catalog_type: 'glue',
        glue_catalog_id: omitEmpty(glueId),
        glue_endpoint: omitEmpty(glueEndpoint),
        glue_region: omitEmpty(glueRegion),
      };
    }
    if (type === 'rest') {
      return {
        ...base,
        catalog_type: 'rest',
        rest_catalog_url: uri.trim(),
        token: secretFieldValue('token', token),
        credential: secretFieldValue('credential', credential),
        oauth2_uri: omitEmpty(oauth2Uri),
        scope: omitEmpty(scope),
        rest_signing_name: omitEmpty(signingName),
        rest_signing_region: omitEmpty(signingRegion),
        rest_signing_v_4: signingV4,
      };
    }
    if (sqlite) {
      return {
        ...base,
        catalog_type: 'sql',
        database_type: 'sqlite',
        database: database.trim(),
      };
    }
    return {
      ...base,
      catalog_type: 'sql',
      database_type: 'postgresql',
      host: host.trim(),
      port: sqlPort,
      username: user.trim(),
      password: secretFieldValue('password', password),
      database: database.trim(),
    };
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (connectStatus) return;
    if (!canSubmit) {
      const message = duplicateName
        ? 'Choose a unique catalog name.'
        : 'Complete the required fields and correct any invalid values.';
      setError(message);
      event.currentTarget.querySelector<HTMLElement>(':invalid')?.focus();
      return;
    }
    const nameForRequest = effectiveName;
    const controller = new AbortController();
    connectAbortRef.current = controller;
    setConnectStatus('connecting');
    setError(null);
    setErrorCode(null);
    // TODO(backend): the server-side catalog test also needs an enforced timeout.
    timeoutRef.current = window.setTimeout(
      () => controller.abort('timeout'),
      CONNECTION_TIMEOUT_MS,
    );
    const successMessage = editing
      ? `Saved changes to ${nameForRequest}.`
      : `Connected ${nameForRequest}.`;
    try {
      if (editing) {
        await updateCatalog(nameForRequest, buildBody(), controller.signal);
      } else {
        await addCatalog(buildBody(), controller.signal);
      }
      reset();
      onClose();
      notify({ tone: 'success', message: successMessage });
    } catch (err) {
      if (controller.signal.reason === 'cancelled') return;
      const timedOut = controller.signal.reason === 'timeout';
      if (timedOut) {
        const latest = await refreshCatalogs();
        if (
          !editing &&
          latest?.some((item) => item.name === nameForRequest)
        ) {
          reset();
          onClose();
          notify({ tone: 'success', message: successMessage });
          return;
        }
      }
      const apiError = err instanceof ApiError ? err : null;
      const presentation = presentError(apiError?.body?.code);
      // Prefer the server's code-specific message. When the server could not
      // be parsed or the request never reached it, fall back to the
      // presentation copy so the user still gets actionable guidance.
      const timeoutMessage = editing
        ? 'Saving took longer than 30 seconds. The catalog may still have been updated; refresh before trying again.'
        : 'The connection attempt took longer than 30 seconds. The catalog may still be created; refresh before retrying the same name.';
      const message = timedOut
        ? timeoutMessage
        : apiError?.body?.message
          ? apiError.message
          : `${presentation.title}. ${presentation.hint}`;
      setError(message);
      setErrorCode(apiError?.body?.code ?? null);
      setConnectStatus('error');
    } finally {
      if (timeoutRef.current !== null) {
        window.clearTimeout(timeoutRef.current);
        timeoutRef.current = null;
      }
      connectAbortRef.current = null;
    }
  }

  const busy = connectStatus !== null;
  const loadingPanel = editing && loadingSettings;
  const loadFailed = editing && loadError !== null;

  return (
    <AnimatePresence>
      {open && (
        <>
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.15 }}
            onClick={() => {
              if (!busy) onClose();
            }}
            className="fixed inset-0 z-overlay bg-ink/10"
          />

          <motion.aside
            role="dialog"
            aria-modal="true"
            aria-label={editing ? `Edit ${catalogName}` : 'Add catalog'}
            ref={panelRef}
            onKeyDown={trapFocus}
            initial={{ x: 24, opacity: 0 }}
            animate={{ x: 0, opacity: 1 }}
            exit={{ x: 24, opacity: 0 }}
            transition={{ duration: 0.2, ease: 'easeOut' }}
            className="fixed right-0 top-0 z-panel flex h-full w-full flex-col border-l border-line bg-panel shadow-pop sm:w-[460px]"
          >
            <div className="flex h-header shrink-0 items-center border-b border-line px-5">
              <h2 className="text-[13px] font-medium text-ink">
                {editing ? 'Edit catalog' : 'Add catalog'}
              </h2>
              <IconButton
                onClick={onClose}
                disabled={busy}
                ref={closeButtonRef}
                label="Close"
                className="ml-auto h-6 w-6 border-0"
              >
                <XIcon className="h-4 w-4" strokeWidth={2} />
              </IconButton>
            </div>

            <form onSubmit={submit} className="flex min-h-0 flex-1 flex-col">
              {loadingPanel ? (
                <div
                  role="status"
                  aria-live="polite"
                  className="flex flex-1 flex-col items-center justify-center gap-2 px-5 text-[13px] text-ink-muted"
                >
                  <Loader2Icon
                    className="h-4 w-4 animate-spin"
                    strokeWidth={1.75}
                  />
                  Loading catalog settings…
                </div>
              ) : loadFailed ? (
                <div className="flex flex-1 flex-col justify-center px-5">
                  <div role="alert">
                    <p className="text-[13px] font-medium text-ink">
                      Could not load catalog settings
                    </p>
                    <p className="mt-1 text-[13px] leading-snug text-ink-muted">
                      {loadError}
                    </p>
                  </div>
                  <div className="mt-3">
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => setReloadKey((key) => key + 1)}
                    >
                      Retry
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="lg-scroll flex-1 space-y-6 overflow-y-auto px-5 py-5">
                  <section>
                    <h3 className="mb-2 text-2xs font-medium uppercase tracking-wider text-ink-faint">
                      Catalog type
                    </h3>
                    {editing ? (
                      <>
                        <div className="flex items-center gap-2 rounded-lg border border-line bg-canvas px-3 py-2">
                          <TypeBadge type={type} />
                          <span className="text-[12px] text-ink-muted">
                            {
                              typeOptions.find((option) => option.value === type)
                                ?.description
                            }
                          </span>
                        </div>
                        <p className="mt-1 text-xs text-ink-faint">
                          Catalog type cannot be changed after creation.
                        </p>
                      </>
                    ) : (
                      <div className="grid grid-cols-3 gap-2">
                        {typeOptions.map((option) => (
                          <button
                            key={option.value}
                            type="button"
                            onClick={() => setType(option.value)}
                            aria-pressed={type === option.value}
                            className={`rounded-lg border px-2.5 py-2 text-left transition-colors duration-150 ${
                              type === option.value
                                ? 'border-accent bg-accent-soft'
                                : 'border-line hover:border-line-strong hover:bg-line-soft/60'
                            }`}
                          >
                            <div className="font-mono text-[12px] font-medium text-ink">
                              {option.title}
                            </div>
                            <div className="mt-0.5 text-[11px] leading-tight text-ink-muted">
                              {option.description}
                            </div>
                          </button>
                        ))}
                      </div>
                    )}
                  </section>

                  <section className="space-y-3">
                    <h3 className="text-2xs font-medium uppercase tracking-wider text-ink-faint">
                      Identity
                    </h3>
                    <Field
                      label="Catalog name"
                      value={name}
                      onChange={setName}
                      placeholder="production"
                      mono
                      required
                      readOnly={editing}
                      hint={
                        editing
                          ? 'Catalog names cannot be changed.'
                          : duplicateName
                            ? 'A catalog with this name already exists.'
                            : undefined
                      }
                    />
                    <Field
                      label="Warehouse location"
                      value={warehouse}
                      onChange={setWarehouse}
                      placeholder="s3://bucket/warehouse"
                      mono
                      required
                    />
                  </section>

                  <section className="space-y-3">
                    <h3 className="text-2xs font-medium uppercase tracking-wider text-ink-faint">
                      Object storage
                    </h3>
                    <Field
                      label="Region"
                      value={region}
                      onChange={setRegion}
                      placeholder="us-east-1"
                      mono
                    />
                    <Field
                      label="S3 endpoint"
                      value={endpoint}
                      onChange={setEndpoint}
                      placeholder="https://s3.amazonaws.com"
                      mono
                    />
                    <Field
                      label="Access key ID"
                      value={accessKey}
                      onChange={(value) =>
                        changeSecret('access_key', value, setAccessKey)
                      }
                      placeholder={secretPlaceholder('access_key', 'AKIA…')}
                      mono
                      hint={secretHint(
                        'access_key',
                        'Leave blank to use the default AWS credential chain.',
                      )}
                      hintAction={secretAction('access_key', setAccessKey)}
                    />
                    <Field
                      label="Secret access key"
                      value={secretKey}
                      onChange={(value) =>
                        changeSecret('secret_key', value, setSecretKey)
                      }
                      placeholder={secretPlaceholder(
                        'secret_key',
                        '••••••••••••••••',
                      )}
                      secret
                      hint={secretHint('secret_key')}
                      hintAction={secretAction('secret_key', setSecretKey)}
                    />
                  </section>

                  {type === 'glue' && (
                    <section className="space-y-3">
                      <h3 className="text-2xs font-medium uppercase tracking-wider text-ink-faint">
                        Glue
                      </h3>
                      <Field
                        label="Glue catalog ID"
                        value={glueId}
                        onChange={setGlueId}
                        placeholder="123456789012"
                        mono
                      />
                    </section>
                  )}

                  {type === 'rest' && (
                    <section className="space-y-3">
                      <h3 className="text-2xs font-medium uppercase tracking-wider text-ink-faint">
                        REST catalog
                      </h3>
                      <Field
                        label="Catalog URI"
                        value={uri}
                        onChange={setUri}
                        placeholder="https://catalog.internal/api"
                        mono
                        required
                      />
                      <Field
                        label="Bearer token"
                        value={token}
                        onChange={(value) =>
                          changeSecret('token', value, setToken)
                        }
                        placeholder={secretPlaceholder('token', 'optional')}
                        secret
                        hint={secretHint('token')}
                        hintAction={secretAction('token', setToken)}
                      />
                      <Field
                        label="Credential"
                        value={credential}
                        onChange={(value) =>
                          changeSecret('credential', value, setCredential)
                        }
                        placeholder={secretPlaceholder(
                          'credential',
                          'client:secret',
                        )}
                        secret
                        hint={secretHint('credential')}
                        hintAction={secretAction('credential', setCredential)}
                      />
                      <Field
                        label="OAuth2 server URI"
                        value={oauth2Uri}
                        onChange={setOauth2Uri}
                        placeholder="https://auth.internal/oauth2/token"
                        mono
                      />
                      <Field
                        label="OAuth2 scope"
                        value={scope}
                        onChange={setScope}
                        placeholder="catalog"
                        mono
                      />
                      <Field
                        label="SigV4 signing name"
                        value={signingName}
                        onChange={setSigningName}
                        placeholder="execute-api"
                        mono
                      />
                      <Field
                        label="SigV4 signing region"
                        value={signingRegion}
                        onChange={setSigningRegion}
                        placeholder="us-east-1"
                        mono
                      />
                      <Checkbox
                        label="Sign REST requests with AWS SigV4"
                        checked={signingV4}
                        onChange={setSigningV4}
                      />
                    </section>
                  )}

                  {type === 'sql' && (
                    <section className="space-y-3">
                      <h3 className="text-2xs font-medium uppercase tracking-wider text-ink-faint">
                        {sqlite ? 'SQLite' : 'PostgreSQL'}
                      </h3>
                      {sqlite ? (
                        <Field
                          label="Database file"
                          value={database}
                          onChange={setDatabase}
                          placeholder="/data/catalog.db"
                          mono
                          required
                        />
                      ) : (
                        <>
                          <div className="grid grid-cols-[1fr_96px] gap-3">
                            <Field
                              label="Host"
                              value={host}
                              onChange={setHost}
                              placeholder="db.internal"
                              mono
                              required
                            />
                            <Field
                              label="Port"
                              value={port}
                              onChange={setPort}
                              placeholder="5432"
                              mono
                              hint={
                                sqlPort === undefined
                                  ? 'Port must be 1–65535.'
                                  : undefined
                              }
                            />
                          </div>
                          <Field
                            label="Database"
                            value={database}
                            onChange={setDatabase}
                            placeholder="iceberg_catalog"
                            mono
                            required
                          />
                          <div className="grid grid-cols-2 gap-3">
                            <Field
                              label="Username"
                              value={user}
                              onChange={setUser}
                              placeholder="lakegen"
                              mono
                              required
                            />
                            <Field
                              label="Password"
                              value={password}
                              onChange={(value) =>
                                changeSecret('password', value, setPassword)
                              }
                              placeholder={secretPlaceholder(
                                'password',
                                '••••••••',
                              )}
                              secret
                              hint={secretHint('password')}
                              hintAction={secretAction(
                                'password',
                                setPassword,
                              )}
                            />
                          </div>
                        </>
                      )}
                    </section>
                  )}

                  {error && !connectStatus && (
                    <p className="text-[13px] text-err">{error}</p>
                  )}
                </div>
              )}

              <div className="flex shrink-0 items-center gap-2 border-t border-line px-5 py-3">
                <Button variant="ghost" onClick={onClose} disabled={busy}>
                  Cancel
                </Button>
                <span className="ml-auto" />
                <Button
                  type="submit"
                  variant="primary"
                  disabled={busy || loadingPanel || loadFailed}
                >
                  {editing ? 'Save changes' : 'Connect'}
                </Button>
              </div>
            </form>
          </motion.aside>

          <ConnectStatusDialog
            status={connectStatus}
            catalogName={effectiveName}
            message={error}
            errorCode={errorCode}
            onCancel={cancelConnection}
            onBack={() => setConnectStatus(null)}
            onClose={onClose}
          />
        </>
      )}
    </AnimatePresence>
  );
}
