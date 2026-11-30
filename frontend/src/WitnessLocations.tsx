import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import type { RevisionFocus } from './types';

export interface Witness {
  source_id: string;
  block_id: string;
  start: number;
  end: number;
  role: 'copy' | 'original' | 'evidence' | 'source';
  number: number;
  previous: Neighbor | null;
  following: Neighbor | null;
  name: string;
  text: string;
  before: string;
  after: string;
  page?: number;
  page_preview: boolean;
  image_asset: string | null;
  truncated: boolean;
}

type Neighbor = { id: string; number: number; page?: number };
type Span = { start: number; end: number };
type Location = Span & {
  block_id: string;
  number: number;
  role: Exclude<Witness['role'], 'source'>;
  text: string;
};
type Cursor = { cursor: number; skip: number };
type LocationPage = { items: Location[]; next: Cursor | null };
export type LocationActions = {
  onLocate: (focus: RevisionFocus) => void;
  canLocate: (id: string) => boolean;
};

const roleLabels = { copy: '逐字对应', original: '修改后范围', evidence: '引用此依据的范围' };

function selectionSpan(quote: HTMLElement, w: Witness): Span | 'gap' | undefined {
  const selection = window.getSelection();
  if (!selection?.rangeCount) return;
  const selected = selection.getRangeAt(0);
  if (!quote.contains(selected.startContainer) || !quote.contains(selected.endContainer)) return;
  if (selected.collapsed) {
    const node = selected.startContainer;
    const el = node.nodeType === Node.ELEMENT_NODE ? (node as Element) : node.parentElement;
    const segment = el?.closest<HTMLElement>('[data-origin]');
    const length = Array.from(segment?.textContent || '').length;
    if (!segment || !length) return;
    const prefix = document.createRange();
    prefix.selectNodeContents(segment);
    prefix.setEnd(node, selected.startOffset);
    const start =
      Number(segment.dataset.origin) + Math.min(length - 1, Array.from(prefix.toString()).length);
    return { start, end: start + 1 };
  }
  // DOM Range uses UTF-16 offsets. Intersect the selected range with each
  // displayed source segment, which also handles backwards and multi-node selections.
  const ranges: Span[] = [];
  for (const segment of quote.querySelectorAll<HTMLElement>('[data-origin]')) {
    if (!selected.intersectsNode(segment) || !segment.textContent) continue;
    const overlap = document.createRange();
    overlap.selectNodeContents(segment);
    if (segment.contains(selected.startContainer))
      overlap.setStart(selected.startContainer, selected.startOffset);
    if (segment.contains(selected.endContainer))
      overlap.setEnd(selected.endContainer, selected.endOffset);
    if (overlap.collapsed) continue;
    const prefix = document.createRange();
    prefix.selectNodeContents(segment);
    prefix.setEnd(overlap.startContainer, overlap.startOffset);
    const start = Number(segment.dataset.origin) + Array.from(prefix.toString()).length;
    ranges.push({ start, end: start + Array.from(overlap.toString()).length });
  }
  if (!ranges.length) return;
  const span = { start: ranges[0].start, end: ranges[ranges.length - 1].end };
  if (w.truncated && span.start < w.end && span.end > w.start + Array.from(w.text).length)
    return 'gap';
  return span;
}

type ExcerptProps = { witness: Witness; revisionId: string } & LocationActions;

export default function WitnessLocations(props: ExcerptProps) {
  const [view, setView] = useState<Witness>();
  const [reading, setReading] = useState(false);
  const [error, setError] = useState('');
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  const witness = view || props.witness;
  const browse = async (item: Neighbor) => {
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setReading(true);
    setError('');
    const path = `/api/sources/${encodeURIComponent(witness.source_id)}/blocks/${encodeURIComponent(item.id)}/excerpt`;
    try {
      const data = await api<Witness>(path, { signal: controller.signal });
      if (!controller.signal.aborted) setView(data);
    } catch (e) {
      if (!controller.signal.aborted) setError((e as Error).message);
    } finally {
      if (!controller.signal.aborted) setReading(false);
    }
  };
  return (
    <div className="source-witness-excerpt">
      <strong>{witness.name}</strong>
      <div className="button-group">
        {([witness.previous, witness.following] as const).map(
          (item, i) =>
            item && (
              <button
                type="button"
                className="text-button"
                key={i}
                disabled={reading}
                onClick={() => void browse(item)}
              >
                {witness.page_preview && item.page
                  ? `原件第 ${item.page} 页`
                  : `来源第 ${item.number} 块`}
              </button>
            ),
        )}
        {view && (
          <button
            type="button"
            className="text-button"
            disabled={reading}
            onClick={() => {
              setView(undefined);
              setError('');
            }}
          >
            返回对应摘录
          </button>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
      {reading ? (
        <p role="status">正在读取原件…</p>
      ) : (
        <Excerpt key={witness.block_id + '/' + witness.role} {...props} witness={witness} />
      )}
    </div>
  );
}

function Excerpt({ witness: w, revisionId, onLocate, canLocate }: ExcerptProps) {
  const [failed, setFailed] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<{
    target: Span | 'page';
    items: Location[];
    next: Cursor | null;
  }>();
  const quote = useRef<HTMLQuoteElement>(null);
  const writable = useRef(canLocate);
  useEffect(() => { writable.current = canLocate; }, [canLocate]);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  const locate = (item: Location) =>
    onLocate({ blockId: item.block_id, start: item.start, end: item.end });
  const lookup = async (target: Span | 'page', from?: Cursor) => {
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setLoading(true);
    setError('');
    setResult(undefined);
    const items: Location[] = [];
    let next: Cursor | null = from || { cursor: 0, skip: 0 };
    try {
      do {
        const params = new URLSearchParams(
          target === 'page'
            ? { page: 'true' }
            : { start: String(target.start), end: String(target.end) },
        );
        params.set('cursor', String(next.cursor));
        params.set('skip', String(next.skip));
        const path = `/api/revisions/${encodeURIComponent(revisionId)}/source-locations/${encodeURIComponent(w.source_id)}/${encodeURIComponent(w.block_id)}?${params}`;
        const page: LocationPage = await api<LocationPage>(path, { signal: controller.signal });
        if (controller.signal.aborted) return;
        items.push(...page.items);
        next = page.next;
      } while (next && items.length < 2);
      // Rewritten passages and multiple occurrences always show their candidates.
      if (
        !from &&
        !next &&
        items.length === 1 &&
        items[0].role === 'copy' &&
        writable.current(items[0].block_id)
      ) {
        locate(items[0]);
      } else {
        setResult({ target, items, next });
      }
    } catch (e) {
      if (!controller.signal.aborted) setError((e as Error).message);
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  };
  const lookupExcerpt = () => {
    const range = quote.current ? selectionSpan(quote.current, w) : undefined;
    if (range === 'gap') {
      pending.current?.abort();
      setLoading(false);
      setResult(undefined);
      setError('选区跨过了未显示的原文，请缩小选区后再定位。');
      return;
    }
    void lookup(range || { start: w.start, end: w.end });
  };
  const sourcePath = `/api/sources/${encodeURIComponent(w.source_id)}`;
  const image = w.page_preview
    ? `${sourcePath}/blocks/${encodeURIComponent(w.block_id)}/page-preview`
    : w.image_asset
      ? `${sourcePath}/resources/${encodeURIComponent(w.image_asset)}`
      : undefined;
  return (
    <section>
      <p className="field-help">
        {
          {
            copy: '对应原文',
            original: '修改前的原文',
            evidence: '修订引用的依据',
            source: '原件摘录',
          }[w.role]
        }
        {w.page ? ` · 第 ${w.page} 页` : ''} · 字符 {w.start}–{w.end}
      </p>
      <blockquote ref={quote} onClick={lookupExcerpt}>
        <span data-origin={w.start - Array.from(w.before).length}>{w.before}</span>
        {w.text ? <mark data-origin={w.start}>{w.text}</mark> : <mark>（空段）</mark>}
        {w.truncated && '…'}
        <span data-origin={w.end}>{w.after}</span>
      </blockquote>
      {w.truncated && (
        <p className="field-help">摘录展示前 3000 字。可在整理稿中选取较短的范围核对。</p>
      )}
      <button
        className="text-button"
        onMouseDown={(e) => e.preventDefault()}
        onClick={lookupExcerpt}
      >
        在整理稿定位原文
      </button>
      {image &&
        (failed ? (
          <p>无法显示原件图像，仍可核对上方提取文字。</p>
        ) : (
          <button
            type="button"
            className="witness-image-button"
            aria-label={
              w.page_preview ? `定位第 ${w.page} 页对应的整理稿` : '定位此原图对应的整理稿'
            }
            onClick={() => void lookup(w.page_preview ? 'page' : { start: w.start, end: w.end })}
          >
            <img
              loading="lazy"
              alt={w.page_preview ? `${w.name} 原件第 ${w.page} 页` : `${w.name} 来源原图`}
              src={image}
              onError={() => setFailed(true)}
            />
          </button>
        ))}
      {loading && <p role="status">正在查找整理稿中的对应位置…</p>}
      {error && <p role="alert">{error}</p>}
      {result && (
        <div className="witness-results" aria-live="polite">
          <p>
            {!result.items.length
              ? '当前整理稿没有收录此来源范围。'
              : result.target === 'page'
                ? '本页在整理稿中的对应范围'
                : result.items.length === 1 && result.items[0].role !== 'copy'
                  ? '此处经过改写或作为依据引用，可查看对应的修订范围。'
                  : '请选择整理稿中的对应位置'}
          </p>
          {result.items.map((item) => (
            <button
              className="button small"
              key={[item.block_id, item.start, item.end, item.role].join('/')}
              disabled={!canLocate(item.block_id)}
              onClick={() => locate(item)}
            >
              第 {item.number} 块 · 字符 {item.start}–{item.end} · {roleLabels[item.role]}{' '}
              {item.text}
            </button>
          ))}
          {result.items.some((item) => !canLocate(item.block_id)) && (
            <p>保存或放弃该块的修改后可定位。</p>
          )}
          {result.next && (
            <button
              className="text-button"
              onClick={() => void lookup(result.target, result.next!)}
            >
              查看更多对应位置
            </button>
          )}
        </div>
      )}
    </section>
  );
}
