import { useEffect, useState } from 'react';
import { api, post } from './api';
import { Badge, Issues } from './components';
import { useWorkbench } from './store';
import { chapterMatches, chapterProgress } from './editorial';
import { characterLength, textOf, type Revision, type RecordData } from './types';
import './editorial-tools.css';

interface Span {
  block_id: string;
  start: number;
  end: number;
}
interface Match extends Span {
  before: string;
  after: string;
  number: number;
}
interface Props {
  revision: Revision;
  branchId: string;
  isHead: boolean;
  disabled: boolean;
  onSaved: (id: string) => void;
  onLocate: (blockId: string, start?: number, end?: number) => void;
  onChapterReview: (chapterId: string) => void;
  onReviewRanges?: (ranges: Span[]) => void;
  onRequest?: (id: string) => void;
}

const labels: Record<string, string> = {
  unreviewed: '未开始',
  partial: '部分已审',
  waiting: '等待回复',
  pending: '待采纳',
  stale: '有改动待重审',
  complete: '已审完',
  needs_attention: '需处理',
};
const bookmarkKey = (branch: string) => 'yuecang:reading:' + branch;
export function rememberReading(branch: string | undefined, blockId: string) {
  if (branch) {
    try {
      localStorage.setItem(bookmarkKey(branch), blockId);
    } catch {
      /* Private browsing. */
    }
  }
}
export function savedReading(branch?: string) {
  try {
    return branch ? localStorage.getItem(bookmarkKey(branch)) : null;
  } catch {
    return null;
  }
}

function Chapters({
  revision,
  branchId,
  isHead,
  disabled,
  onLocate,
  onChapterReview,
  onReviewRanges,
  onRequest,
}: Props) {
  const { state } = useWorkbench();
  const [chapters, setChapters] = useState<RecordData[]>([]);
  const [removed, setRemoved] = useState<RecordData[]>([]);
  const [error, setError] = useState('');
  const [selected, select] = useState('');
  const [chapterFilter, setChapterFilter] = useState<'all' | 'attention' | 'waiting' | 'unreviewed' | 'complete'>('all');
  const [chapterQuery, setChapterQuery] = useState('');
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setChapters([]);
    setRemoved([]);
    setError('');
    void api(
      `/api/revisions/${revision.id}/review-progress?branch_id=${encodeURIComponent(branchId)}`,
      { signal: controller.signal },
    )
      .then((data) => {
        if (controller.signal.aborted) return;
        const rows: RecordData[] = data.chapters;
        const saved = savedReading(branchId);
        setChapters(rows);
        setRemoved(data.removed_pending || []);
        select(
          (current) =>
            rows.find((row) => row.id === current)?.id ||
            rows.find((row) => row.block_ids.includes(saved))?.id ||
            rows[0]?.id ||
            '',
        );
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [revision.id, branchId, state.event_id]);
  const chapter = chapters.find((c) => c.id === selected);
  const visibleChapters = chapters.filter((item) => chapterMatches(item, chapterFilter, chapterQuery));
  const attentionCount = chapters.filter((item) => ['stale', 'needs_attention', 'pending'].includes(item.status)).length;
  const completeCount = chapters.filter((item) => item.status === 'complete').length;
  const go = (id: string) => {
    rememberReading(branchId, id);
    onLocate(id);
  };
  const saved = savedReading(branchId);
  const next = chapter && (chapter.pending_request_id || chapter.request_ids?.[0]);
  return (
    <>
      {loading && <p role="status">正在读取章节进度…</p>}
      <Issues issues={error ? [error] : []} />
      {chapters.length > 0 && (
        <section className="chapter-board-panel" aria-label="章节看板">
          <div className="chapter-board-heading">
            <div>
              <h3>章节看板</h3>
              <p className="muted">
                共 {chapters.length} 章 · {completeCount} 章已审完 · {attentionCount} 章有待处理
              </p>
            </div>
            <label className="chapter-search">
              <span className="sr-only">搜索章节</span>
              <input
                aria-label="搜索章节"
                placeholder="搜索章节标题"
                value={chapterQuery}
                onChange={(event) => setChapterQuery(event.target.value)}
              />
            </label>
          </div>
          <div className="filter-tabs chapter-filters" role="group" aria-label="章节状态筛选">
            {([
              ['all', '全部', chapters.length],
              ['attention', '待处理', attentionCount],
              ['waiting', '等待回复', chapters.filter((item) => item.status === 'waiting').length],
              ['unreviewed', '未开始', chapters.filter((item) => item.status === 'unreviewed').length],
              ['complete', '已完成', completeCount],
            ] as const).map(([value, label, count]) => (
              <button
                key={value}
                type="button"
                className={chapterFilter === value ? 'active' : ''}
                aria-pressed={chapterFilter === value}
                onClick={() => setChapterFilter(value)}
              >
                {label}<span>{count}</span>
              </button>
            ))}
          </div>
          <div className="chapter-board" role="list" aria-label="章节列表">
            {visibleChapters.map((item) => {
              const progress = chapterProgress(item);
              const current = selected === item.id;
              return (
                <article
                  className={`chapter-card ${current ? 'is-selected' : ''}`}
                  key={item.id}
                  role="listitem"
                >
                  <button
                    type="button"
                    className="chapter-card-main"
                    aria-current={current ? 'true' : undefined}
                    onClick={() => {
                      select(item.id);
                      go(item.id);
                    }}
                  >
                    <span className="chapter-card-title">
                      <strong>{item.title || '正文'}</strong>
                      <Badge status={item.status}>{labels[item.status] || item.status}</Badge>
                    </span>
                    <span
                      className="chapter-progress"
                      role="progressbar"
                      aria-label={`${item.title || '正文'}审阅进度`}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={progress.percent}
                    >
                      <span style={{ width: `${progress.percent}%` }} />
                    </span>
                    <span className="chapter-card-meta">
                      {progress.reviewed} / {progress.total} 块已审 · {item.pending || 0} 条待处理
                    </span>
                  </button>
                  <div className="chapter-card-actions">
                    <button
                      type="button"
                      className="button small"
                      onClick={() => {
                        select(item.id);
                        go(item.id);
                      }}
                    >
                      定位
                    </button>
                    <button
                      type="button"
                      className="button small"
                      disabled={disabled || !isHead}
                      onClick={() => {
                        select(item.id);
                        onChapterReview(item.id);
                      }}
                    >
                      审阅本章
                    </button>
                  </div>
                </article>
              );
            })}
            {!visibleChapters.length && (
              <p className="muted chapter-board-empty">没有符合条件的章节。试试其他状态或搜索词。</p>
            )}
          </div>
        </section>
      )}
      {removed.length > 0 && (
        <details>
          <summary>已移除内容仍有 {removed.length} 条旧提案</summary>
          <ul>
            {removed.map((p) => (
              <li key={p.proposal_id}>
                {p.reason}{' '}
                {onRequest && (
                  <button className="text-button" onClick={() => onRequest(p.request_id)}>
                    打开原审阅
                  </button>
                )}
              </li>
            ))}
          </ul>
        </details>
      )}
      {chapter && (
        <>
          <label>
            章节
            <select aria-label="章节" value={selected} onChange={(e) => select(e.target.value)}>
              {chapters.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.title} · {labels[c.status] || c.status}
                </option>
              ))}
            </select>
          </label>
          <p>
            {labels[chapter.status]} · {chapter.reviewed_blocks} / {chapter.block_ids.length} 块已审
            · {chapter.pending} 条待处理
          </p>
          <div className="button-group">
            <button className="button small" onClick={() => go(chapter.id)}>
              定位章首
            </button>
            {saved && revision.blocks?.some((b) => b.id === saved) && (
              <button className="button small" onClick={() => go(saved)}>
                回到上次位置
              </button>
            )}
            <button
              className="button small"
              disabled={disabled || !isHead}
              onClick={() => onChapterReview(chapter.id)}
            >
              审阅本章
            </button>
            {onReviewRanges && chapter.remaining_ranges?.length > 0 && (
              <button
                className="button small"
                disabled={disabled || !isHead}
                onClick={() => onReviewRanges(chapter.remaining_ranges)}
              >
                仅审待查范围
              </button>
            )}
            {onRequest && next && (
              <button className="button small" onClick={() => onRequest(next)}>
                打开本章审阅
              </button>
            )}
          </div>
        </>
      )}
    </>
  );
}

function findPage(revision: Revision, query: string, page: number) {
  const matches: Match[] = [];
  let count = 0;
  const queryLength = characterLength(query);
  for (const [i, block] of (revision.blocks || []).entries()) {
    const value = textOf(block);
    let position = 0,
      codePoint = 0;
    while (position < value.length) {
      const at = value.indexOf(query, position);
      if (at === -1) break;
      codePoint += characterLength(value.slice(position, at));
      if (count >= page * 40 && count < (page + 1) * 40) {
        matches.push({
          block_id: block.id,
          number: i + 1,
          start: codePoint,
          end: codePoint + queryLength,
          before: Array.from(value.slice(Math.max(0, at - 60), at))
            .slice(-24)
            .join(''),
          after: Array.from(value.slice(at + query.length, at + query.length + 60))
            .slice(0, 24)
            .join(''),
        });
      }
      count++;
      position = at + query.length;
      codePoint += queryLength;
    }
  }
  return { matches, count };
}
const matchKey = (match: Span) => match.block_id + ':' + match.start;

function SearchText({ revision, branchId, isHead, disabled, onSaved, onLocate }: Props) {
  const { run } = useWorkbench();
  const [draft, setDraft] = useState('');
  const [query, setQuery] = useState('');
  const [replacement, setReplacement] = useState('');
  const [page, setPage] = useState(0);
  const [result, setResult] = useState<{ matches: Match[]; count: number }>({
    matches: [],
    count: 0,
  });
  const [checked, setChecked] = useState<Map<string, Span>>(new Map());
  const search = (term: string, newPage: number) => {
    setQuery(term);
    setPage(newPage);
    setResult(term ? findPage(revision, term, newPage) : { matches: [], count: 0 });
  };
  const toggle = (items: Span[], on: boolean) =>
    setChecked((previous) => {
      const next = new Map(previous);
      for (const item of items) {
        if (on) next.set(matchKey(item), item);
        else next.delete(matchKey(item));
      }
      return next;
    });
  const apply = async () => {
    const updated = await run('已将勾选的替换保存为一次新修订。', () =>
      post(`/api/branches/${branchId}/replace-matches`, {
        expected_revision_id: revision.id,
        query,
        replacement,
        matches: Array.from(checked.values(), (m) => ({ block_id: m.block_id, start: m.start })),
      }),
    );
    if (updated) onSaved(updated.revision_id);
  };
  return (
    <>
      <form
        className="find-form"
        onSubmit={(e) => {
          e.preventDefault();
          setChecked(new Map());
          search(draft, 0);
        }}
      >
        <label>
          查找原文
          <input value={draft} onChange={(e) => setDraft(e.target.value)} />
        </label>
        <button className="button" disabled={!draft}>
          查找全稿
        </button>
      </form>
      {query && (
        <>
          <p>
            “{query}”共 {result.count} 处，已勾选 {checked.size} 处。
          </p>
          {result.count > 0 && (
            <>
              <label>
                替换为（留空表示删除）
                <input value={replacement} onChange={(e) => setReplacement(e.target.value)} />
              </label>
              <label className="inline-check">
                <input
                  type="checkbox"
                  checked={
                    result.matches.length > 0 &&
                    result.matches.every((m) => checked.has(matchKey(m)))
                  }
                  onChange={(e) => toggle(result.matches, e.target.checked)}
                />
                选择本页
              </label>
              <ul className="match-results">
                {result.matches.map((m) => (
                  <li key={matchKey(m)}>
                    <input
                      aria-label={`选择第 ${m.number} 块字符 ${m.start}`}
                      type="checkbox"
                      checked={checked.has(matchKey(m))}
                      onChange={(e) => toggle([m], e.target.checked)}
                    />
                    <span>
                      {m.before}
                      <mark>{query}</mark>
                      {m.after}
                    </span>
                    <button
                      className="text-button"
                      onClick={() => onLocate(m.block_id, m.start, m.end)}
                    >
                      第 {m.number} 块
                    </button>
                  </li>
                ))}
              </ul>
              <div className="button-group">
                <button
                  className="button small"
                  disabled={!page}
                  onClick={() => search(query, page - 1)}
                >
                  上一页
                </button>
                <span>
                  {page + 1} / {Math.ceil(result.count / 40)}
                </span>
                <button
                  className="button small"
                  disabled={(page + 1) * 40 >= result.count}
                  onClick={() => search(query, page + 1)}
                >
                  下一页
                </button>
                <button
                  className="button primary"
                  disabled={
                    disabled ||
                    !isHead ||
                    !checked.size ||
                    checked.size > 2000 ||
                    query === replacement
                  }
                  onClick={() => void apply()}
                >
                  替换已勾选的 {checked.size} 处
                </button>
              </div>
              {checked.size > 2000 && <p>请分批替换，每次最多 2000 处。</p>}
            </>
          )}
        </>
      )}
    </>
  );
}

export default function RevisionTools(props: Props) {
  const [chapterOpen, setChapterOpen] = useState(false);
  return (
    <div className="revision-tools">
      <details onToggle={(e) => setChapterOpen(e.currentTarget.open)}>
        <summary>章节进度与续审</summary>
        {chapterOpen && <Chapters {...props} />}
      </details>
      <details>
        <summary>全稿查找与选择替换</summary>
        <SearchText key={props.revision.id} {...props} />
      </details>
    </div>
  );
}
