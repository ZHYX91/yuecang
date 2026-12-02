import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { useCollection } from './collections';
import { Empty, Issues, Pager, Search, SectionHeading } from './components';
import { useWorkbench } from './store';
import EditorialProposal from './EditorialProposal';
import ReviewRequestPanel from './ReviewRequestPanel';
import ShortcutPreferences, { useShortcuts } from './ShortcutPreferences';
import { shortcutAction } from './shortcuts';
import type { RevisionFocus } from './types';
import { Screen } from './visibility';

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
  const { state, busy } = useWorkbench();
  const [allRequests, setAllRequests] = useState(false);
  const [filter, setFilter] = useState('pending');
  const [query, setQuery] = useState('');
  const [showRequest, setShowRequest] = useState(!!requestId);
  const requestPanelId = useId();
  useEffect(() => {
    if (requestId) setShowRequest(true);
    setAllRequests(false);
    setFilter('pending');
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
  return (
    <>
      <SectionHeading
        title="校订待办"
        description="查看修改建议及依据。每条采纳的建议都会生成一份修订。"
        actions={
          <button
            className="button"
            aria-expanded={showRequest}
            aria-controls={requestPanelId}
            onClick={() => setShowRequest((visible) => !visible)}
          >
            审阅请求
          </button>
        }
      />
      <Screen active={showRequest}>
        <ReviewRequestPanel
          panelId={requestPanelId}
          requestId={requestId}
          setRequestId={setRequestId}
          openRevision={openRevision}
        />
      </Screen>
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
        <div className="filter-tabs" role="group" aria-label="校订状态筛选">
          {[
            ['pending', '待审阅'],
            ['accepted', '已接受'],
            ['rejected', '已拒绝'],
            ['all', '全部'],
          ].map(([value, label]) => (
            <button
              key={value}
              className={filter === value ? 'active' : ''}
              aria-pressed={filter === value}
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
        aria-busy={pagination.loading}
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
