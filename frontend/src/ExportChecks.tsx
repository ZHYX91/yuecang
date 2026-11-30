import { useVisibleEffect } from './visibility';
import { useState } from 'react';
import { api } from './api';
import { Issues, Pager } from './components';
import { useWorkbench } from './store';
import type { RevisionFocus } from './types';

const categoryNames: Record<string, string> = {
  empty: '空稿',
  empty_chapter: '空章节',
  empty_heading: '空标题',
  duplicate: '重复段落',
  structure: '已编辑结构',
  format: '格式降级',
  resource: '缺失资源',
  revision_issue: '修订提示',
  pending: '高风险提案',
  note: '未解决批注',
  term: '本书术语',
};

interface Report {
  total: number;
  counts: Record<string, number>;
  items: {
    code: string;
    message: string;
    number?: number;
    start?: number;
    end?: number;
    block_id?: string;
    related_block_id?: string;
    related_number?: number;
    request_id?: string;
    target_revision_id?: string;
  }[];
}
export default function ExportChecks({
  revision,
  format,
  openRevision,
  openReview,
}: {
  revision: string;
  format: string;
  openRevision: (id: string, focus?: RevisionFocus) => void;
  openReview: (id: string) => void;
}) {
  const [category, setCategory] = useState('');
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState(0);
  const [result, setResult] = useState<Report | null>(null);
  const [error, setError] = useState('');
  const { state } = useWorkbench();
  useVisibleEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setError('');
    setResult(null);
    void api<Report>(
      `/api/revisions/${revision}/export-checks?format=${format}&offset=${page * 50}&category=${encodeURIComponent(category)}`,
      { signal: controller.signal },
    )
      .then((report) => {
        if (controller.signal.aborted) return;
        if (page > 0 && page * 50 >= report.total)
          setPage(Math.max(0, Math.ceil(report.total / 50) - 1));
        else setResult(report);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      });
    return () => controller.abort();
  }, [revision, format, page, category, open, state.versions.notes, state.versions.branches, state.versions.proposals, state.term_generation, state.versions.resources]);
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)} className="export-checks">
      <summary>导出前质量检查</summary>
      <Issues issues={error ? [error] : []} />
      {open && !result && !error && <p role="status">正在检查…</p>}
      {result && (
        <>
          <label>
            检查项目
            <select
              value={category}
              onChange={(e) => {
                setCategory(e.target.value);
                setPage(0);
              }}
            >
              <option value="">全部项目</option>
              {Object.entries(categoryNames)
                .filter(([code]) => result.counts[code] || category === code)
                .map(([code, label]) => (
                  <option key={code} value={code}>
                    {label}（{result.counts[code] || 0}）
                  </option>
                ))}
            </select>
          </label>
          <p role="status">
            {result.total ? `发现 ${result.total} 项待核事项` : '本次检查未发现待核事项'}
          </p>
          <ul>
            {result.items.map((item, i) => (
              <li key={i}>
                {item.number && (
                  <strong>
                    第 {item.number} 块{item.start !== undefined && ` · 字符 ${item.start}`}　
                  </strong>
                )}
                {item.message}{' '}
                {item.block_id && (
                  <button
                    type="button"
                    className="text-button"
                    onClick={() =>
                      openRevision(item.target_revision_id || revision, {
                        blockId: item.block_id!,
                        start: item.start,
                        end: item.end,
                      })
                    }
                  >
                    {item.code === 'note' ? '定位批注原文' : '定位正文'}
                  </button>
                )}
                {item.related_block_id && (
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => openRevision(revision, { blockId: item.related_block_id! })}
                  >
                    对照第 {item.related_number} 块
                  </button>
                )}
                {item.request_id && (
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => openReview(item.request_id!)}
                  >
                    打开审阅
                  </button>
                )}
              </li>
            ))}
          </ul>
          {result.total > 50 && (
            <Pager page={page} size={50} total={result.total} onChange={setPage} />
          )}
        </>
      )}
    </details>
  );
}
