import { useEffect, useMemo, useState } from 'react';
import { useSearchText } from './revisionPages';
import { post } from './api';
import { Issues } from './components';
import { useWorkbench } from './store';
import {
  expandReplacement,
  hitsPerPage,
  type SearchHit,
  type SearchOptions,
  type SearchPage,
} from './textSearch';
import { textOf, type Revision } from './types';

interface Props {
  enabled: boolean;
  selectedBlockIds: string[];
  revision: Revision;
  branchId: string;
  isHead: boolean;
  disabled: boolean;
  onSaved: (id: string) => void;
  onLocate: (blockId: string, start?: number, end?: number) => void;
}

const matchKey = (hit: SearchHit) => hit.block_id + ':' + hit.start;
const initial: SearchOptions = { query: '', regex: false, caseSensitive: true, wholeWord: false };
const checkedBlocks = 'checked-blocks';
type Search = SearchOptions & { scope: string; blockIds?: string[]; page: number };

export default function RevisionSearch({
  revision,
  enabled,
  selectedBlockIds,
  branchId,
  isHead,
  disabled,
  onSaved,
  onLocate,
}: Props) {
  const { run } = useWorkbench();
  const manuscript = useSearchText(revision.id, enabled);
  const [options, setOptions] = useState(initial);
  const [scope, setScope] = useState('');
  const [submitted, setSearch] = useState<Search | null>(null);
  const search =
    submitted?.scope === checkedBlocks && submitted.blockIds !== selectedBlockIds
      ? null
      : submitted;
  const [found, setFound] = useState<{
    search: Search;
    result?: SearchPage;
    error?: string;
  } | null>(null);
  const [replacement, setReplacement] = useState('');
  const [useCaptures, setUseCaptures] = useState(false);
  const [checked, setChecked] = useState<Map<string, SearchHit>>(new Map());
  const chapters = useMemo(
    () =>
      (manuscript.blocks || []).flatMap((block, index) =>
        index === 0 || block.type === 'heading'
          ? [
              {
                id: block.id,
                index,
                title:
                  block.type === 'heading'
                    ? textOf(block)
                        .trim()
                        .split(/[\r\n]/, 1)[0]
                        .slice(0, 120) || '正文'
                    : '正文',
              },
            ]
          : [],
      ),
    [manuscript.blocks],
  );
  useEffect(() => {
    if (!search || !manuscript.blocks) return;
    const all = manuscript.blocks;
    let start = 0;
    let end = all.length;
    if (search.scope && search.scope !== checkedBlocks) {
      const chapter = chapters.findIndex((c) => c.id === search.scope);
      if (chapter < 0) return;
      start = chapters[chapter].index;
      end = chapters[chapter + 1]?.index ?? end;
    }
    const worker = new Worker(new URL('./textSearch.worker.ts', import.meta.url), {
      type: 'module',
    });
    // Termination stops even a long-running RegExp call that cannot yield.
    const timer = window.setTimeout(
      () => {
        worker.terminate();
        setFound({ search, error: '查找超时，已停止。请缩小章节范围或简化表达式。' });
      },
      search.regex ? 3000 : 30000,
    );
    const finish = () => {
      window.clearTimeout(timer);
      worker.terminate();
    };
    worker.onmessage = (event: MessageEvent<{ result?: SearchPage; error?: string }>) => {
      finish();
      setFound({ search, ...event.data });
    };
    worker.onerror = () => {
      finish();
      setFound({ search, error: '无法运行查找，请重新搜索。' });
    };
    const only = search.blockIds && new Set(search.blockIds);
    worker.postMessage({
      blocks: all
        .slice(start, end)
        .flatMap((b, i) =>
          !only || only.has(b.id) ? [{ id: b.id, text: textOf(b), number: start + i + 1 }] : [],
        ),
      options: {
        query: search.query,
        regex: search.regex,
        caseSensitive: search.caseSensitive,
        wholeWord: search.wholeWord,
      },
      page: search.page,
    });
    return finish;
  }, [search, manuscript.blocks, chapters]);

  const setOption = (patch: Partial<SearchOptions>) => {
    setOptions({ ...options, ...patch });
    setSearch(null);
  };
  const result = found?.search === search ? found?.result : undefined;
  const error = found?.search === search ? found?.error : '';
  const toggle = (hits: SearchHit[], on: boolean) =>
    setChecked((previous) => {
      const next = new Map(previous);
      for (const hit of hits) {
        if (on) next.set(matchKey(hit), hit);
        else next.delete(matchKey(hit));
      }
      return next;
    });
  const expand = !!search?.regex && useCaptures;
  const preview = useMemo(() => {
    const values = new Map<string, string>();
    let budget = 8_000_000; // bounded UTF-16 units across checked hits and visible previews
    try {
      for (const hit of [...checked.values(), ...(result?.matches || [])]) {
        const key = matchKey(hit);
        if (values.has(key)) continue;
        const value = expand ? expandReplacement(replacement, hit, budget) : replacement;
        if (expand) budget -= value.length;
        values.set(key, value);
      }
      return { values, error: '' };
    } catch (e) {
      return { values, error: e instanceof Error ? e.message : '无法预览替换结果' };
    }
  }, [checked, result, replacement, expand]);
  const changes = preview.error
    ? []
    : Array.from(checked.values()).filter(
        (hit) => hit.old_text !== preview.values.get(matchKey(hit)),
      );
  const apply = async () => {
    if (preview.error || !changes.length) return;
    const updated = await run('已将勾选的替换保存为一次新修订。', () =>
      post(`/api/branches/${branchId}/replace-matches?compact=true`, {
        expected_revision_id: revision.id,
        ...(expand ? {} : { replacement }),
        matches: changes.map((hit) => ({
          block_id: hit.block_id,
          start: hit.start,
          end: hit.end,
          old_text: hit.old_text,
          ...(expand && { replacement: preview.values.get(matchKey(hit)) }),
        })),
      }),
    );
    if (updated) onSaved(updated.revision_id);
  };

  return (
    <>
      {manuscript.error && <Issues issues={[manuscript.error]} />}
      <form
        className="find-form"
        onSubmit={(event) => {
          event.preventDefault();
          setChecked(new Map());
          setSearch({
            ...options,
            scope,
            blockIds: scope === checkedBlocks ? selectedBlockIds : undefined,
            page: 0,
          });
        }}
      >
        <label>
          查找原文
          <input value={options.query} onChange={(e) => setOption({ query: e.target.value })} />
        </label>
        <label>
          查找范围
          <select
            value={scope}
            onChange={(e) => {
              setScope(e.target.value);
              setSearch(null);
            }}
          >
            <option value="">全稿</option>
            <option value={checkedBlocks} disabled={!selectedBlockIds.length}>
              勾选的块（{selectedBlockIds.length}）
            </option>
            {chapters.map((c) => (
              <option key={c.id} value={c.id}>
                {c.title}
              </option>
            ))}
          </select>
        </label>
        <label className="inline-check">
          <input
            type="checkbox"
            checked={options.regex}
            onChange={(e) => setOption({ regex: e.target.checked })}
          />
          正则表达式
        </label>
        <label className="inline-check">
          <input
            type="checkbox"
            checked={options.caseSensitive}
            onChange={(e) => setOption({ caseSensitive: e.target.checked })}
          />
          区分大小写
        </label>
        <label className="inline-check">
          <input
            type="checkbox"
            checked={options.wholeWord}
            onChange={(e) => setOption({ wholeWord: e.target.checked })}
          />
          全词匹配
        </label>
        <button
          className="button"
          disabled={!options.query || (scope === checkedBlocks && !selectedBlockIds.length)}
        >
          {scope === checkedBlocks ? '查找勾选块' : scope ? '查找本章' : '查找全稿'}
        </button>
      </form>
      {search && !result && !error && <p role="status">正在查找…</p>}
      {error && <Issues issues={[error]} />}
      {search && result && (
        <>
          <p aria-live="polite">
            “{search.query}”共 {result.count} 处，已勾选 {checked.size} 处。
          </p>
          {result.count > 0 && (
            <>
              <label>
                替换为（留空表示删除）
                <input value={replacement} onChange={(e) => setReplacement(e.target.value)} />
              </label>
              {search.regex && (
                <label className="inline-check">
                  <input
                    type="checkbox"
                    checked={useCaptures}
                    onChange={(e) => setUseCaptures(e.target.checked)}
                  />
                  在替换中使用捕获组
                </label>
              )}
              {search.regex && (
                <p className="field-help">
                  {expand
                    ? '用 $1 至 $99 或 $<名称> 引用捕获组，$& 表示整处命中，$$ 表示一个美元符号。'
                    : '替换文字按原样写入，$1 等字符也按原样保留。'}
                </p>
              )}
              {preview.error && <Issues issues={[preview.error]} />}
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
                    <div className="match-preview">
                      <div>
                        {m.before}
                        <mark>{m.old_text}</mark>
                        {m.after}
                      </div>
                      <div>
                        <small>替换后　</small>
                        {m.before}
                        <ins>
                          {preview.error ? '〔无法预览〕' : preview.values.get(matchKey(m))}
                        </ins>
                        {!preview.error && !preview.values.get(matchKey(m)) && (
                          <small>〔删除〕</small>
                        )}
                        {m.after}
                      </div>
                    </div>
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
                  disabled={!search.page}
                  onClick={() => setSearch({ ...search, page: search.page - 1 })}
                >
                  上一页
                </button>
                <span>
                  {search.page + 1} / {Math.ceil(result.count / hitsPerPage)}
                </span>
                <button
                  className="button small"
                  disabled={(search.page + 1) * hitsPerPage >= result.count}
                  onClick={() => setSearch({ ...search, page: search.page + 1 })}
                >
                  下一页
                </button>
                <button
                  className="button primary"
                  disabled={disabled || !isHead || !changes.length || changes.length > 2000}
                  onClick={() => void apply()}
                >
                  替换已勾选的 {changes.length} 处
                </button>
              </div>
              {!preview.error && checked.size > changes.length && (
                <p>其中 {checked.size - changes.length} 处文字相同，保存时会跳过。</p>
              )}
              {changes.length > 2000 && <p>请分批替换，每次最多 2000 处。</p>}
            </>
          )}
        </>
      )}
    </>
  );
}
