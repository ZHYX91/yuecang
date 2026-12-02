import type { RecordData } from './types';

let csrf = '';
let projectKey: string | undefined;
let sessionPromise: Promise<void> | undefined;
export class ApiError extends Error {
  constructor(
    message: string,
    public status = 0,
    public code = '',
    public details?: unknown,
  ) {
    super(message);
  }
}
export async function initSession(): Promise<void> {
  if (!sessionPromise)
    sessionPromise = (async () => {
      const response = await fetch('/api/session', {
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
      });
      if (response.redirected || !response.ok)
        throw new ApiError('本机会话连接失败，请从阅藏启动器重新打开工作台。', response.status);
      const data = await response.json();
      if (projectKey && data.project_key !== projectKey)
        throw new ApiError('本地服务打开了另一个书库。', 409, 'project_changed');
      const token = data.csrf_token;
      if (typeof token !== 'string' || !token)
        throw new ApiError('服务未返回有效的本机会话，请重新启动阅藏。');
      csrf = token;
      projectKey = data.project_key;
    })().catch((error) => {
      sessionPromise = undefined;
      throw error;
    });
  return sessionPromise;
}
async function request<T>(path: string, init: RequestInit, token: string): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set('Accept', 'application/json');
  if (init.method && init.method !== 'GET') headers.set('X-Yuecang-CSRF', token);
  if (init.body && !(init.body instanceof FormData))
    headers.set('Content-Type', 'application/json');
  const response = await fetch(path, { ...init, headers, credentials: 'same-origin' });
  if (response.redirected) throw new ApiError('会话已经改变，请从启动器重新打开工作台。', 401);
  const isJson = response.headers.get('content-type')?.includes('application/json');
  const data = isJson ? await response.json() : undefined;
  if (!response.ok) {
    const error = data?.error || data?.detail;
    const message = typeof error === 'string' ? error : error?.message;
    throw new ApiError(
      message ||
        `未收到操作结果（${response.status}）。请先刷新并核对任务或修改记录，再决定是否重试。`,
      response.status,
      error?.code,
      error?.details,
    );
  }
  if (!isJson && response.status !== 204)
    throw new ApiError('服务返回的结果格式不正确，操作状态未确认。');
  return data as T;
}
export async function api<T = RecordData>(path: string, init: RequestInit = {}): Promise<T> {
  await initSession();
  const token = csrf;
  try {
    return await request<T>(path, init, token);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 403 || error.code !== 'session') throw error;
    // Concurrent failures for an older session must not clear the renewed one.
    if (csrf === token) {
      csrf = '';
      sessionPromise = undefined;
    }
    if ((init.method || 'GET').toUpperCase() !== 'GET' || path.split('?')[0] !== '/api/workspace-state')
      throw error;
    await initSession();
    return request<T>(path, init, csrf);
  }
}

export function watchWorkspace(
  initialCursor: number | undefined,
  sync: () => Promise<number | undefined>,
  needsRetry: () => boolean,
) {
  let debounce = 0;
  let disposed = false;
  let events: EventSource | undefined;

  function connect(cursor: number) {
    events = new EventSource(`/api/events?after=${cursor}`);
    events.onmessage = update;
    events.onopen = update;
    events.addEventListener('worker', update);
  }

  function update() {
    if (disposed || document.visibilityState !== 'visible' || debounce) return;
    debounce = window.setTimeout(async () => {
      debounce = 0;
      const cursor = await sync();
      // CONNECTING streams already retry natively with Last-Event-ID. A CLOSED
      // stream needs a new connection after the current workspace is known.
      if (!disposed && cursor !== undefined && events?.readyState === EventSource.CLOSED) {
        events.close();
        connect(cursor);
      }
    }, 180);
  }

  if (initialCursor !== undefined) connect(initialCursor);
  const timer = window.setInterval(() => {
    if (events?.readyState !== EventSource.OPEN || needsRetry()) update();
  }, 6000);
  document.addEventListener('visibilitychange', update);
  return () => {
    disposed = true;
    window.clearInterval(timer);
    window.clearTimeout(debounce);
    events?.close();
    document.removeEventListener('visibilitychange', update);
  };
}

export const post = <T = RecordData>(path: string, data: unknown = {}) =>
  api<T>(path, { method: 'POST', body: JSON.stringify(data) });
