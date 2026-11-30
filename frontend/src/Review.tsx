import { useVisibleEffect } from './visibility';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api, post } from './api';
import { useCollection } from './collections';
import {
  Badge,
  Empty,
  Issues,
  JsonDetails,
  Pager,
  Search,
  SectionHeading,
  shortId,
} from './components';
import { useWorkbench } from './store';
import EditorialProposal from './EditorialProposal';
import ShortcutPreferences, { useShortcuts } from './ShortcutPreferences';
import { shortcutAction } from './shortcuts';
import type { RecordData, RevisionFocus } from './types';

export default function Review({
  requestId,
  setRequestId,
  openRevision,
  openSource,
}: {
  requestId: string;
  setRequestId: (id: string) => void;
  openRevision: (id: string, focus?: RevisionFocus) => void;
  openSource?: (id: string, focus?: RevisionFocus) => void;
}) {
  const { state, run, busy, notify } = useWorkbench();
  const [request, setRequest] = useState<RecordData | null>(null);
  const [responseText, setResponseText] = useState('');
  const [requestError, setRequestError] = useState('');
  const [allRequests, setAllRequests] = useState(false);
  const [filter, setFilter] = useState('pending');
  const [query, setQuery] = useState('');
  const [showRequest, setShowRequest] = useState(!!requestId);
  const [requestQuery, setRequestQuery] = useState('');
  useEffect(() => {
    if (!requestId) {
      setRequest(null);
      return;
    }
    setRequest(null);
    setResponseText('');
    setRequestError('');
    setShowRequest(true);
    setAllRequests(false);
    setFilter('pending');
  }, [requestId]);
  useVisibleEffect(() => {
    if (!requestId) return;
    const controller = new AbortController();
    void api(`/api/review-requests/${encodeURIComponent(requestId)}`, { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) setRequest(data);
      })
      .catch((error) => {
        if (error.name !== 'AbortError') setRequestError(error.message);
      });
    return () => controller.abort();
  }, [requestId]);
  const pagination = useCollection(
    'proposals',
    {
      request_id: !allRequests && requestId ? requestId : undefined,
      state: filter === 'all' ? undefined : filter,
      search: query.trim(),
    },
    12,
  );
  const list = useRef<HTMLDivElement>(null);
  const shortcuts = useShortcuts('review');
  const keys = shortcuts.prefs.enabled ? shortcuts.prefs.keys : {};
  const reviewScope = JSON.stringify([requestId, allRequests, filter, query]);
  const keyboardPage = useRef<{ page: number; scope: string; backwards: boolean } | null>(null);
  useLayoutEffect(() => {
    const visit = keyboardPage.current;
    if (!visit || pagination.loading) return;
    keyboardPage.current = null;
    if (
      !list.current ||
      document.activeElement !== list.current ||
      reviewScope !== visit.scope ||
      pagination.page !== visit.page ||
      pagination.error
    )
      return;
    const cards = list.current.querySelectorAll<HTMLElement>('.proposal-card');
    cards[visit.backwards ? cards.length - 1 : 0]?.focus();
  }, [pagination.loading, pagination.page, pagination.items, pagination.error, reviewScope]);
  const decidedCard = useRef<{ element: HTMLElement; index: number } | null>(null);
  useLayoutEffect(() => {
    const decided = decidedCard.current;
    if (!decided || !list.current || pagination.loading) return;
    if (decided.element.isConnected && decided.element.dataset.pending === 'true') return;
    decidedCard.current = null;
    const active = document.activeElement;
    if (active !== document.body && active !== decided.element) return;
    const remaining = list.current.querySelectorAll<HTMLElement>(
      '.proposal-card[data-pending="true"]',
    );
    const next = remaining[Math.min(decided.index, remaining.length - 1)];
    (next || list.current).focus();
  }, [pagination.items, pagination.loading]);
  const requests = useCollection(
    'review_requests',
    { search: requestQuery.trim() },
    15,
    showRequest,
  );
  const submitResponse = async () => {
    let response: unknown;
    try {
      response = JSON.parse(responseText);
    } catch {
      notify('响应不是有效的 JSON，请检查引号、逗号和括号。', 'error');
      return;
    }
    const result = await run('响应已校验并转为校订提案。', () =>
      post(`/api/review-requests/${requestId}/response`, { response }),
    );
    if (result) {
      setResponseText('');
      setRequest((previous) =>
        previous?.id === requestId ? { ...previous, status: 'completed' } : previous,
      );
    }
  };
  const downloadRequest = () => {
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(request, null, 2)], { type: 'application/json' }),
    );
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = `yuecang-review-${shortId(requestId)}.json`;
    anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return (
    <>
      <SectionHeading
        eyebrow="REVIEW DESK"
        title="每一次校订，都看得清楚"
        description="查看原文、建议和依据。接受建议会生成新修订，原始文本始终保留。"
        actions={
          <button className="button" onClick={() => setShowRequest(!showRequest)}>
            {showRequest ? '收起审阅请求' : '离线审阅请求'}
          </button>
        }
      />
      {showRequest && (
        <section className="card offline-review">
          <div className="card-heading">
            <h2>离线审阅</h2>
            {request && (
              <button className="button small" onClick={downloadRequest}>
                下载请求 JSON
              </button>
            )}
          </div>
          <p className="muted">
            在整理稿中创建离线审阅请求，将模型或人工处理结果导入这里。所有范围与证据都会再次校验。
          </p>
          <Search
            value={requestQuery}
            onChange={(value) => {
              setRequestQuery(value);
              requests.setPage(0);
            }}
            placeholder="搜索审阅请求或修订编号"
          />
          <label>
            审阅请求
            <select
              aria-label="审阅请求"
              disabled={busy > 0}
              value={requestId}
              onChange={(event) => setRequestId(event.target.value)}
            >
              <option value="">选择审阅请求</option>
              {requests.items.map((item) => (
                <option key={item.id} value={item.id}>
                  {state.revisions.find((r) => r.id === item.revision_id)?.metadata?.title ||
                    '整理稿'}
                  {' · '}
                  {shortId(item.revision_id)} / {shortId(item.id)} ·{' '}
                  {(
                    {
                      ready: '待处理',
                      completed: '已完成',
                      sending: '发送中',
                      needs_attention: '需要关注',
                    } as RecordData
                  )[item.status] ||
                    item.status ||
                    '待处理'}
                </option>
              ))}
              {requestId && !requests.items.some((item) => item.id === requestId) && (
                <option value={requestId}>{shortId(requestId)}</option>
              )}
            </select>
          </label>
          <Pager
            page={requests.page}
            total={requests.total}
            size={requests.size}
            onChange={requests.setPage}
          />
          <Issues issues={[requests.error, requestError].filter(Boolean)} />
          {request && (
            <>
              <div className="inline-banner warm review-batch">
                <div>
                  <strong>
                    共 {request.payload?.batch?.count || 1} 片 · 当前第{' '}
                    {request.payload?.batch?.index || 1} 片
                  </strong>
                  <p>
                    每片分别下载并导入结果。完成本片不代表全书完成；请在上方切换其他待处理请求。
                  </p>
                </div>
                <Badge
                  status={requests.items.find((r) => r.id === requestId)?.status || request.status}
                />
              </div>
              <details className="provenance-details">
                <summary>本片范围（原始块的 Unicode 码点）</summary>
                {(request.payload?.blocks || []).map((block: RecordData) => (
                  <p key={`${block.id}:${block.start || 0}`}>
                    块 {shortId(block.id)}：{block.start || 0}–
                    {block.end ?? Array.from(block.text || '').length}
                    {' / '}
                    {block.block_length ?? Array.from(block.text || '').length} 字符
                  </p>
                ))}
              </details>
              <JsonDetails title="查看请求文本与允许引用的证据" value={request} />
              <label>
                导入结构化响应
                <textarea
                  aria-label="导入结构化响应"
                  className="code-input"
                  rows={8}
                  value={responseText}
                  onChange={(event) => setResponseText(event.target.value)}
                  placeholder={
                    '{"corrections": [{"block_id": "请求中的块 ID", "start": 0, "end": 1, "old_text": "原字", "new_text": "新字", "reason": "原因", "evidence": []}]}'
                  }
                />
              </label>
              <p className="field-help">
                corrections 包含 block_id、start/end（Unicode 码点范围）、old_text、new_text、reason
                和
                evidence。坐标从原始块开始计数，不能从分片重新归零，也不能越片；证据只能引用本请求提供的来源区间。
              </p>
              <div className="button-group">
                <button
                  className="button primary"
                  disabled={busy > 0 || !responseText.trim()}
                  onClick={() => void submitResponse()}
                >
                  校验并导入提案
                </button>
                <label className="button file-button">
                  从 JSON 文件读取
                  <input
                    type="file"
                    accept=".json,application/json"
                    onChange={async (event) => {
                      const file = event.target.files?.[0];
                      if (file) setResponseText(await file.text());
                      event.target.value = '';
                    }}
                  />
                </label>
              </div>
            </>
          )}
        </section>
      )}
      <div className="list-toolbar">
        <Search
          value={query}
          onChange={(value) => {
            setQuery(value);
            pagination.setPage(0);
          }}
          placeholder="搜索修订或校订编号"
        />
        {requestId && (
          <label>
            提案范围
            <select
              value={allRequests ? 'all' : 'request'}
              onChange={(e) => setAllRequests(e.target.value === 'all')}
            >
              <option value="request">仅此请求</option>
              <option value="all">全部请求</option>
            </select>
          </label>
        )}
        <div className="filter-tabs">
          {[
            ['pending', '待审阅'],
            ['accepted', '已接受'],
            ['rejected', '已拒绝'],
            ['all', '全部'],
          ].map(([value, label]) => (
            <button
              key={value}
              className={filter === value ? 'active' : ''}
              onClick={() => {
                setFilter(value);
                pagination.setPage(0);
              }}
            >
              {label}
              {value === 'pending' && (!requestId || allRequests) && (
                <span>{state.state_counts?.proposals?.pending ?? 0}</span>
              )}
            </button>
          ))}
        </div>
        <span className="muted">{pagination.total} 条校订</span>
      </div>
      <Issues issues={pagination.error ? [pagination.error] : []} />
      <ShortcutPreferences {...shortcuts} />
      <div
        ref={list}
        className="proposal-list"
        role="list"
        aria-label="校订建议列表"
        aria-keyshortcuts={
          [keys.nextProposal, keys.previousProposal].filter(Boolean).join(' ').toUpperCase() ||
          undefined
        }
        tabIndex={0}
        onKeyDown={(event) => {
          const target = event.target;
          if (
            !(target instanceof HTMLElement) ||
            (target !== event.currentTarget && !target.matches('.proposal-card'))
          )
            return;
          const command = shortcutAction(shortcuts.prefs, event.nativeEvent);
          if (!command || pagination.loading || pagination.error || busy) return;
          const cards = Array.from(
            event.currentTarget.querySelectorAll<HTMLElement>('.proposal-card'),
          );
          if (!cards.length) return;
          const current = cards.indexOf(target);
          if (command === 'nextProposal' || command === 'previousProposal') {
            const backwards = command === 'previousProposal';
            const next =
              current < 0 ? (backwards ? cards.length - 1 : 0) : current + (backwards ? -1 : 1);
            const pages = Math.ceil(pagination.total / pagination.size);
            event.preventDefault();
            if (pages > 1 && (next < 0 || next >= cards.length)) {
              const page = (pagination.page + (backwards ? -1 : 1) + pages) % pages;
              keyboardPage.current = { page, backwards, scope: reviewScope };
              event.currentTarget.focus({ preventScroll: true });
              pagination.setPage(page);
            } else {
              cards[(next + cards.length) % cards.length].focus();
            }
          } else if (
            (command === 'accept' || command === 'reject') &&
            current >= 0 &&
            cards[current].dataset.pending === 'true'
          ) {
            const action = cards[current].querySelector<HTMLButtonElement>(
              `[data-review-action="${command}"]`,
            );
            if (action && !action.disabled) {
              event.preventDefault();
              decidedCard.current = {
                element: cards[current],
                index: cards.slice(0, current).filter((card) => card.dataset.pending === 'true')
                  .length,
              };
              action.click();
            }
          }
        }}
      >
        {pagination.items.map((proposal) => {
          const revisionId = proposal.revision_id || proposal.base_revision_id;
          const revision = state.revisions.find((item) => item.id === revisionId);
          const book = state.books.find(
            (item) => item.id === (proposal.book_id || revision?.book_id),
          );
          return (
            <EditorialProposal
              key={proposal.id}
              proposal={proposal}
              decisionKeys={
                [keys.accept, keys.reject].filter(Boolean).join(' ').toUpperCase() || undefined
              }
              bookTitle={book?.title}
              openRevision={openRevision}
              openSource={openSource}
            />
          );
        })}
      </div>
      {!pagination.loading && !pagination.error && !pagination.items.length && (
        <Empty
          title={filter === 'pending' && !query.trim() ? '没有待审阅的校订' : '没有符合条件的记录'}
          icon="review"
        >
          <p>打开整理稿，创建AI或离线审阅请求，建议会出现在这里。</p>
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
