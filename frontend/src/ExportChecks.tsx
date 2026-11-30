import { useEffect, useState } from 'react';
import { api } from './api';
import { Issues, Pager } from './components';
import { useWorkbench } from './store';

interface Report {
  total: number;
  items: { code: string; message: string; number?: number; start?: number }[];
}
export default function ExportChecks({ revision, format }: { revision: string; format: string }) {
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState(0);
  const [result, setResult] = useState<Report | null>(null);
  const [error, setError] = useState('');
  const { state } = useWorkbench();
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setError('');
    setResult(null);
    void api<Report>(
      `/api/revisions/${revision}/export-checks?format=${format}&offset=${page * 50}`,
      { signal: controller.signal },
    )
      .then((report) => {
        if (!controller.signal.aborted) setResult(report);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      });
    return () => controller.abort();
  }, [revision, format, page, open, state.event_id]);
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)} className="export-checks">
      <summary>导出前质量检查</summary>
      <Issues issues={error ? [error] : []} />
      {open && !result && !error && <p role="status">正在检查…</p>}
      {result && (
        <>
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
                {item.message}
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
