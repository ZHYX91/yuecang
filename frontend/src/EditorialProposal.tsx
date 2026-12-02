import { useVisibleEffect } from './visibility';
import { useState } from 'react';
import { api, post } from './api';
import { Badge, Issues, shortId } from './components';
import { reviewModes, visibleWhitespace, type ReviewMode } from './editorial';
import { useWorkbench } from './store';
import { nameOf, type RecordData, type RevisionFocus } from './types';

type OpenAt = (id: string, focus?: RevisionFocus) => void;

export default function EditorialProposal({
  proposal,
  decisionKeys,
  bookTitle,
  openRevision,
  openSource,
}: {
  proposal: RecordData;
  decisionKeys?: string;
  bookTitle?: string;
  openRevision: OpenAt;
  openSource?: OpenAt;
}) {
  const { state, busy, run } = useWorkbench();
  const branchHead = state.branches.find(
    (branch) => branch.id === proposal.branch_id,
  )?.head_revision_id;
  const detailVersion =
    proposal.status === 'pending' ? (branchHead ?? state.versions.branches) : proposal.status;
  const [detail, setDetail] = useState<RecordData | null>(null);
  const [pagePreview, setPagePreview] = useState('');
  const [imageError, setImageError] = useState(false);
  const [failure, setFailure] = useState('');
  const [retry, setRetry] = useState(0);
  const [separator, setSeparator] = useState<string | null>(null);
  const [replacement, setReplacement] = useState<string | null>(null);
  useVisibleEffect(() => {
    const controller = new AbortController();
    setFailure('');
    void api(`/api/proposals/${encodeURIComponent(proposal.id)}/detail`, {
      signal: controller.signal,
    })
      .then((data) => {
        if (!controller.signal.aborted) setDetail(data);
      })
      .catch((error) => {
        if (!controller.signal.aborted) setFailure(error.message);
      });
    return () => controller.abort();
  }, [proposal.id, proposal.status, detailVersion, state.term_generation, retry]);
  const op = proposal.operations?.[0] || proposal.correction || {};
  const protectedSpellings: string[] = detail?.protected_spellings ?? [];
  const ctx = detail?.context;
  const basis = detail?.manuscript_basis;
  const original = ctx?.old_text ?? op.old_text ?? '';
  const suggested = ctx?.new_text ?? op.text ?? '';
  const proposed =
    separator !== null && ctx?.join_left !== undefined
      ? ctx.join_left + separator + ctx.join_right
      : (replacement ?? suggested);
  const structure = op.type === 'split_block' || op.type === 'join_blocks';
  const mode = detail?.mode as ReviewMode | undefined;
  const focus = {
    blockId: ctx?.block_id ?? op.block_id,
    start: ctx?.start ?? op.start,
    end: ctx?.end ?? op.end,
  };
  const pending = proposal.status === 'pending';
  const applied = detail?.applied;
  const adjusted = applied?.actor?.startsWith('user-adjusted-ai');
  const acceptedText =
    applied?.text ??
    (applied?.separator !== undefined && ctx?.join_left !== undefined
      ? ctx.join_left + applied.separator + ctx.join_right
      : undefined);
  const stale = detail?.stale;
  const from = proposal.revision_id || proposal.base_revision_id;
  const decide = async (accept: boolean) => {
    const result = await run(accept ? '建议已接受并生成新修订。' : '已拒绝这条建议。', () =>
      post(`/api/proposals/${proposal.id}/decide?compact=true`, {
        decision: accept ? 'accept' : 'reject',
        ...(accept && replacement !== null ? { replacement } : {}),
        ...(accept && separator !== null ? { separator } : {}),
      }),
    );
    if (result) setReplacement(null);
  };
  return (
    <article
      className="card proposal-card"
      role="listitem"
      aria-labelledby={`proposal-reason-${proposal.id}`}
      tabIndex={-1}
      data-pending={pending}
      aria-keyshortcuts={pending ? decisionKeys : undefined}
    >
      <div className="proposal-heading">
        <div>
          <span className="eyebrow">
            {bookTitle || '整理稿校订'} ·{' '}
            {mode && reviewModes[mode] ? reviewModes[mode][0] : '文字校订'}
            {detail?.creative && ' · 创作内容'}
          </span>
          <h3 id={`proposal-reason-${proposal.id}`}>{proposal.reason || '检查并确认这处修改'}</h3>
        </div>
        <Badge status={proposal.status || 'pending'} />
      </div>
      <div className="diff-grid">
        <div className="diff-before">
          <span>{basis ? '文字依据 · 送审时保存的原句' : '原文'}</span>
          <p>
            {ctx?.before}
            <del>{visibleWhitespace(original) || '（插入处）'}</del>
            {ctx?.after}
          </p>
        </div>
        <div className="diff-after">
          <span>{pending ? '建议' : '模型原始建议'}</span>
          <p>
            {ctx?.before}
            <ins>{visibleWhitespace(proposed) || '（删除）'}</ins>
            {ctx?.after}
          </p>
        </div>
      </div>
      {pending && protectedSpellings.length > 0 && (
        <p className="field-help" role="note">
          原始建议涉及本书标为保留的写法：{protectedSpellings.join('、')}。请对照原文后决定。
        </p>
      )}
      {structure && <p className="field-help">¶ 表示两个内容块之间的分段。</p>}
      {/[\r\n]/.test(original + proposed) && (
        <p className="field-help">↵ 表示原文或建议中的换行。</p>
      )}
      {adjusted && acceptedText !== undefined && (
        <div className="editorial-result">
          <strong>人工调整后实际采纳</strong>
          <p className="editorial-preview">
            {ctx?.before}
            {acceptedText || '（删除）'}
            {ctx?.after}
          </p>
        </div>
      )}
      {ctx && (
        <details className="editorial-result">
          <summary>{pending ? '阅读修改后文字' : '阅读模型原始建议'}</summary>
          <p className="editorial-preview">
            {ctx.before}
            {proposed}
            {ctx.after}
          </p>
        </details>
      )}
      {failure && (
        <>
          <Issues issues={[failure]} />
          <button className="text-button" onClick={() => setRetry((n) => n + 1)}>
            重新读取提案详情
          </button>
        </>
      )}
      {stale && pending && <Issues issues={['整理稿已变化，此提案需要重新审阅。']} />}
      {pending && op.type === 'join_blocks' && ctx?.join_left !== undefined && (
        <label>
          合段连接方式
          <select
            value={separator ?? op.separator ?? ''}
            disabled={busy > 0 || stale}
            onChange={(e) =>
              setSeparator(e.target.value === (op.separator ?? '') ? null : e.target.value)
            }
          >
            <option value="">直接相连</option>
            <option value=" ">加一个空格</option>
          </select>
        </label>
      )}
      {replacement !== null && (
        <label>
          调整建议文字
          <textarea value={replacement} onChange={(e) => setReplacement(e.target.value)} />
        </label>
      )}
      <div className="proposal-footer">
        <div className="muted">
          块 {shortId(focus.blockId)}
          {focus.start !== undefined && ` · 字符 ${focus.start}–${focus.end}`}
          {proposal.risk === 'high' && ' · 风险较高'}
        </div>
        <div className="button-group">
          {from && (
            <button
              className="button small"
              onClick={() =>
                basis
                  ? openRevision(basis.revision_id, {
                      blockId: basis.block_id,
                      start: basis.start,
                      end: basis.end,
                    })
                  : openRevision(from, focus)
              }
            >
              {basis ? '定位送审原句' : '定位整理稿原文'}
            </button>
          )}
          {applied?.revision_id && (
            <button
              className="button small"
              onClick={() =>
                openRevision(applied.revision_id, {
                  blockId: applied.block_id,
                  start: applied.start,
                  end: applied.end,
                })
              }
            >
              定位已采纳的修改
            </button>
          )}
          {pending && (
            <>
              {!structure && (
                <button
                  className="button small"
                  disabled={busy > 0 || stale || !ctx}
                  onClick={() => setReplacement(replacement === null ? suggested : null)}
                >
                  {replacement === null ? '编辑建议' : '还原建议'}
                </button>
              )}
              <button
                className="button small"
                disabled={busy > 0}
                data-review-action="reject"
                onClick={() => void decide(false)}
              >
                拒绝
              </button>
              <button
                className="button small primary"
                disabled={busy > 0 || stale || !ctx || (!structure && proposed === original)}
                data-review-action="accept"
                onClick={() => void decide(true)}
              >
                {replacement === null && separator === null ? '接受修改' : '接受调整后的修改'}
              </button>
            </>
          )}
        </div>
      </div>
      {!!detail?.evidence?.length && (
        <details className="editorial-evidence">
          <summary>查看来源依据（{detail.evidence.length}）</summary>
          {detail.evidence.map((ev: RecordData, i: number) => {
            const source = state.sources.find((s) => s.id === ev.source_id);
            return (
              <div key={i}>
                <strong>{ev.name || (source && nameOf(source)) || shortId(ev.source_id)}</strong>
                <small>
                  {ev.locator?.page && ` · 第 ${ev.locator.page} 页`} · 字符 {ev.start}–{ev.end}
                </small>
                <blockquote>{ev.text}</blockquote>
                {openSource && (
                  <button
                    className="button small"
                    onClick={() =>
                      openSource(ev.source_id, {
                        blockId: ev.block_id,
                        start: ev.start,
                        end: ev.end,
                      })
                    }
                  >
                    定位来源摘录
                  </button>
                )}
                {ev.locator?.page &&
                  /\.pdf$/i.test(ev.name || (source && nameOf(source)) || '') && (
                    <button
                      className="button small"
                      onClick={() => {
                        setImageError(false);
                        setPagePreview(pagePreview === ev.block_id ? '' : ev.block_id);
                      }}
                    >
                      {pagePreview === ev.block_id
                        ? '收起原页'
                        : `查看原件第 ${ev.locator.page} 页`}
                    </button>
                  )}
                {pagePreview === ev.block_id &&
                  (imageError ? (
                    <Issues issues={['未能呈现原页，可在来源页下载原件核对。']} />
                  ) : (
                    <img
                      className="editorial-page-preview"
                      alt={`来源原件第 ${ev.locator.page} 页`}
                      src={`/api/sources/${encodeURIComponent(ev.source_id)}/blocks/${encodeURIComponent(ev.block_id)}/page-preview`}
                      onError={() => setImageError(true)}
                    />
                  ))}
              </div>
            );
          })}
        </details>
      )}
    </article>
  );
}
