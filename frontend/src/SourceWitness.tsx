import { useEffect, useState, type ReactNode } from 'react';
import { api } from './api';
import { Issues } from './components';
import type { RevisionFocus } from './types';
import './source-witness.css';

interface Witness {
  source_id: string;
  block_id: string;
  start: number;
  end: number;
  role: 'copy' | 'original' | 'evidence';
  name: string;
  text: string;
  before: string;
  after: string;
  page?: number;
  page_preview: boolean;
  image_asset: string | null;
  truncated: boolean;
}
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
}: {
  revisionId: string;
  blockId: string;
  number: number;
  selection?: RevisionFocus;
  dirty: boolean;
}) {
  const [offset, setOffset] = useState(0);
  const [retry, setRetry] = useState(0);
  const [response, setResponse] = useState<{ path: string; data?: Witnesses; error?: string }>();
  const params = new URLSearchParams({ offset: String(offset) });
  if (selection?.start !== undefined && selection.end !== undefined) {
    params.set('start', String(selection.start));
    params.set('end', String(selection.end));
  }
  const path = `/api/revisions/${encodeURIComponent(revisionId)}/blocks/${encodeURIComponent(blockId)}/sources?${params}`;
  useEffect(() => {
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
            <Excerpt
              key={[w.role, w.source_id, w.block_id, w.start, w.end].join('/')}
              witness={w}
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

function Excerpt({ witness: w }: { witness: Witness }) {
  const [failed, setFailed] = useState(false);
  const role = { copy: '对应原文', original: '修改前的原文', evidence: '修订引用的依据' }[w.role];
  const sourcePath = `/api/sources/${encodeURIComponent(w.source_id)}`;
  const image = w.page_preview
    ? `${sourcePath}/blocks/${encodeURIComponent(w.block_id)}/page-preview`
    : w.image_asset
      ? `${sourcePath}/resources/${encodeURIComponent(w.image_asset)}`
      : undefined;
  return (
    <section className="source-witness-excerpt">
      <strong>{w.name}</strong>
      <p className="field-help">
        {role}
        {w.page ? ` · 第 ${w.page} 页` : ''} · 字符 {w.start}–{w.end}
      </p>
      <blockquote>
        {w.before}
        <mark>{w.text || '（空段）'}</mark>
        {w.truncated && '…'}
        {w.after}
      </blockquote>
      {w.truncated && (
        <p className="field-help">摘录展示前 3000 字。可在整理稿中选取较短的范围核对。</p>
      )}
      {image &&
        (failed ? (
          <p>无法显示原件页图，仍可核对上方提取文字。</p>
        ) : (
          <img
            loading="lazy"
            alt={w.page_preview ? `${w.name} 原件第 ${w.page} 页` : `${w.name} 来源原图`}
            src={image}
            onError={() => setFailed(true)}
          />
        ))}
    </section>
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
  return (
    <div
      onKeyDown={(event) => {
        const target = event.target as HTMLElement;
        if (
          event.defaultPrevented ||
          event.repeat ||
          event.nativeEvent.isComposing ||
          event.altKey ||
          event.ctrlKey ||
          event.metaKey ||
          event.shiftKey ||
          target.isContentEditable ||
          target.closest('textarea,input,select,summary,[role="textbox"]') ||
          (target.closest('button') && !target.closest('.manuscript-reading-nav'))
        )
          return;
        switch (event.key) {
          case 'j':
            navigate(readingIndex + 1);
            break;
          case 'k':
            navigate(readingIndex - 1);
            break;
          case '[':
            navigate(previousChapter);
            break;
          case ']':
            navigate(nextChapter);
            break;
          case 's':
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
            aria-pressed={compareSource}
            onClick={() => toggleSource()}
          >
            {compareSource ? '收起原件对照' : '对照原件'}
          </button>
          <button
            className="button small"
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
            disabled={readingIndex + 1 >= total}
            onClick={() => navigate(readingIndex + 1)}
          >
            下一块
          </button>
          <button
            className="button small"
            disabled={previousChapter < 0}
            onClick={() => navigate(previousChapter)}
          >
            上一章首
          </button>
          <button
            className="button small"
            disabled={nextChapter < 0}
            onClick={() => navigate(nextChapter)}
          >
            下一章首
          </button>
          <details>
            <summary>阅读快捷键</summary>在阅读导航或正文块框上，J / K 切换前后块（J 下一块），[ / ]
            跳转前后章首，S 切换原件对照。
          </details>
        </nav>
      )}
      <div className={compareSource ? 'manuscript-comparison' : undefined}>{children}</div>
    </div>
  );
}
