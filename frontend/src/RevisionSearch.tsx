import { useEffect, useMemo, useState } from 'react';
import { api, post } from './api';
import { Issues } from './components';
import { useWorkbench } from './store';
import { useVisibleEffect } from './visibility';
import { expandReplacement, hitsPerPage, type SearchHit, type SearchPage } from './textSearch';
import type { Revision } from './types';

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
const initial = { query: '', regex: false, case_sensitive: true, whole_word: false };
const checkedBlocks = 'checked-blocks';
const chaptersPerPage = 40;
type Search = typeof initial & { block_ids?: string[]; chapter_id?: string };
type Chapter = { id: string; index: number; title: string };
type ChapterPage = { items: Chapter[]; total: number; next_offset: number | null };
type SearchRequest = { search: Search; page: number; attempt: number };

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
  const endpoint = `/api/revisions/${encodeURIComponent(revision.id)}`;
  const [options, setOptions] = useState(initial);
  const [scope, setScope] = useState<Chapter | typeof checkedBlocks | ''>('');
  const chapter = typeof scope === 'object' ? scope : undefined;
  const [chapterOffset, setChapterOffset] = useState(0);
  const [chapterAttempt, setChapterAttempt] = useState(0);
  const [loadedChapters, setLoadedChapters] = useState<{ offset: number; data: ChapterPage }>();
  const [chapterFailure, setChapterFailure] = useState<{
    offset: number;
    attempt: number;
    message: string;
  }>();
  const chapters = loadedChapters?.offset === chapterOffset ? loadedChapters.data : undefined;
  const chapterError =
    chapterFailure?.offset === chapterOffset && chapterFailure.attempt === chapterAttempt
      ? chapterFailure.message
      : undefined;
  useVisibleEffect(() => {
    if (!enabled || chapters || chapterError) return;
    const controller = new AbortController();
    void api<ChapterPage>(
      `${endpoint}/search-chapters?offset=${chapterOffset}&limit=${chaptersPerPage}`,
      { signal: controller.signal },
    )
      .then((data) => {
        if (!controller.signal.aborted) setLoadedChapters({ offset: chapterOffset, data });
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setChapterFailure({
            offset: chapterOffset,
            attempt: chapterAttempt,
            message: error.message,
          });
      });
    return () => controller.abort();
  }, [enabled, endpoint, chapters, chapterError, chapterOffset, chapterAttempt]);

  const [submitted, setSearch] = useState<Search | null>(null);
  const selectedBlocksChanged = useMemo(() => {
    if (!submitted?.block_ids) return false;
    const selected = new Set(selectedBlockIds);
    return (
      selected.size !== submitted.block_ids.length ||
      submitted.block_ids.some((id) => !selected.has(id))
    );
  }, [submitted, selectedBlockIds]);
  const search = selectedBlocksChanged ? null : submitted;
  const [{ page, attempt }, readPage] = useState({ page: 0, attempt: 0 });
  const [found, setFound] = useState<(SearchRequest & { result: SearchPage }) | null>(null);
  const [failure, setFailure] = useState<(SearchRequest & { message: string }) | null>(null);
  const [replacement, setReplacement] = useState('');
  const [useCaptures, setUseCaptures] = useState(false);
  const [checked, setChecked] = useState<Map<string, SearchHit>>(new Map());
  useEffect(() => {
    if (selectedBlocksChanged) {
      setSearch(null);
      setChecked(new Map());
    }
  }, [selectedBlocksChanged]);

  const lastResponse = found?.search === search ? found : null;
  const result =
    lastResponse?.page === page && lastResponse.attempt === attempt
      ? lastResponse.result
      : undefined;
  const error =
    failure?.search === search && failure.page === page && failure.attempt === attempt
      ? failure.message
      : undefined;
  useVisibleEffect(() => {
    if (!enabled || !search || result || error) return;
    const controller = new AbortController();
    void api<SearchPage>(`${endpoint}/search`, {
      method: 'POST',
      body: JSON.stringify({ ...search, offset: page * hitsPerPage, limit: hitsPerPage }),
      signal: controller.signal,
    })
      .then((data) => {
        if (!controller.signal.aborted) setFound({ search, page, attempt, result: data });
      })
      .catch((failure) => {
        if (!controller.signal.aborted)
          setFailure({ search, page, attempt, message: failure.message });
      });
    return () => controller.abort();
  }, [enabled, endpoint, search, page, attempt, result, error]);

  const clearResults = () => {
    setSearch(null);
    setChecked(new Map());
  };
  const setOption = (patch: Partial<typeof initial>) => {
    setOptions({ ...options, ...patch });
    clearResults();
  };
  const count = lastResponse?.result.count ?? 0;
  const canFind = !!options.query && (scope !== checkedBlocks || selectedBlockIds.length > 0);
  const visibleChapters = chapters?.items ?? [];
  const selectedChapterOnAnotherPage =
    chapter && !visibleChapters.some((item) => item.id === chapter.id);
  const chapterTotal = loadedChapters?.data.total ?? 0;
  const showChapterPage = (offset: number) => {
    setChapterFailure(undefined);
    setChapterOffset(offset);
  };
  const showResultPage = (page: number) => {
    setFailure(null);
    readPage({ page, attempt: 0 });
  };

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
  const changes = useMemo(
    () =>
      preview.error
        ? []
        : Array.from(checked.values()).filter(
            (hit) => hit.old_text !== preview.values.get(matchKey(hit)),
          ),
    [checked, preview],
  );
  const canApply = !!result && !disabled && isHead && changes.length > 0 && changes.length <= 2000;
  const apply = async () => {
    if (!canApply) return;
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
      <form
        className="find-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (!canFind) return;
          setChecked(new Map());
          showResultPage(0);
          setSearch({
            ...options,
            ...(scope === checkedBlocks && { block_ids: [...selectedBlockIds] }),
            ...(chapter && { chapter_id: chapter.id }),
          });
        }}
      >
        <label>
          查找原文
          <input
            value={options.query}
            onChange={(e) => setOption({ query: e.target.value })}
            aria-describedby="revision-search-help"
          />
        </label>
        <label>
          查找范围
          <select
            value={chapter?.id ?? (scope === checkedBlocks ? checkedBlocks : '')}
            onChange={(e) => {
              const value = e.target.value;
              setScope(
                visibleChapters.find((item) => item.id === value) ??
                  (value === checkedBlocks ? checkedBlocks : ''),
              );
              clearResults();
            }}
          >
            <option value="">全稿</option>
            <option value={checkedBlocks} disabled={!selectedBlockIds.length}>
              勾选的块（{selectedBlockIds.length}）
            </option>
            {selectedChapterOnAnotherPage && <option value={chapter.id}>{chapter.title}</option>}
            {visibleChapters.map((c) => (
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
            checked={options.case_sensitive}
            onChange={(e) => setOption({ case_sensitive: e.target.checked })}
          />
          区分大小写
        </label>
        <label className="inline-check">
          <input
            type="checkbox"
            checked={options.whole_word}
            onChange={(e) => setOption({ whole_word: e.target.checked })}
          />
          全词匹配
        </label>
        <button className="button" disabled={!canFind}>
          {scope === checkedBlocks ? '查找勾选块' : scope ? '查找本章' : '查找全稿'}
        </button>
      </form>
      <p id="revision-search-help" className="field-help">
        在此修订已保存的正文中查找。
      </p>
      {enabled && !chapters && !chapterError && <p role="status">正在读取章节范围…</p>}
      {chapterError && (
        <>
          <Issues issues={[chapterError]} />
          <button
            type="button"
            className="button small"
            onClick={() => setChapterAttempt(chapterAttempt + 1)}
          >
            重试读取章节范围
          </button>
        </>
      )}
      {chapterTotal > chaptersPerPage && (
        <div className="button-group" role="group" aria-label="查找范围章节分页">
          <button
            type="button"
            className="button small"
            disabled={chapterOffset === 0 || (!chapters && !chapterError)}
            onClick={() => showChapterPage(chapterOffset - chaptersPerPage)}
          >
            上一批章节
          </button>
          <span aria-live="polite">
            第 {Math.floor(chapterOffset / chaptersPerPage) + 1} /{' '}
            {Math.ceil(chapterTotal / chaptersPerPage)} 批
          </span>
          <button
            type="button"
            className="button small"
            disabled={chapters?.next_offset == null}
            onClick={() => {
              if (chapters?.next_offset != null) showChapterPage(chapters.next_offset);
            }}
          >
            下一批章节
          </button>
        </div>
      )}
      {search && !result && !error && <p role="status">正在查找…</p>}
      {error && (
        <>
          <Issues issues={[error]} />
          <button
            type="button"
            className="button small"
            onClick={() => readPage({ page, attempt: attempt + 1 })}
          >
            重试查找
          </button>
        </>
      )}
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
            </>
          )}
        </>
      )}
      {count > 0 && (
        <div className="button-group" role="group" aria-label="查找结果分页与替换">
          <button
            type="button"
            className="button small"
            disabled={!page || (!result && !error)}
            onClick={() => showResultPage(page - 1)}
          >
            上一页
          </button>
          <span>
            第 {page + 1} / {Math.ceil(count / hitsPerPage)} 页
          </span>
          <button
            type="button"
            className="button small"
            disabled={(page + 1) * hitsPerPage >= count || !result}
            onClick={() => showResultPage(page + 1)}
          >
            下一页
          </button>
          <button
            type="button"
            className="button primary"
            disabled={!canApply}
            onClick={() => void apply()}
          >
            替换已勾选的 {changes.length} 处
          </button>
        </div>
      )}
      {result && !preview.error && checked.size > changes.length && (
        <p>其中 {checked.size - changes.length} 处文字相同，保存时会跳过。</p>
      )}
      {result && changes.length > 2000 && <p>请分批替换，每次最多 2000 处。</p>}
    </>
  );
}
