import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { api, ApiError, watchWorkspace } from './api';
import { emptyState, normalizeRecord, type RecordData, type WorkbenchState } from './types';

type Notice = { id: number; kind: 'success' | 'error' | 'info'; message: string };
interface Store {
  state: WorkbenchState;
  ready: boolean;
  connected: boolean;
  changedProject: boolean;
  loading: boolean;
  busy: number;
  refresh: () => Promise<void>;
  run: <T>(message: string, action: () => Promise<T>) => Promise<T | undefined>;
  notify: (message: string, kind?: Notice['kind']) => void;
  hasUnsavedEdits: boolean;
  setHasUnsavedEdits: (value: boolean) => void;
  remember: (collection: string, items: RecordData[]) => void;
}
const Context = createContext<Store | null>(null);
function withRemembered(rows: RecordData[], remembered: RecordData[]) {
  const ids = new Set(rows.map((item) => item.id));
  return [...rows, ...remembered.filter((item) => !ids.has(item.id))];
}

export function WorkbenchProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<WorkbenchState>(emptyState);
  const [ready, setReady] = useState(false);
  const [connected, setConnected] = useState(false);
  const [changedProject, setChangedProject] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(0);
  const [hasUnsavedEdits, setHasUnsavedEdits] = useState(false);
  const [notices, setNotices] = useState<Notice[]>([]);
  const refreshing = useRef<Promise<number | undefined> | null>(null);
  const followup = useRef(false);
  const needFull = useRef(false);
  const [initialCursor, setInitialCursor] = useState<number>();
  const notifiedConnection = useRef(false);
  const snapshot = useRef<WorkbenchState>(emptyState);
  const retained = useRef<Record<string, RecordData[]>>({});
  const remember = useCallback((collection: string, items: RecordData[]) => {
    if (!items.length || !['books', 'sources', 'editions', 'revisions'].includes(collection))
      return;
    const recent: RecordData[] = snapshot.current[collection] || [];
    const current = new Map(recent.map((item) => [item.id, item]));
    const values = items.map((item) => current.get(item.id) ?? normalizeRecord(item));
    const remembered = withRemembered(values, retained.current[collection] || []).slice(0, 500);
    retained.current[collection] = remembered;
    const rows = withRemembered(recent, remembered);
    setState((previous) => ({ ...previous, [collection]: rows }));
  }, []);
  const notify = useCallback((message: string, kind: Notice['kind'] = 'info') => {
    const id = Date.now() + Math.random();
    setNotices((previous) => [...previous.slice(-1), { id, kind, message }]);
    if (kind !== 'error')
      window.setTimeout(
        () => setNotices((previous) => previous.filter((item) => item.id !== id)),
        4000,
      );
  }, []);
  const sync = useCallback(
    (full = false): Promise<number | undefined> => {
      needFull.current ||= full;
      if (refreshing.current) {
        followup.current = true;
        return refreshing.current;
      }
      refreshing.current = (async () => {
        try {
          do {
            followup.current = false;
            const cursor = snapshot.current.event_id;
            const query = needFull.current || cursor === undefined ? '' : `?after=${cursor}`;
            needFull.current = false;
            const patch = await api<Partial<WorkbenchState>>('/api/workspace-state' + query);
            const previous = snapshot.current;
            if (previous.project && patch.project?.key !== previous.project.key)
              throw new ApiError('本地服务打开了另一个书库。', 409, 'project_changed');
            const normalized = { ...previous, ...patch };
            for (const [key, value] of Object.entries(patch)) {
              if (Array.isArray(value)) normalized[key] = value.map(normalizeRecord);
            }
            normalized.versions = { ...previous.versions };
            for (const scope of Object.keys(patch.versions || {}))
              normalized.versions[scope] = (previous.versions[scope] || 0) + 1;
            normalized.totals = { ...previous.totals, ...patch.totals };
            normalized.state_counts = { ...previous.state_counts, ...patch.state_counts };
            snapshot.current = normalized;
            const visible = { ...normalized };
            for (const [collection, remembered] of Object.entries(retained.current)) {
              const rows: RecordData[] = normalized[collection];
              const recent = new Map(rows.map((item) => [item.id, item]));
              retained.current[collection] = remembered.map((item) => recent.get(item.id) ?? item);
              visible[collection] = withRemembered(rows, remembered);
            }
            setState(visible);
            setInitialCursor((first) => first ?? patch.event_id);
            setConnected(true);
            setChangedProject(false);
            setReady(true);
            notifiedConnection.current = false;
          } while (followup.current);
          return snapshot.current.event_id;
        } catch (error) {
          setConnected(false);
          if (error instanceof ApiError && error.code === 'project_changed') {
            setChangedProject(true);
            return;
          }
          if (!notifiedConnection.current) {
            notify(error instanceof Error ? error.message : '无法连接本地服务。', 'error');
            notifiedConnection.current = true;
          }
        } finally {
          setLoading(false);
          refreshing.current = null;
        }
      })();
      return refreshing.current;
    },
    [notify],
  );
  const refresh = useCallback(async () => {
    await sync(true);
  }, [sync]);
  useEffect(() => {
    void sync();
  }, [sync]);
  useEffect(() => {
    if (!changedProject)
      return watchWorkspace(initialCursor, sync, () => notifiedConnection.current);
  }, [sync, initialCursor, changedProject]);
  const run = useCallback(
    async <T,>(message: string, action: () => Promise<T>): Promise<T | undefined> => {
      setBusy((value) => value + 1);
      try {
        const result = await action();
        await sync();
        if (message) notify(message, 'success');
        return result;
      } catch (error) {
        const suffix =
          error instanceof ApiError && error.status === 409
            ? ' 当前输入已变化，你的编辑仍保留；请比较最新版本后再处理。'
            : '';
        notify(
          (error instanceof Error
            ? error.message
            : '未能确认操作结果。请先刷新并核对任务或修改记录，再决定是否重试。') + suffix,
          'error',
        );
        return undefined;
      } finally {
        setBusy((value) => value - 1);
      }
    },
    [notify, sync],
  );
  return (
    <Context.Provider
      value={{
        state,
        ready,
        connected,
        changedProject,
        loading,
        busy,
        refresh,
        run,
        notify,
        hasUnsavedEdits,
        setHasUnsavedEdits,
        remember,
      }}
    >
      {children}
      <div className="notice-stack" aria-live="polite">
        {notices.map((notice) => (
          <div
            key={notice.id}
            className={`notice ${notice.kind}`}
            role={notice.kind === 'error' ? 'alert' : 'status'}
          >
            <span>{notice.message}</span>
            <button
              aria-label="关闭提示"
              onClick={() => setNotices((items) => items.filter((item) => item.id !== notice.id))}
            >
              ×
            </button>
          </div>
        ))}
      </div>
    </Context.Provider>
  );
}
export function useWorkbench() {
  const context = useContext(Context);
  if (!context) throw new Error('WorkbenchProvider required');
  return context;
}
