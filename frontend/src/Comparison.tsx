import { useState } from 'react';
import { api } from './api';
import { Badge, Empty, Issues, Pager } from './components';
import { characterLength } from './types';
import { useVisibleEffect } from './visibility';

const pageSize = 10;
const previewSize = 300;
const excerptSize = 1000;

type Pair = { left_source_id: string; right_source_id: string };
type Side = 'left' | 'right';
type Difference = {
  tag: string;
  left_span: [number, number];
  right_span: [number, number];
  left_preview: string;
  right_preview: string;
};
type ComparisonPage = {
  relation: string;
  automatic_equivalence: boolean;
  left_chars: number;
  right_chars: number;
  difference_region_count: number;
  unresolved_region_count: number;
  offset: number;
  opcodes: Difference[];
};
type Excerpt = { text: string; offset: number; total: number; next_offset: number | null };
type ExcerptOffsets = Record<Side, number>;

const names = { left: '左侧', right: '右侧' };
const tags: Record<string, string> = {
  replace: '替换',
  insert: '右侧新增',
  delete: '左侧独有',
  unresolved: '尚未对齐',
};

function readComparison<T>(
  path: string,
  data: Pair & Record<string, string | number>,
  signal: AbortSignal,
) {
  return api<T>(path, { method: 'POST', body: JSON.stringify(data), signal });
}

export default function Comparison({ leftId, rightId }: { leftId: string; rightId: string }) {
  return (
    <SourceComparison key={JSON.stringify([leftId, rightId])} leftId={leftId} rightId={rightId} />
  );
}

function SourceComparison({ leftId, rightId }: { leftId: string; rightId: string }) {
  const [request, setRequest] = useState<{ offset: number }>();
  const [received, setReceived] = useState<{
    request: { offset: number };
    data?: ComparisonPage;
    error?: string;
  }>();
  const pair = { left_source_id: leftId, right_source_id: rightId };
  const pending = Boolean(request && request !== received?.request);
  const data = received?.data;
  const page = pending ? undefined : data;
  const uncertain = data?.relation === 'empty_or_uncertain';

  useVisibleEffect(() => {
    if (!request || request === received?.request) return;
    const controller = new AbortController();
    void readComparison<ComparisonPage>(
      '/api/compare',
      { left_source_id: leftId, right_source_id: rightId, offset: request.offset, limit: pageSize },
      controller.signal,
    )
      .then((data) => {
        if (!controller.signal.aborted) setReceived({ request, data });
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setReceived((previous) => ({ request, data: previous?.data, error: error.message }));
      });
    return () => controller.abort();
  }, [leftId, rightId, request]);

  return (
    <section className="card comparison-results">
      <div className="card-heading">
        <div>
          <h2>来源差异</h2>
          <p className="muted">逐字差异辅助判断，内容相似不代表同一版本。</p>
        </div>
        <button
          className="button"
          disabled={!leftId || !rightId || leftId === rightId || pending}
          onClick={() => setRequest({ offset: 0 })}
        >
          比较左右来源
        </button>
      </div>
      {data && (
        <>
          <div className="compare-summary">
            <Badge status={data.automatic_equivalence ? 'ready' : 'waiting_review'}>
              {data.automatic_equivalence
                ? '原文逐字一致'
                : uncertain
                  ? '缺少可比较的文字'
                  : '存在差异，需确认版本关系'}
            </Badge>
            <span>
              左 {data.left_chars.toLocaleString()} 字 · 右 {data.right_chars.toLocaleString()} 字
              {!uncertain && ' · ' + data.difference_region_count.toLocaleString() + ' 处差异'}
            </span>
          </div>
          {data.unresolved_region_count > 0 && (
            <Issues
              issues={[
                '有 ' +
                  data.unresolved_region_count +
                  ' 个较大范围尚未可靠对齐，保留为待处理区间。',
              ]}
            />
          )}
        </>
      )}
      {!pending && received?.error && <Issues issues={[received.error]} />}
      {pending && (
        <div className="loading-inline" role="status">
          <span className="spinner" aria-hidden="true" />
          正在读取来源差异…
        </div>
      )}
      {page?.opcodes.map((difference, offset) => (
        <DifferenceCard
          key={page.offset + offset}
          index={page.offset + offset}
          pair={pair}
          difference={difference}
        />
      ))}
      {page?.automatic_equivalence && (
        <Empty title="两份来源的文字一致" icon="check">
          <p>可以选择其中一份作为底本，仍保留不同来源记录。</p>
        </Empty>
      )}
      {data && data.difference_region_count > pageSize && (
        <Pager
          page={Math.floor((pending ? (request?.offset ?? data.offset) : data.offset) / pageSize)}
          total={data.difference_region_count}
          size={pageSize}
          onChange={(number) => setRequest({ offset: number * pageSize })}
        />
      )}
    </section>
  );
}

function DifferenceCard({
  index,
  pair,
  difference,
}: {
  index: number;
  pair: Pair;
  difference: Difference;
}) {
  const { left_source_id: leftId, right_source_id: rightId } = pair;
  const [offsets, setOffsets] = useState<ExcerptOffsets>();
  const [received, setReceived] = useState<{
    offsets: ExcerptOffsets;
    data?: Record<Side, Excerpt>;
    error?: string;
  }>();
  const excerpt = received?.offsets === offsets ? received : undefined;
  const expanded = offsets !== undefined;
  const needsExcerpt = (['left', 'right'] as const).some((side) => {
    const [start, end] = difference[side === 'left' ? 'left_span' : 'right_span'];
    return end - start > previewSize;
  });

  useVisibleEffect(() => {
    if (!offsets || offsets === received?.offsets) return;
    const controller = new AbortController();
    void readComparison<Record<Side, Excerpt>>(
      '/api/compare/excerpt',
      {
        left_source_id: leftId,
        right_source_id: rightId,
        index,
        left_offset: offsets.left,
        right_offset: offsets.right,
        limit: excerptSize,
      },
      controller.signal,
    )
      .then((data) => {
        if (!controller.signal.aborted) setReceived({ offsets, data });
      })
      .catch((error) => {
        if (!controller.signal.aborted) setReceived({ offsets, error: error.message });
      });
    return () => controller.abort();
  }, [leftId, rightId, index, offsets]);

  return (
    <article className="difference-card">
      <div className="block-heading">
        <span>
          差异 {index + 1} · {tags[difference.tag] || difference.tag}
        </span>
        {needsExcerpt && (
          <button
            className="text-button"
            aria-expanded={expanded}
            onClick={() => setOffsets(expanded ? undefined : { left: 0, right: 0 })}
          >
            {expanded ? '收起完整差异' : '展开完整差异'}
          </button>
        )}
      </div>
      {expanded && !excerpt && (
        <p className="muted" role="status">
          正在读取差异片段…
        </p>
      )}
      {expanded && excerpt?.error && <Issues issues={[excerpt.error]} />}
      <div className="diff-grid">
        {(['left', 'right'] as const).map((side) => {
          const region = difference[side === 'left' ? 'left_span' : 'right_span'];
          const preview = difference[side === 'left' ? 'left_preview' : 'right_preview'];
          const visible = excerpt?.data?.[side];
          const label = names[side];
          return (
            <div className={side === 'left' ? 'diff-before' : 'diff-after'} key={side}>
              <span>
                {label} {region[0]}–{region[1]}
              </span>
              <p>
                {(visible?.text ?? preview) || '（无）'}
                {!visible && region[1] - region[0] > previewSize && '…（预览前 300 字）'}
              </p>
              {visible && visible.total > excerptSize && (
                <div className="pager">
                  <span>
                    第 {visible.offset + 1}–{visible.offset + characterLength(visible.text)} 字 · 共{' '}
                    {visible.total.toLocaleString()} 字
                  </span>
                  <div>
                    <button
                      className="button small"
                      disabled={visible.offset === 0}
                      onClick={() =>
                        setOffsets(
                          (previous) =>
                            previous && {
                              ...previous,
                              [side]: Math.max(0, visible.offset - excerptSize),
                            },
                        )
                      }
                    >
                      {label}上一段
                    </button>
                    <button
                      className="button small"
                      disabled={visible.next_offset == null}
                      onClick={() =>
                        setOffsets(
                          (previous) =>
                            previous && {
                              ...previous,
                              [side]: visible.next_offset ?? visible.offset,
                            },
                        )
                      }
                    >
                      {label}下一段
                    </button>
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </article>
  );
}
