import { useCallback, useEffect, useRef, useState } from 'react';

type Edit = { original: string; text: string; number: number };
type Content = { edits: Record<string, Edit>; append: string };
type Draft = Content & { revision: string; updated: number };
export type DraftEntry = { key: string; raw: string; draft: Draft };
type WorkingDraft = { key: string; content: Content };

const empty: Content = { edits: {}, append: '' };
const hasText = (content: Content) => !!content.append || Object.keys(content.edits).length > 0;
const recoveredKey = (key: string) => 'yuecang:recovered:' + key;

function recoverable(prefix: string): DraftEntry[] {
  const entries: DraftEntry[] = [];
  for (let i = 0; i < localStorage.length; i++) {
    const key = localStorage.key(i);
    if (!key?.startsWith(prefix)) continue;
    const raw = localStorage.getItem(key);
    if (!raw) continue;
    try {
      const draft: Draft = JSON.parse(raw);
      if (typeof draft?.revision !== 'string' || !Number.isFinite(draft.updated) ||
          typeof draft.append !== 'string' || !draft.edits || Array.isArray(draft.edits) ||
          typeof draft.edits !== 'object' || !Object.values(draft.edits).every(edit =>
            typeof edit?.text === 'string' && typeof edit.original === 'string' &&
            Number.isSafeInteger(edit.number)) || !hasText(draft)) continue;
      entries.push({ key, raw, draft });
    } catch {
      // A damaged browser record does not hide other drafts.
    }
  }
  return entries.sort((a, b) => b.draft.updated - a.draft.updated);
}

export function useManuscriptDraft(projectKey: string | undefined, branchId: string | undefined, revision: string) {
  const enabled = !!projectKey && !!branchId;
  const prefix = `yuecang:draft:${projectKey}:${branchId}:`;
  const [writer, setWriter] = useState(() => crypto.randomUUID());
  const ownPrefix = prefix + writer + ':';
  const key = ownPrefix + revision;
  const [working, setWorking] = useState<WorkingDraft>();
  const active = useRef<WorkingDraft | undefined>(undefined);
  const [offers, setOffers] = useState<{ prefix: string; items: DraftEntry[] }>();
  const [problem, setProblem] = useState('');
  const recovered = useRef(new Map<string, number>());
  const queued = useRef(new Map<string, Draft | null>());
  const lastUpdated = useRef(0);
  const timer = useRef<number | undefined>(undefined);
  const content = working?.key === key ? working.content : empty;

  const flush = useCallback((report = true) => {
    window.clearTimeout(timer.current);
    timer.current = undefined;
    if (!queued.current.size) return;
    for (const [key, draft] of queued.current) {
      try {
        if (draft) localStorage.setItem(key, JSON.stringify(draft));
        else localStorage.removeItem(key);
        queued.current.delete(key);
      } catch {
        // Keep the exact pending update so hiding or leaving the page can retry it.
      }
    }
    if (report) setProblem(queued.current.size ? '此浏览器无法更新本地草稿，请及时保存书稿。' : '');
  }, []);

  const refresh = useCallback(() => {
    if (!enabled) return;
    try {
      const items = recoverable(prefix).filter(entry => {
        if (queued.current.has(entry.key)) return false;
        if (recovered.current.get(entry.key) === entry.draft.updated) return false;
        try {
          return sessionStorage.getItem(recoveredKey(entry.key)) !== String(entry.draft.updated);
        } catch {
          return true;
        }
      });
      setOffers({ prefix, items });
    } catch {
      setProblem('此浏览器无法读取本地草稿。');
    }
  }, [enabled, prefix]);

  useEffect(() => {
    refresh();
    if (!enabled) return;
    const onStorage = (event: StorageEvent) => {
      if ((!event.key || event.key.startsWith(prefix)) && document.visibilityState === 'visible') refresh();
    };
    const onVisible = () => {
      if (document.visibilityState === 'visible') refresh();
    };
    window.addEventListener('storage', onStorage);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.removeEventListener('storage', onStorage);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [enabled, prefix, refresh]);
  useEffect(() => {
    const onHide = () => flush(false);
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') flush();
    };
    window.addEventListener('pagehide', onHide);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.removeEventListener('pagehide', onHide);
      document.removeEventListener('visibilitychange', onVisibility);
      flush(false);
    };
  }, [flush]);

  const resetWorking = () => {
    if (active.current?.key !== key) return;
    active.current = undefined;
    setWorking(previous => previous?.key === key ? undefined : previous);
  };
  const setContent = (next: Content) => {
    const working = { key, content: next };
    active.current = working;
    setWorking(working);
  };
  const currentContent = () => active.current?.key === key ? active.current.content : empty;
  const updatedAt = () => {
    lastUpdated.current = Math.max(Date.now(), lastUpdated.current + 1);
    return lastUpdated.current;
  };
  const update = (next: Content) => {
    setContent(next);
    if (!enabled) return;
    queued.current.set(key, hasText(next) ? { ...next, revision, updated: updatedAt() } : null);
    if (timer.current === undefined) timer.current = window.setTimeout(flush, 300);
  };
  const clear = () => {
    resetWorking();
    if (!enabled) return;
    queued.current.set(key, null);
    flush();
    refresh();
  };

  return {
    ...content,
    offers: offers?.prefix === prefix ? offers.items.filter(entry => entry.key !== key || !hasText(content)) : [],
    problem,
    edit(block: string, value: Edit) {
      const current = currentContent();
      if (current.append) return;
      const edits = { ...current.edits };
      if (value.text === value.original) delete edits[block];
      else edits[block] = value;
      update({ ...current, edits });
    },
    appendText(append: string) {
      const current = currentContent();
      if (!Object.keys(current.edits).length) update({ ...current, append });
    },
    clear() {
      if (hasText(currentContent())) clear();
    },
    markSaved() {
      if (active.current?.key === key && active.current.content !== content) {
        flush();
        return false;
      }
      clear();
      return true;
    },
    keep() {
      const current = currentContent();
      if (!enabled || !hasText(current)) return false;
      queued.current.set(key, { ...current, revision, updated: updatedAt() });
      flush();
      if (queued.current.has(key)) return false;
      resetWorking();
      setWriter(crypto.randomUUID());
      refresh();
      return true;
    },
    recover(entry: DraftEntry) {
      if (!enabled || entry.draft.revision !== revision || hasText(currentContent()) ||
          (entry.draft.append && Object.keys(entry.draft.edits).length)) return false;
      flush();
      try {
        if (localStorage.getItem(entry.key) !== entry.raw) {
          refresh();
          return false;
        }
        const { edits, append } = entry.draft;
        localStorage.setItem(key, JSON.stringify({ ...entry.draft, updated: updatedAt() }));
        setContent({ edits, append });
        // The source may belong to a writer still open in another tab.
        if (entry.key !== key) {
          recovered.current.set(entry.key, entry.draft.updated);
          try {
            sessionStorage.setItem(recoveredKey(entry.key), String(entry.draft.updated));
          } catch {
            // Suppression can still be kept for the lifetime of this editor.
          }
        }
        setProblem('');
        refresh();
        return true;
      } catch {
        setProblem('此浏览器无法恢复草稿，可展开后复制文字。');
        return false;
      }
    },
    discard(entry: DraftEntry) {
      try {
        if (localStorage.getItem(entry.key) === entry.raw) localStorage.removeItem(entry.key);
        refresh();
      } catch {
        setProblem('此浏览器无法删除本地草稿。');
      }
    },
  };
}
