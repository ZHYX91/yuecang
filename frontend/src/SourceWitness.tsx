import { useVisibleEffect } from './visibility';
import ShortcutPreferences, { useShortcuts } from './ShortcutPreferences';
import { shortcutAction } from './shortcuts';
import { useState, type ReactNode } from 'react';
import { api } from './api';
import { Issues } from './components';
import type { RevisionFocus } from './types';
import WitnessLocations, { type Witness, type LocationActions } from './WitnessLocations';
import './source-witness.css';

interface Witnesses {
  items: Witness[];
  total: number;
  next_offset: number | null;
}

export default function SourceWitness({
  revisionId,
  blockId,
  number,
  selection,
  dirty,
  onLocate,
  canLocate,
}: {
  revisionId: string;
  blockId: string;
  number: number;
  selection?: RevisionFocus;
  dirty: boolean;
} & LocationActions) {
  const [offset, setOffset] = useState(0);
  const [retry, setRetry] = useState(0);
  const [response, setResponse] = useState<{ path: string; data?: Witnesses; error?: string }>();
  const params = new URLSearchParams({ offset: String(offset) });
  if (selection?.start !== undefined && selection.end !== undefined) {
    params.set('start', String(selection.start));
    params.set('end', String(selection.end));
  }
  const path = `/api/revisions/${encodeURIComponent(revisionId)}/blocks/${encodeURIComponent(blockId)}/sources?${params}`;
  useVisibleEffect(() => {
    const controller = new AbortController();
    // Coalesce drag-selection changes before reading revision ancestry.
    const timer = window.setTimeout(() => {
      void api<Witnesses>(path, { signal: controller.signal }).then(
        (data) => {
          if (!controller.signal.aborted) setResponse({ path, data });
        },
        (error: Error) => {
          if (!controller.signal.aborted) setResponse({ path, error: error.message });
        },
      );
    }, 100);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [path, retry]);
  const current = response?.path === path ? response : undefined;
  return (
    <aside className="source-witness" aria-label="原件对照">
      <h3>
        来源原文{' '}
        <small>
          第 {number} 块{selection ? ' · 所选文字' : ''}
        </small>
      </h3>
      {dirty && <p className="field-help">正在对照已保存的段落。保存修改后可以按新选区定位。</p>}
      {!current && <p role="status">正在读取来源…</p>}
      {current?.error && (
        <>
          <Issues issues={[current.error]} />
          <button className="text-button" onClick={() => setRetry((n) => n + 1)}>
            重新读取来源
          </button>
        </>
      )}
      {current?.data && (
        <>
          {!current.data.total && <p>这段文字没有可定位的原件区间。</p>}
          {current.data.items.map((w) => (
            <WitnessLocations
              key={[w.role, w.source_id, w.block_id, w.start, w.end].join('/')}
              witness={w} revisionId={revisionId} onLocate={onLocate} canLocate={canLocate}
            />
          ))}
          {(offset > 0 || current.data.next_offset !== null) && (
            <div className="button-group">
              <button
                className="button small"
                disabled={!offset}
                onClick={() => setOffset(Math.max(0, offset - 8))}
              >
                上一组摘录
              </button>
              <span>
                {offset + 1}–{offset + current.data.items.length} / {current.data.total}
              </span>
              <button
                className="button small"
                disabled={current.data.next_offset === null}
                onClick={() => setOffset(current.data!.next_offset!)}
              >
                下一组摘录
              </button>
            </div>
          )}
        </>
      )}
    </aside>
  );
}

export function ReadingNavigation({
  total,
  readingIndex,
  compareSource,
  previousChapter,
  nextChapter,
  navigate,
  toggleSource,
  children,
}: {
  total: number;
  readingIndex: number;
  compareSource: boolean;
  previousChapter: number;
  nextChapter: number;
  navigate: (index: number) => void;
  toggleSource: () => void;
  children: ReactNode;
}) {
  const shortcuts = useShortcuts('reading');
  const bindings = shortcuts.prefs.enabled ? shortcuts.prefs.keys : {};
  return (
    <div
      onKeyDown={(event) => {
        const target = event.target;
        if (!(target instanceof HTMLElement) || !target.matches('.edit-block, .manuscript-reading-nav > button')) return;
        switch (shortcutAction(shortcuts.prefs, event.nativeEvent)) {
          case 'nextBlock':
            if (readingIndex + 1 >= total) return;
            navigate(readingIndex + 1);
            break;
          case 'previousBlock':
            if (readingIndex <= 0) return;
            navigate(readingIndex - 1);
            break;
          case 'previousChapter':
            if (previousChapter < 0) return;
            navigate(previousChapter);
            break;
          case 'nextChapter':
            if (nextChapter < 0) return;
            navigate(nextChapter);
            break;
          case 'toggleSource':
            toggleSource();
            break;
          default:
            return;
        }
        event.preventDefault();
      }}
    >
      {total > 0 && (
        <nav className="manuscript-reading-nav" aria-label="整理稿阅读导航">
          <button
            className="button small"
            aria-keyshortcuts={bindings.toggleSource?.toUpperCase() || undefined}
            aria-pressed={compareSource}
            onClick={() => toggleSource()}
          >
            {compareSource ? '收起原件对照' : '对照原件'}
          </button>
          <button
            className="button small"
            aria-keyshortcuts={bindings.previousBlock?.toUpperCase() || undefined}
            disabled={readingIndex <= 0}
            onClick={() => navigate(readingIndex - 1)}
          >
            上一块
          </button>
          <span>
            {readingIndex + 1} / {total}
          </span>
          <button
            className="button small"
            aria-keyshortcuts={bindings.nextBlock?.toUpperCase() || undefined}
            disabled={readingIndex + 1 >= total}
            onClick={() => navigate(readingIndex + 1)}
          >
            下一块
          </button>
          <button
            className="button small"
            aria-keyshortcuts={bindings.previousChapter?.toUpperCase() || undefined}
            disabled={previousChapter < 0}
            onClick={() => navigate(previousChapter)}
          >
            上一章首
          </button>
          <button
            className="button small"
            aria-keyshortcuts={bindings.nextChapter?.toUpperCase() || undefined}
            disabled={nextChapter < 0}
            onClick={() => navigate(nextChapter)}
          >
            下一章首
          </button>
          <ShortcutPreferences {...shortcuts} />
        </nav>
      )}
      <div className={compareSource ? 'manuscript-comparison' : undefined}>{children}</div>
    </div>
  );
}
