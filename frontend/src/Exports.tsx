import { useVisibleEffect } from './visibility';
import { useState } from 'react';
import ExportChecks from './ExportChecks';
import { api, post } from './api';
import { useCollection } from './collections';
import {
  Badge,
  Empty,
  Icon,
  Issues,
  JsonDetails,
  Pager,
  Search,
  SectionHeading,
  date,
  shortId,
} from './components';
import { useWorkbench } from './store';
import type { Revision, RevisionFocus } from './types';

export default function Exports({
  preferredRevision,
  openRevision,
  openReview,
}: {
  preferredRevision: string;
  openRevision: (id: string, focus?: RevisionFocus) => void;
  openReview: (id: string) => void;
}) {
  const { state, run, busy, remember, notify } = useWorkbench();
  const [chosenRevision, setChosenRevision] = useState<string | null>(null);
  const revisionId = chosenRevision ?? preferredRevision;
  const [revisionQuery, setRevisionQuery] = useState('');
  const [exportQuery, setExportQuery] = useState('');
  const [format, setFormat] = useState('markdown');
  const [draftApproval, setDraftApproval] = useState('');
  const [revisionError, setRevisionError] = useState<{ id: string; message: string } | null>(null);
  const revisions = useCollection('revisions', { search: revisionQuery.trim() }, 20);
  const revision =
    revisions.items.find((item) => item.id === revisionId) ||
    state.revisions.find((item) => item.id === revisionId);
  const missingRevision = revisionId && !revision ? revisionId : '';
  useVisibleEffect(() => {
    if (!missingRevision) return;
    const controller = new AbortController();
    setRevisionError(null);
    void api<Revision>(`/api/revisions/${encodeURIComponent(missingRevision)}?summary=true`, {
      signal: controller.signal,
    })
      .then((summary) => {
        if (!controller.signal.aborted) remember('revisions', [summary]);
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setRevisionError({
            id: missingRevision,
            message: error instanceof Error ? error.message : '无法读取整理稿。',
          });
      });
    return () => controller.abort();
  }, [missingRevision, remember]);
  const revisionChoices =
    revision && !revisions.items.some((item) => item.id === revision.id)
      ? [revision, ...revisions.items]
      : revisions.items;
  const isDraft = revision && revision.status !== 'final';
  const exportSelection = `${revisionId}:${format}`;
  const allowDraft = !!isDraft && draftApproval === exportSelection;
  const pagination = useCollection('exports', { search: exportQuery.trim() }, 15);
  const submit = async () => {
    const result = await run('', () =>
      post('/api/exports', { revision_id: revisionId, format, allow_draft: allowDraft }),
    );
    if (!result) return;
    const state = result.job?.state;
    if (state === 'succeeded') notify('此修订的同格式导出已完成，可在导出记录中下载。', 'success');
    else if (['failed', 'needs_attention', 'cancelled', 'paused'].includes(state))
      notify('已有同格式导出任务，请在任务中心查看该任务并处理。');
    else notify('导出任务已登记，完成后可从导出记录下载。', 'success');
  };
  return (
    <>
      <SectionHeading title="整理稿导出" description="选择整理稿修订和格式，检查后生成导出。" />
      <section className="card export-form">
        <div className="export-options">
          <Search
            value={revisionQuery}
            onChange={(value) => {
              setRevisionQuery(value);
              revisions.setPage(0);
            }}
            placeholder="按书名或编号搜索整理稿"
          />
          <label>
            整理稿
            <select
              aria-label="导出整理稿"
              value={revisionId}
              onChange={(event) => {
                const id = event.target.value;
                const selected = revisionChoices.find((item) => item.id === id);
                if (selected) remember('revisions', [selected]);
                setChosenRevision(id);
                setDraftApproval('');
              }}
            >
              <option value="">选择要导出的修订</option>
              {revisionChoices.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.metadata?.title ||
                    state.books.find((book) => book.id === item.book_id)?.title ||
                    '整理稿'}{' '}
                  · {shortId(item.id)} · {item.status === 'final' ? '已定版' : '草稿'}
                </option>
              ))}
            </select>
          </label>
          <Pager
            page={revisions.page}
            total={revisions.total}
            size={revisions.size}
            onChange={revisions.setPage}
          />
          <Issues
            issues={[
              revisions.error,
              revisionError?.id === revisionId ? revisionError.message : '',
            ].filter(Boolean)}
          />
          <div className="format-choices" role="group" aria-label="导出格式">
            {[
              ['markdown', 'Markdown', '正文与资源，便于继续编辑'],
              ['epub', 'EPUB', '带目录与元信息的电子书'],
              ['txt', '纯文本', '兼容性优先，明确记录格式降级'],
            ].map(([value, label, description]) => (
              <button
                key={value}
                className={`format-choice ${format === value ? 'active' : ''}`}
                aria-pressed={format === value}
                onClick={() => {
                  if (format !== value) setDraftApproval('');
                  setFormat(value);
                }}
              >
                <strong>{label}</strong>
                <span>{description}</span>
              </button>
            ))}
          </div>
          {revision && (
            <ExportChecks
              revision={revisionId}
              format={format}
              openRevision={openRevision}
              openReview={openReview}
            />
          )}
          {isDraft && (
            <label className="checkbox-label">
              <input
                type="checkbox"
                checked={allowDraft}
                onChange={(event) => setDraftApproval(event.target.checked ? exportSelection : '')}
              />
              导出带问题说明的草稿；此操作不会将其定版。
            </label>
          )}
          <div className="button-group">
            <button
              className="button primary"
              disabled={!revision || (isDraft && !allowDraft) || busy > 0}
              onClick={() => void submit()}
            >
              <Icon name="exports" size={17} />
              生成导出
            </button>
            {revision && (
              <button className="button" onClick={() => openRevision(revisionId)}>
                查看整理稿
              </button>
            )}
          </div>
        </div>
      </section>
      <div className="card-heading standalone">
        <h2>
          导出记录 <span className="count">{pagination.total}</span>
        </h2>
      </div>
      <div className="list-toolbar">
        <Search
          value={exportQuery}
          onChange={(value) => {
            setExportQuery(value);
            pagination.setPage(0);
          }}
          placeholder="按书名或编号搜索导出记录"
        />
      </div>
      <Issues issues={pagination.error ? [pagination.error] : []} />
      {pagination.loading && (
        <p role="status" className="field-help">
          正在读取导出记录…
        </p>
      )}
      <div className="export-list">
        {pagination.items.map((item) => (
          <article key={item.id} className="card export-record">
            <div className="export-record-main">
              <span className="file-type">{(item.format || 'FILE').toUpperCase()}</span>
              <div>
                <h3>
                  {item.title ||
                    state.revisions.find((rev) => rev.id === item.revision_id)?.metadata?.title ||
                    '整理稿导出'}
                </h3>
                <p className="muted">
                  修订 {shortId(item.revision_id)} · {date(item.created_at)}
                </p>
              </div>
              <Badge status={item.status || 'succeeded'} />
              {item.revision_id && (
                <button className="button small" onClick={() => openRevision(item.revision_id)}>
                  查看关联整理稿
                </button>
              )}
              {(!item.status || ['succeeded', 'completed', 'ready'].includes(item.status)) && (
                <div className="button-group" role="group" aria-label="下载导出">
                  <a
                    className="button small"
                    href={`/api/exports/${encodeURIComponent(item.id)}/download`}
                    download
                  >
                    下载文件
                  </a>
                  <a
                    className={`button small ${item.format === 'markdown' ? 'primary' : ''}`}
                    href={`/api/exports/${encodeURIComponent(item.id)}/bundle`}
                    download
                  >
                    下载完整导出包 <Icon name="exports" size={15} />
                  </a>
                </div>
              )}
            </div>
            <Issues
              issues={item.issues || item.warnings || item.report?.issues || item.report?.warnings}
            />
            {(item.report?.destination || item.path) && (
              <p className="export-path">{item.report?.destination || item.path}</p>
            )}
            <JsonDetails title="查看导出清单" value={item.manifest || item.report || item} />
          </article>
        ))}
      </div>
      {!pagination.loading && !pagination.error && !pagination.items.length && (
        <Empty
          title={exportQuery.trim() ? '没有符合条件的导出记录' : '还没有导出记录'}
          icon="exports"
        >
          <p>选择整理稿和格式，生成第一份整理成果。</p>
        </Empty>
      )}
      <Pager
        page={pagination.page}
        total={pagination.total}
        size={pagination.size}
        onChange={pagination.setPage}
      />
    </>
  );
}
