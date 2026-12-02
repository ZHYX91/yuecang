import { useVisibleEffect } from './visibility';
import { useMemo, useRef, useState } from 'react';
import { focusText, frozenOffset } from './editorial';
import { api, post } from './api';
import { useWorkbench } from './store';
import { Badge, Empty, Issues, Pager, Search, usePagination } from './components';
import SourceRecovery from './SourceRecovery';
import SourceInspection from './SourceInspection';
import AssignmentEditor from './AssignmentEditor';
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
const selectable = (block: Block) => textOf(block).length > 0 || structureTypes.has(block.type);

type SourceDetail = Source & {
  blocks: Block[];
  dispositions: { block_id: string; kind: string }[];
};
const noBlocks: Block[] = [];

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
  const { state, run, busy } = useWorkbench();
  const dispositionGeneration = state.disposition_generation;
  const [source, setSource] = useState<SourceDetail | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(Boolean(sourceId));
  const [query, setQuery] = useState('');
  const [range, setRange] = useState<{ block: Block; start: number; end: number } | null>(null);
  const textareas = useRef<Record<string, HTMLTextAreaElement | null>>({});
  const blocks = source?.blocks || noBlocks;
  useVisibleEffect(() => {
    setError('');
    if (!sourceId) return;
    const controller = new AbortController();
    void api<SourceDetail>(`/api/sources/${encodeURIComponent(sourceId)}`, {
      signal: controller.signal,
    })
      .then((data) => {
        if (!controller.signal.aborted) setSource(data);
      })
      .catch((error) => {
        if (!controller.signal.aborted) setError(error.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [sourceId, dispositionGeneration]);
  const blockPositions = useMemo(
    () => new Map(blocks.map((block, index) => [block.id, index])),
    [blocks],
  );
  const dispositionKinds = useMemo(() => {
    const kinds = new Map<string, Set<string>>();
    for (const item of source?.dispositions || []) {
      const labels = kinds.get(item.block_id) || new Set<string>();
      labels.add(dispositionLabels[item.kind] || item.kind);
      kinds.set(item.block_id, labels);
    }
    return new Map(Array.from(kinds, ([id, labels]) => [id, [...labels].join(' · ')]));
  }, [source?.dispositions]);
  const filtered = useMemo(() => {
    const term = query.trim().toLowerCase();
    return term ? blocks.filter((block) => textOf(block).toLowerCase().includes(term)) : blocks;
  }, [blocks, query]);
  const selectedKeys = useMemo(() => new Set(selections.map(spanKey)), [selections]);
  const pagination = usePagination(filtered, compact ? 10 : 15);
  const lastFocus = useRef<RevisionFocus | null>(null);
  useVisibleEffect(() => {
    if (!focus || lastFocus.current === focus) return;
    const index = blockPositions.get(focus.blockId);
    if (index === undefined) return;
    setRange(null);
    if (query) {
      setQuery('');
      return;
    }
    const page = Math.floor(index / pagination.size);
    if (page !== pagination.page) {
      pagination.setPage(page);
      return;
    }
    const field = textareas.current[focus.blockId];
    if (field) focusText(field, textOf(blocks[index]), focus);
    else
      document.getElementById('source-block-' + focus.blockId)?.scrollIntoView({ block: 'center' });
    lastFocus.current = focus;
  }, [focus, blocks, blockPositions, query, pagination.page, pagination.size, pagination.setPage]);
  const toSpan = (block: Block, start = 0, end?: number): SelectedSpan => {
    const text = textOf(block);
    return {
      source_id: sourceId,
      block_id: block.id,
      start,
      end: end ?? characterLength(text),
      text: end === undefined ? text : Array.from(text).slice(start, end).join(''),
      source_name: source ? nameOf(source) : sourceId,
      type: block.type,
    };
  };
  const pageChoices = pagination.visible.filter(selectable);
  const wholeBlockOnly =
    range && (structureTypes.has(range.block.type) || !!range.block.resources?.length);
  if (!sourceId)
    return (
      <Empty title="选择一份来源" icon="sources">
        <p>在上方选择文件，查看原文与结构。</p>
      </Empty>
    );
  if (loading)
    return (
      <div className="loading-inline" role="status">
        <span className="spinner" aria-hidden="true" />
        正在读取来源…
      </div>
    );
  if (error && !source) return <Issues issues={[error]} />;
  return (
    <div className={`source-panel ${compact ? 'compact' : ''}`}>
      <Issues issues={error ? [error] : []} />
      {source && (
        <div className="source-panel-meta">
          <div>
            <strong title={nameOf(source)}>{nameOf(source)}</strong>
            <span>{blocks.length} 个内容块</span>
          </div>
          <Badge status={source.status || 'ready'} />
          {source.asset_sha && (
            <a
              className="button small"
              href={`/api/sources/${sourceId}/resources/${source.asset_sha}`}
              download
            >
              下载原件
            </a>
          )}
        </div>
      )}
      <Issues issues={source?.issues} />
      {!compact && source && <AssignmentEditor key={sourceId} sourceId={sourceId} />}
      {!compact &&
        source &&
        (['txt', 'markdown'].includes(source.metadata?.source_format) ||
          /\.(txt|md|markdown)$/i.test(fileNameOf(source))) && (
          <SourceRecovery key={sourceId} sourceId={sourceId} />
        )}
      {!compact && source && (
        <SourceInspection key={sourceId} source={source} blocks={blocks} add={add} />
      )}
      {add && source && source.metadata?.suggested_segments?.length > 0 && (
        <details className="segment-suggestions">
          <summary>识别到 {source.metadata.suggested_segments.length} 个范围候选</summary>
          <p className="muted">候选不会自动归并。确认范围后，可选入整理片段。</p>
          {source.metadata.suggested_segments.map((segment: RecordData, index: number) => (
            <div className="segment-row" key={index}>
              <span>
                <strong>{segment.title || '待确认范围'}</strong>
                <small>
                  {segment.block_ids?.length || 0} 个内容块 · {segment.reason || '需确认归属'}
                </small>
              </span>
              <button
                className="button small"
                onClick={() => {
                  const ids = new Set<string>(segment.block_ids);
                  add(
                    blocks
                      .filter((block) => ids.has(block.id) && selectable(block))
                      .map((block) => toSpan(block)),
                  );
                }}
              >
                选择此范围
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
            pagination.setPage(0);
          }}
          placeholder="搜索来源内容"
        />
        {add && (
          <button
            className="button small"
            disabled={!pageChoices.length}
            onClick={() => add(pageChoices.map((block) => toSpan(block)))}
          >
            选择本页
          </button>
        )}
      </div>
      {range && add && (
        <div className="range-action">
          <span role="status">
            第 {(blockPositions.get(range.block.id) ?? 0) + 1} 块 · 已选 {range.end - range.start}{' '}
            字{wholeBlockOnly && ' · 此块含结构或资源，需要整块选入'}
          </span>
          <button
            className="button small accent"
            onClick={() => {
              add([
                wholeBlockOnly ? toSpan(range.block) : toSpan(range.block, range.start, range.end),
              ]);
              setRange(null);
            }}
          >
            {wholeBlockOnly ? '选择整个内容块' : '采用所选文字'}
          </button>
        </div>
      )}
      <div className="source-blocks">
        {pagination.visible.map((block) => {
          const full = toSpan(block);
          const key = spanKey(full);
          const checked = selectedKeys.has(key);
          const number = (blockPositions.get(block.id) ?? 0) + 1;
          const text = textOf(block);
          return (
            <article
              id={compact ? undefined : 'source-block-' + block.id}
              className={`source-block ${checked ? 'is-selected' : ''}`}
              key={block.id}
            >
              <div className="block-heading">
                <label>
                  {add && (
                    <input
                      type="checkbox"
                      aria-label={`选择第 ${number} 块`}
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
              {!text.trim() && text.length > 0 ? (
                <p className="blank-block">空白 / 分隔 · {full.end} 个字符</p>
              ) : text ? (
                <textarea
                  ref={(element) => {
                    if (element) textareas.current[block.id] = element;
                    else delete textareas.current[block.id];
                  }}
                  className={`source-text type-${block.type}`}
                  aria-label={`来源内容 ${number}`}
                  value={text}
                  readOnly
                  rows={Math.max(2, Math.min(10, Math.ceil(text.length / (compact ? 35 : 60))))}
                  onSelect={(event) => {
                    const { selectionStart, selectionEnd } = event.currentTarget;
                    setRange(
                      selectionEnd > selectionStart
                        ? {
                            block,
                            start: frozenOffset(text, selectionStart),
                            end: frozenOffset(text, selectionEnd),
                          }
                        : null,
                    );
                  }}
                />
              ) : (
                <p className="muted resource-placeholder">
                  此块为{blockLabels[block.type] || '资源'}，原始结构会随所选片段保留。
                </p>
              )}
              {block.issues && <Issues issues={block.issues} />}
              {(block.resources || [])
                .filter((resource: RecordData) => resource.sha256)
                .map((resource: RecordData, ordinal: number) => (
                  <SourceResource
                    key={`${resource.sha256}:${ordinal}`}
                    sourceId={sourceId}
                    resource={resource}
                  />
                ))}
              <div className="disposition-row">
                <span>{dispositionKinds.get(block.id)}</span>
                <select
                  aria-label={`来源块 ${number} 处置`}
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
        })}
        {!filtered.length && (
          <Empty title={query ? '没有匹配的内容' : '暂无可用内容'}>
            <p>{query ? '尝试其他关键词。' : '检查提取状态或来源问题。'}</p>
          </Empty>
        )}
      </div>
      <Pager
        page={pagination.page}
        total={filtered.length}
        size={pagination.size}
        onChange={(page) => {
          setRange(null);
          pagination.setPage(page);
        }}
      />
    </div>
  );
}

export function SourceResource({ sourceId, resource }: { sourceId: string; resource: RecordData }) {
  const [open, setOpen] = useState(false);
  const url = `/api/sources/${encodeURIComponent(sourceId)}/resources/${encodeURIComponent(resource.sha256)}`;
  const raster = resource.mime
    ? ['image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/bmp'].includes(resource.mime)
    : /\.(png|jpe?g|gif|webp|bmp)$/i.test(resource.name || '');
  return (
    <div className="source-resource">
      <div className="button-group">
        {raster && (
          <button className="text-button" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? '收起原图' : '核对原图'}
          </button>
        )}
        <a href={url} download>
          {resource.name || '下载来源资源'}
        </a>
      </div>
      {raster && open && (
        <img src={url} alt={resource.name || '来源原图，用于核对提取内容'} loading="lazy" />
      )}
    </div>
  );
}
