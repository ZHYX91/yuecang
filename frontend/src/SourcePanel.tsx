import { useMemo, useRef, useState } from 'react';
import { focusText, frozenOffset } from './editorial';
import { api, post } from './api';
import { useWorkbench } from './store';
import { Badge, Empty, Issues, Pager, Search } from './components';
import { readSourceSpans, sourcePreviewLength, sourceSelectionPreviewLength } from './sourceSpans';
import SourceRecovery from './SourceRecovery';
import SourceInspection from './SourceInspection';
import AssignmentEditor from './AssignmentEditor';
import { SourceResource } from './SourceResource';
import { useVisibleEffect } from './visibility';
import {
  type RevisionFocus,
  characterLength,
  fileNameOf,
  nameOf,
  spanKey,
  textOf,
  type Block,
  type RecordData,
  type SelectedSpan,
  type Source,
} from './types';

const blockLabels: Record<string, string> = {
  heading: '标题',
  paragraph: '正文',
  list: '列表',
  table: '表格',
  figure: '图片',
  image: '图片',
  formula: '公式',
  footnote: '脚注',
  code: '代码',
  page_break: '分页',
  unknown: '待识别',
};
const dispositionLabels: Record<string, string> = {
  used: '已归属',
  pending: '待处理',
  ignored: '明确忽略',
  attachment: '附属内容',
  duplicate: '重复内容',
};
const structureTypes = new Set(['figure', 'unknown', 'formula', 'table']);

type PreviewBlock = Block & { number: number; text_length: number; text_start: number };
type BlockPage = {
  offset: number;
  total: number;
  blocks: PreviewBlock[];
  dispositions: { block_id: string; kind: string }[];
};
type SourceCursor = { offset: number; focus?: RevisionFocus };
type RangeChoice = {
  span: SelectedSpan;
  number: number;
  wholeBlock: boolean;
  selectedLength: number;
};

const selectable = (block: PreviewBlock) => block.text_length > 0 || structureTypes.has(block.type);

function wholeSpan(sourceId: string, sourceName: string, block: PreviewBlock): SelectedSpan {
  // Preserve the original span even when only a portion of its text is visible.
  return {
    source_id: sourceId,
    block_id: block.id,
    start: 0,
    end: block.text_length,
    text: Array.from(textOf(block)).slice(0, sourceSelectionPreviewLength).join(''),
    source_name: sourceName,
    type: block.type,
  };
}

function readBlocks(sourceId: string, parameters: Record<string, string>, signal: AbortSignal) {
  return api<BlockPage>(
    '/api/sources/' + encodeURIComponent(sourceId) + '/blocks?' + new URLSearchParams(parameters),
    { signal },
  );
}

export function SourcePanel({
  sourceId,
  focus,
  selections = [],
  add,
  remove,
  compact = false,
}: {
  sourceId: string;
  focus?: RevisionFocus | null;
  selections?: SelectedSpan[];
  add?: (spans: SelectedSpan[]) => void;
  remove?: (key: string) => void;
  compact?: boolean;
}) {
  const { state } = useWorkbench();
  const dispositionGeneration = state.disposition_generation;
  const [summary, setSummary] = useState<{ data?: Source; error?: string }>();
  const [query, setQuery] = useState('');
  const [cursor, setCursor] = useState<SourceCursor>({ offset: 0, focus: focus ?? undefined });
  const [lastFocus, setLastFocus] = useState(focus);
  const [result, setResult] = useState<{
    term: string;
    cursor: SourceCursor;
    data?: BlockPage;
    error?: string;
  }>();
  const [range, setRange] = useState<RangeChoice | null>(null);
  const [segmentBusy, setSegmentBusy] = useState<number | null>(null);
  const [segmentError, setSegmentError] = useState('');
  const segmentRequest = useRef<AbortController | null>(null);
  const term = query.trim();
  const source = summary?.data;
  const matchesRequest = result?.cursor === cursor && result.term === term;
  const pageError = matchesRequest ? result.error : undefined;
  const page = matchesRequest && !pageError ? result.data : undefined;
  // Keep pagination available while fetching an adjacent page of the same result.
  const total = result?.term === term ? result.data?.total : undefined;
  const size = compact ? 10 : 15;

  if (lastFocus !== focus) {
    setLastFocus(focus);
    if (focus) {
      setQuery('');
      setRange(null);
      setCursor({ offset: 0, focus });
    }
  }

  useVisibleEffect(() => {
    if (!sourceId) return;
    const controller = new AbortController();
    void api<Source>('/api/sources/' + encodeURIComponent(sourceId) + '?summary=true', {
      signal: controller.signal,
    })
      .then((data) => {
        if (!controller.signal.aborted) setSummary({ data });
      })
      .catch((error) => {
        if (!controller.signal.aborted) setSummary({ error: error.message });
      });
    return () => controller.abort();
  }, [sourceId]);

  useVisibleEffect(() => {
    if (!sourceId) return;
    const controller = new AbortController();
    const params = { offset: String(cursor.offset), limit: String(size) };
    const timer = window.setTimeout(
      () => {
        void readBlocks(
          sourceId,
          {
            ...params,
            ...(term ? { search: term } : {}),
            ...(cursor.focus ? { block_id: cursor.focus.blockId } : {}),
          },
          controller.signal,
        )
          .then((data) => {
            if (!controller.signal.aborted) setResult({ term, cursor, data });
          })
          .catch((error) => {
            if (!controller.signal.aborted)
              setResult((previous) => ({
                term,
                cursor,
                error: error.message,
                data: previous?.term === term ? previous.data : undefined,
              }));
          });
      },
      term && result?.term !== term ? 180 : 0,
    );
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [sourceId, dispositionGeneration, cursor, term, size]);

  useVisibleEffect(() => () => segmentRequest.current?.abort(), []);

  const dispositionKinds = useMemo(() => {
    const kinds = new Map<string, Set<string>>();
    for (const item of page?.dispositions || []) {
      const labels = kinds.get(item.block_id) || new Set<string>();
      labels.add(dispositionLabels[item.kind] || item.kind);
      kinds.set(item.block_id, labels);
    }
    return new Map(Array.from(kinds, ([id, labels]) => [id, [...labels].join(' · ')]));
  }, [page?.dispositions]);
  const selectedKeys = useMemo(() => new Set(selections.map(spanKey)), [selections]);

  if (!sourceId)
    return (
      <Empty title="选择一份来源" icon="sources">
        <p>在上方选择文件，查看原文与结构。</p>
      </Empty>
    );
  if (!summary) return <SourceLoading />;
  if (!source) return <Issues issues={summary.error ? [summary.error] : []} />;
  const sourceName = nameOf(source);
  const pageChoices = page?.blocks.filter(selectable) ?? [];
  const selectSegment = async (segment: number) => {
    if (segmentRequest.current) return;
    const controller = new AbortController();
    segmentRequest.current = controller;
    setSegmentBusy(segment);
    setSegmentError('');
    const selected: SelectedSpan[] = [];
    let offset = 0;
    try {
      do {
        const data = await readBlocks(
          sourceId,
          {
            offset: String(offset),
            limit: '100',
            preview_limit: String(sourceSelectionPreviewLength),
            segment: String(segment),
          },
          controller.signal,
        );
        selected.push(
          ...data.blocks.filter(selectable).map((block) => wholeSpan(sourceId, sourceName, block)),
        );
        offset = data.offset + data.blocks.length;
        if (!data.blocks.length || offset >= data.total) break;
      } while (!controller.signal.aborted);
      if (!controller.signal.aborted) add?.(selected);
    } catch (error) {
      if (!controller.signal.aborted) setSegmentError((error as Error).message);
    } finally {
      segmentRequest.current = null;
      setSegmentBusy(null);
    }
  };
  return (
    <div className={compact ? 'source-panel compact' : 'source-panel'}>
      <div className="source-panel-meta">
        <div>
          <strong title={sourceName}>{sourceName}</strong>
          <span>{source.block_count} 个内容块</span>
        </div>
        <Badge status={source.status || 'ready'} />
        {source.asset_sha && (
          <a
            className="button small"
            href={'/api/sources/' + encodeURIComponent(sourceId) + '/resources/' + source.asset_sha}
            download
          >
            下载原件
          </a>
        )}
      </div>
      <Issues issues={source.issues} />
      {!compact && <AssignmentEditor key={sourceId} sourceId={sourceId} />}
      {!compact &&
        (['txt', 'markdown'].includes(source.metadata?.source_format) ||
          /\.(txt|md|markdown)$/i.test(fileNameOf(source))) && (
          <SourceRecovery key={sourceId} sourceId={sourceId} />
        )}
      {!compact && <SourceInspection key={sourceId} source={source} add={add} />}
      {add && source.metadata?.suggested_segments?.length > 0 && (
        <details className="segment-suggestions">
          <summary>识别到 {source.metadata.suggested_segments.length} 个范围候选</summary>
          <p className="muted">候选不会自动归并。确认范围后，可选入整理片段。</p>
          <Issues issues={segmentError ? [segmentError] : []} />
          {source.metadata.suggested_segments.map((segment: RecordData, index: number) => (
            <div className="segment-row" key={index}>
              <span>
                <strong>{segment.title || '待确认范围'}</strong>
                <small>
                  {segment.block_count || 0} 个内容块 · {segment.reason || '需确认归属'}
                </small>
              </span>
              <button
                className="button small"
                disabled={segmentBusy !== null}
                onClick={() => void selectSegment(index)}
              >
                {segmentBusy === index ? '正在选择范围…' : '选择此范围'}
              </button>
            </div>
          ))}
        </details>
      )}
      <div className="source-toolbar">
        <Search
          value={query}
          onChange={(value) => {
            setQuery(value);
            setRange(null);
            if (term !== value.trim() || cursor.focus) setCursor({ offset: 0 });
          }}
          placeholder="搜索来源内容"
        />
        {add && (
          <button
            className="button small"
            disabled={!pageChoices.length}
            onClick={() => add(pageChoices.map((block) => wholeSpan(sourceId, sourceName, block)))}
          >
            选择本页
          </button>
        )}
      </div>
      {range && add && (
        <div className="range-action">
          <span role="status">
            第 {range.number} 块 · 已选 {range.selectedLength} 字
            {range.wholeBlock && ' · 此块含结构或资源，需要整块选入'}
          </span>
          <button
            className="button small accent"
            onClick={() => {
              add([range.span]);
              setRange(null);
            }}
          >
            {range.wholeBlock ? '选择整个内容块' : '采用所选文字'}
          </button>
        </div>
      )}
      <div className="source-blocks" aria-busy={!page && !pageError}>
        {page?.blocks.map((block) => (
          <SourceBlockCard
            key={block.id}
            sourceId={sourceId}
            sourceName={sourceName}
            block={block}
            disposition={dispositionKinds.get(block.id)}
            selectedKeys={selectedKeys}
            compact={compact}
            focus={cursor.focus?.blockId === block.id ? cursor.focus : undefined}
            add={add}
            remove={remove}
            setRange={setRange}
          />
        ))}
        {page?.total === 0 && (
          <Empty title={term ? '没有匹配的内容' : '暂无可用内容'}>
            <p>{term ? '尝试其他关键词。' : '检查提取状态或来源问题。'}</p>
          </Empty>
        )}
        {pageError ? (
          <>
            <Issues issues={[pageError]} />
            <button className="button small" onClick={() => setCursor({ ...cursor })}>
              重试读取来源
            </button>
          </>
        ) : (
          !page && <SourceLoading />
        )}
      </div>
      {total !== undefined && (
        <Pager
          page={Math.floor((page?.offset ?? cursor.offset) / size)}
          total={total}
          size={size}
          onChange={(number) => {
            setRange(null);
            setCursor({ offset: number * size });
          }}
        />
      )}
    </div>
  );
}

function SourceLoading({ children = '正在读取来源…' }: { children?: string }) {
  return (
    <div className="loading-inline" role="status">
      <span className="spinner" aria-hidden="true" />
      {children}
    </div>
  );
}

function SourceBlockCard({
  sourceId,
  sourceName,
  block,
  disposition,
  selectedKeys,
  compact,
  focus,
  add,
  remove,
  setRange,
}: {
  sourceId: string;
  sourceName: string;
  block: PreviewBlock;
  disposition?: string;
  selectedKeys: Set<string>;
  compact: boolean;
  focus?: RevisionFocus;
  add?: (spans: SelectedSpan[]) => void;
  remove?: (key: string) => void;
  setRange: (choice: RangeChoice | null) => void;
}) {
  const { run, busy } = useWorkbench();
  const [chunkStart, setChunkStart] = useState<number>();
  const [chunk, setChunk] = useState<{ start: number; text?: string; error?: string }>();
  const [chunkAttempt, setChunkAttempt] = useState(0);
  const field = useRef<HTMLTextAreaElement | null>(null);
  const article = useRef<HTMLElement | null>(null);
  const lastFocus = useRef<RevisionFocus>(undefined);
  const initialText = textOf(block);
  const initialEnd = block.text_start + characterLength(initialText);
  const focusStart = focus?.start;
  const focusEnd = focus?.end ?? focusStart;
  const focusWindowStart = Math.max(0, Math.min(block.text_length - 1, focusStart ?? 0) - 300);
  const focusChunk =
    focusStart !== undefined &&
    (focusStart < block.text_start ||
      focusStart > initialEnd ||
      ((focusEnd ?? focusStart) > initialEnd &&
        focusWindowStart + sourcePreviewLength > initialEnd))
      ? focusWindowStart
      : undefined;
  const desiredStart = chunkStart ?? focusChunk;
  const activeChunk = chunk?.start === desiredStart ? chunk : undefined;
  const waiting = desiredStart !== undefined && !activeChunk;
  const text = activeChunk?.text ?? initialText;
  const start = activeChunk?.text !== undefined ? activeChunk.start : block.text_start;
  const end = activeChunk?.text === undefined ? initialEnd : start + characterLength(text);
  const full = wholeSpan(sourceId, sourceName, block);
  const key = spanKey(full);
  const checked = selectedKeys.has(key);
  const number = block.number;
  const wholeBlockOnly = structureTypes.has(block.type) || !!block.resources?.length;

  useVisibleEffect(() => {
    if (desiredStart === undefined || activeChunk) return;
    const controller = new AbortController();
    void readSourceSpans(
      [
        {
          source_id: sourceId,
          block_id: block.id,
          start: 0,
          end: block.text_length,
          preview_start: desiredStart,
        },
      ],
      { signal: controller.signal, previewLimit: sourcePreviewLength },
    )
      .then(([preview]) => {
        if (!controller.signal.aborted)
          setChunk({ start: preview.preview_start, text: preview.text });
      })
      .catch((error) => {
        if (!controller.signal.aborted) setChunk({ start: desiredStart, error: error.message });
      });
    return () => controller.abort();
  }, [sourceId, block.id, block.text_length, desiredStart, chunkAttempt]);

  useVisibleEffect(() => {
    if (!focus || waiting || activeChunk?.error || lastFocus.current === focus) return;
    if (field.current)
      focusText(field.current, text, {
        ...focus,
        start: Math.max(0, (focus.start ?? start) - start),
        end: Math.max(0, (focus.end ?? focus.start ?? start) - start),
      });
    else article.current?.scrollIntoView({ block: 'center' });
    lastFocus.current = focus;
  }, [focus, start, text, waiting, activeChunk?.error]);

  const goToChunk = (offset: number) => {
    setRange(null);
    setChunkStart(offset);
  };

  return (
    <article
      ref={article}
      id={compact ? undefined : 'source-block-' + block.id}
      className={checked ? 'source-block is-selected' : 'source-block'}
    >
      <div className="block-heading">
        <label>
          {add && (
            <input
              type="checkbox"
              aria-label={'选择第 ' + number + ' 块'}
              checked={checked}
              disabled={!selectable(block)}
              onChange={(event) => (event.target.checked ? add([full]) : remove?.(key))}
            />
          )}
          <span className="block-number">{String(number).padStart(2, '0')}</span>
          <span>{blockLabels[block.type] || block.type || '正文'}</span>
        </label>
        {block.locator?.page && <span>第 {block.locator.page} 页</span>}
      </div>
      {activeChunk?.error && (
        <>
          <Issues issues={[activeChunk.error]} />
          <button
            className="button small"
            onClick={() => {
              setRange(null);
              setChunk(undefined);
              setChunkAttempt((number) => number + 1);
            }}
          >
            重试读取此段
          </button>
        </>
      )}
      {waiting ? (
        <SourceLoading>正在读取此块的文字…</SourceLoading>
      ) : !text.trim() && text.length > 0 ? (
        <p className="blank-block">空白 / 分隔 · {end - start} 个字符</p>
      ) : text ? (
        <textarea
          ref={field}
          className={'source-text type-' + block.type}
          aria-label={'来源内容 ' + number}
          value={text}
          readOnly
          rows={Math.max(2, Math.min(10, Math.ceil(text.length / (compact ? 35 : 60))))}
          onSelect={(event) => {
            const { selectionStart, selectionEnd } = event.currentTarget;
            if (selectionEnd <= selectionStart) {
              setRange(null);
              return;
            }
            const from = frozenOffset(text, selectionStart);
            const to = frozenOffset(text, selectionEnd);
            setRange({
              span: wholeBlockOnly
                ? full
                : {
                    ...full,
                    start: start + from,
                    end: start + to,
                    text: Array.from(text)
                      .slice(from, Math.min(to, from + sourceSelectionPreviewLength))
                      .join(''),
                  },
              number,
              selectedLength: to - from,
              wholeBlock: wholeBlockOnly,
            });
          }}
        />
      ) : (
        <p className="muted resource-placeholder">
          此块为{blockLabels[block.type] || '资源'}，原始结构会随所选片段保留。
        </p>
      )}
      {(start > 0 || end < block.text_length) && (
        <div className="pager">
          <span>
            第 {start + 1}–{end} 字 · 共 {block.text_length.toLocaleString()} 字
          </span>
          <div>
            <button
              className="button small"
              disabled={waiting || start === 0}
              onClick={() => goToChunk(Math.max(0, start - sourcePreviewLength))}
            >
              上一段来源内容
            </button>
            <button
              className="button small"
              disabled={waiting || end >= block.text_length}
              onClick={() => goToChunk(end)}
            >
              下一段来源内容
            </button>
          </div>
        </div>
      )}
      {block.issues && <Issues issues={block.issues} />}
      {(block.resources || [])
        .filter((resource: RecordData) => resource.sha256)
        .map((resource: RecordData, ordinal: number) => (
          <SourceResource
            key={resource.sha256 + ':' + ordinal}
            sourceId={sourceId}
            resource={resource}
          />
        ))}
      <div className="disposition-row">
        <span>{disposition}</span>
        <select
          aria-label={'来源块 ' + number + ' 处置'}
          value=""
          disabled={busy > 0}
          onChange={async (event) => {
            const kind = event.target.value;
            if (!kind) return;
            await run('来源块处置已记录。', () =>
              post('/api/dispositions', {
                source_id: sourceId,
                block_id: block.id,
                start: 0,
                end: full.end,
                kind,
                reason: '用户在来源预览中明确选择',
              }),
            );
          }}
        >
          <option value="">标记此块…</option>
          <option value="ignored">明确忽略</option>
          <option value="attachment">保留为附属内容</option>
          <option value="duplicate">标记重复内容</option>
          <option value="pending">恢复待处理</option>
        </select>
      </div>
    </article>
  );
}
