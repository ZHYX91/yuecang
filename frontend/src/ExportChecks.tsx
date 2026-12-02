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
const pageSize = 50;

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
  const [open, setOpen] = useState(false);
  const scope = `/api/revisions/${encodeURIComponent(revision)}/export-checks?format=${encodeURIComponent(format)}`;
  const [position, setPosition] = useState({ scope, category: '', page: 0 });
  const { category, page } = position.scope === scope ? position : { category: '', page: 0 };
  const url = `${scope}&offset=${page * pageSize}&category=${encodeURIComponent(category)}`;
  const { state } = useWorkbench();
  const version = [
    state.versions.notes,
    state.versions.branches,
    state.versions.proposals,
    state.term_generation,
    state.versions.resources,
  ].join(':');
  const requestKey = `${url}:${version}`;
  const [response, setResponse] = useState<{ scope: string; key: string; report: Report } | null>(
    null,
  );
  const [failure, setFailure] = useState<{ key: string; message: string } | null>(null);
  useVisibleEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setFailure(null);
    void api<Report>(url, { signal: controller.signal })
      .then((report) => {
        if (controller.signal.aborted) return;
        if (page > 0 && page * pageSize >= report.total) {
          setPosition({
            scope,
            category,
            page: Math.max(0, Math.ceil(report.total / pageSize) - 1),
          });
          return;
        }
        setResponse({ scope, key: requestKey, report });
      })
      .catch((e) => {
        if (!controller.signal.aborted) setFailure({ key: requestKey, message: e.message });
      });
    return () => controller.abort();
  }, [url, requestKey, scope, category, page, open]);
  const current = response?.key === requestKey ? response.report : null;
  const counts = response?.scope === scope ? response.report.counts : null;
  const total =
    counts &&
    (category ? counts[category] || 0 : Object.values(counts).reduce((sum, n) => sum + n, 0));
  const error = failure?.key === requestKey ? failure.message : '';
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)} className="export-checks">
      <summary>导出前质量检查</summary>
      <Issues issues={error ? [error] : []} />
      {counts && (
        <label>
          检查项目
          <select
            value={category}
            onChange={(event) => setPosition({ scope, category: event.target.value, page: 0 })}
          >
            <option value="">全部项目</option>
            {Object.entries(categoryNames)
              .filter(([code]) => counts[code] || category === code)
              .map(([code, label]) => (
                <option key={code} value={code}>
                  {label}（{counts[code] || 0}）
                </option>
              ))}
          </select>
        </label>
      )}
      {open && !current && !error && <p role="status">正在检查…</p>}
      {current && (
        <>
          <p role="status">
            {current.total ? `发现 ${current.total} 项待核事项` : '本次检查未发现待核事项'}
          </p>
          <ul>
            {current.items.map((item, i) => (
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
        </>
      )}
      {total !== null && total > pageSize && (
        <Pager
          page={page}
          size={pageSize}
          total={total}
          onChange={(next) => setPosition({ scope, category, page: next })}
        />
      )}
    </details>
  );
}
