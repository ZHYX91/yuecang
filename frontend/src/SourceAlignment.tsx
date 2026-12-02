import { useMemo, useRef, useState } from 'react';
import { post } from './api';
import { Empty, Issues, Pager, shortId, usePagination } from './components';
import {
  SourceRangeContent,
  SourceRangeReadStatus,
  useSourceRangePreviews,
} from './SourceRangeContent';
import {
  readSourceSpans,
  sourceSelectionPreviewLength,
  sourceSpanSelection,
  type SourceRange,
  type SourceRangePreview,
} from './sourceSpans';
import { useWorkbench } from './store';
import { spanKey, type SelectedSpan } from './types';
import { useVisibleEffect } from './visibility';

const kindLabels: Record<string, string> = {
  exact_duplicate: '相同文字',
  different_text: '文字不同',
  left_only: '仅左侧',
  right_only: '仅右侧',
  ambiguous: '对齐关系待确认',
};

const rangesPerSide = 3;
const sides = ['left', 'right'] as const;
type Side = (typeof sides)[number];
const sideLabels: Record<Side, string> = { left: '左侧', right: '右侧' };

interface AlignmentRow {
  id: string;
  kind: string;
  reasons: string[];
  left: SourceRange[];
  right: SourceRange[];
}

interface AlignmentReport {
  rows: AlignmentRow[];
  incomplete: boolean;
}

function AlignmentResults({
  rows,
  busy,
  add,
}: {
  rows: AlignmentRow[];
  busy: boolean;
  add: (spans: SelectedSpan[]) => void;
}) {
  const [pages, setPages] = useState<Record<string, number>>({});
  const requested = useMemo(
    () =>
      rows.flatMap((row) =>
        sides.flatMap((side) => {
          const offset = (pages[row.id + side] || 0) * rangesPerSide;
          return row[side].slice(offset, offset + rangesPerSide);
        }),
      ),
    [rows, pages],
  );
  const { previews, error, retry } = useSourceRangePreviews(requested);
  const byRange = new Map(previews?.map((preview) => [spanKey(preview), preview]));
  const selection = useRef<AbortController | null>(null);
  const [selecting, setSelecting] = useState(false);
  const [selectionError, setSelectionError] = useState('');

  useVisibleEffect(() => {
    setSelecting(false);
    return () => {
      selection.current?.abort();
      selection.current = null;
    };
  }, []);

  const adopt = async (ranges: SourceRange[]) => {
    if (selection.current) return;
    setSelectionError('');
    const missing = ranges.filter((range) => !byRange.has(spanKey(range)));
    if (!missing.length) {
      add(ranges.map((range) => sourceSpanSelection(byRange.get(spanKey(range))!)));
      return;
    }
    const controller = new AbortController();
    selection.current = controller;
    setSelecting(true);
    try {
      const loaded = await readSourceSpans(missing, {
        signal: controller.signal,
        previewLimit: sourceSelectionPreviewLength,
      });
      if (controller.signal.aborted) return;
      const selected = new Map<string, SourceRangePreview>(byRange);
      for (const preview of loaded) selected.set(spanKey(preview), preview);
      add(ranges.map((range) => sourceSpanSelection(selected.get(spanKey(range))!)));
    } catch (error) {
      if (!controller.signal.aborted)
        setSelectionError(error instanceof Error ? error.message : '无法读取待采用的原文范围。');
    } finally {
      if (!controller.signal.aborted) {
        selection.current = null;
        setSelecting(false);
      }
    }
  };

  return (
    <>
      {requested.length > 0 && !previews && <SourceRangeReadStatus {...{ error, retry }} />}
      {selecting && <p role="status">正在读取待采用的原文范围…</p>}
      <Issues issues={selectionError ? [selectionError] : []} />
      {rows.map((row) => (
        <article className="difference-card" key={row.id}>
          <div className="block-heading">
            <strong>{kindLabels[row.kind] || row.kind}</strong>
            <span>{(row.reasons || []).join('；')}</span>
          </div>
          <div className="diff-grid">
            {sides.map((side) => {
              const id = row.id + side;
              const label = sideLabels[side];
              const ranges = row[side];
              const page = pages[id] || 0;
              const offset = page * rangesPerSide;
              return (
                <div className={side === 'left' ? 'diff-before' : 'diff-after'} key={side}>
                  <small>
                    {label}已归属范围 · {ranges.length} 段
                  </small>
                  <div className="alignment-ranges">
                    {ranges.slice(offset, offset + rangesPerSide).map((range) => {
                      const key = spanKey(range);
                      const preview = byRange.get(key);
                      return (
                        <div key={key}>
                          <small>
                            块 {shortId(range.block_id)} · 字符 {range.start}–{range.end}
                          </small>
                          {preview && <SourceRangeContent preview={preview} />}
                        </div>
                      );
                    })}
                  </div>
                  {ranges.length > rangesPerSide && (
                    <Pager
                      page={page}
                      total={ranges.length}
                      size={rangesPerSide}
                      onChange={(next) => setPages((previous) => ({ ...previous, [id]: next }))}
                    />
                  )}
                  <button
                    className="button small"
                    disabled={busy || selecting || !ranges.length || !previews}
                    onClick={() => void adopt(ranges)}
                  >
                    采用{label}范围
                  </button>
                </div>
              );
            })}
          </div>
        </article>
      ))}
    </>
  );
}

export default function SourceAlignment({
  bookId,
  editionId,
  leftId,
  rightId,
  add,
}: {
  bookId: string;
  editionId: string;
  leftId: string;
  rightId: string;
  add: (spans: SelectedSpan[]) => void;
}) {
  const { run, busy } = useWorkbench();
  const [report, setReport] = useState<AlignmentReport | null>(null);
  const { page, setPage, size } = usePagination(report?.rows || [], 10);
  const visible = useMemo(
    () => report?.rows.slice(page * size, (page + 1) * size) || [],
    [report, page, size],
  );
  const align = async () => {
    setReport(null);
    setPage(0);
    const result = await run('', () =>
      post<AlignmentReport>('/api/alignment', {
        book_id: bookId,
        edition_id: editionId,
        left_source_id: leftId,
        right_source_id: rightId,
      }),
    );
    if (result) setReport(result);
  };
  return (
    <section className="card source-alignment">
      <div className="card-heading">
        <div>
          <h2>同一版本的内容对齐</h2>
          <p className="muted">
            只比较已经归属到目标图书和版本的范围。相同文字可择一，差异和不确定范围由你决定。
          </p>
        </div>
        <button
          className="button"
          disabled={busy > 0 || !bookId || !editionId || !leftId || !rightId || leftId === rightId}
          onClick={() => void align()}
        >
          对齐已归属内容
        </button>
      </div>
      {!editionId && (
        <p className="field-help">请先选择目标版本，并为两份来源保存明确的片段归属。</p>
      )}
      {report && (
        <>
          {report.incomplete && (
            <Issues issues={['本次对齐达到处理上限，未覆盖的范围须另行核对。']} />
          )}
          <AlignmentResults rows={visible} busy={busy > 0} add={add} />
          {!report.rows.length && (
            <Empty title="暂无可对齐的已归属范围">
              <p>先将两份来源中的相关片段归属到相同图书和版本，再重试。</p>
            </Empty>
          )}
          <Pager page={page} total={report.rows.length} size={size} onChange={setPage} />
        </>
      )}
    </section>
  );
}
