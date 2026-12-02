import { useCallback, useEffect, useRef, useState } from 'react';

type Edit = { original: string; text: string; number: number };
type Content = { edits: Record<string, Edit>; append: string };
type Draft = Content & { revision: string; updated: number };
export type DraftEntry = { key: string; raw: string; draft: Draft };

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

export function useManuscriptDraft(branchId: string | undefined, revision: string) {
  const prefix = 'yuecang:draft:' + branchId + ':';
  const [writer] = useState(() => crypto.randomUUID());
  const ownPrefix = prefix + writer + ':';
  const key = ownPrefix + revision;
  const [working, setWorking] = useState<{ key: string; content: Content }>();
  const [offers, setOffers] = useState<{ prefix: string; items: DraftEntry[] }>();
  const [problem, setProblem] = useState('');
  const recovered = useRef(new Map<string, number>());
  const queued = useRef<{ key: string; draft: Draft } | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const content = working?.key === key ? working.content : empty;

  const flush = useCallback((report = true) => {
    window.clearTimeout(timer.current);
    timer.current = undefined;
    const pending = queued.current;
    if (!pending) return;
    queued.current = null;
    try {
      if (hasText(pending.draft)) localStorage.setItem(pending.key, JSON.stringify(pending.draft));
      else localStorage.removeItem(pending.key);
      if (report) setProblem('');
    } catch {
      if (report) setProblem('此浏览器无法备份草稿，请及时保存书稿。');
    }
  }, []);

  const refresh = useCallback(() => {
    if (!branchId) return;
    try {
      const items = recoverable(prefix).filter(entry => {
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
  }, [branchId, prefix]);

  useEffect(() => {
    refresh();
    if (!branchId) return;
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
  }, [branchId, prefix, refresh]);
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

  const update = (next: Content) => {
    if (!branchId) return;
    if (queued.current && queued.current.key !== key) flush();
    setWorking({ key, content: next });
    queued.current = { key, draft: { ...next, revision, updated: Date.now() } };
    if (timer.current === undefined) timer.current = window.setTimeout(flush, 300);
  };

  return {
    ...content,
    offers: offers?.prefix === prefix ? offers.items.filter(entry => entry.key !== key || !hasText(content)) : [],
    problem,
    edit(block: string, value: Edit) {
      const edits = { ...content.edits };
      if (value.text === value.original) delete edits[block];
      else edits[block] = value;
      update({ ...content, edits });
    },
    appendText(append: string) {
      update({ ...content, append });
    },
    clear() {
      if (!hasText(content)) return;
      update(empty);
      flush();
      refresh();
    },
    recover(entry: DraftEntry) {
      if (entry.draft.revision !== revision || hasText(content)) return false;
      flush();
      try {
        if (localStorage.getItem(entry.key) !== entry.raw) {
          refresh();
          return false;
        }
        const { edits, append } = entry.draft;
        localStorage.setItem(key, JSON.stringify({ ...entry.draft, updated: Date.now() }));
        setWorking({ key, content: { edits, append } });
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
