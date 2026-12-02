import { Screen } from './visibility';
import { lazy, useEffect, useRef, useState, type MouseEvent } from 'react';
import { api, post } from './api';
import { Icon } from './components';
import { useWorkbench } from './store';
import {
  spanKey,
  type Book,
  type Page,
  type Revision,
  type RevisionFocus,
  type SelectedSpan,
} from './types';

const Sources = lazy(() => import('./Sources'));
const Books = lazy(() => import('./Books'));
const Workspace = lazy(() => import('./Workspace'));
const Review = lazy(() => import('./Review'));
const Jobs = lazy(() => import('./Jobs'));
const Exports = lazy(() => import('./Exports'));
const Settings = lazy(() => import('./Settings'));

const navigation: { id: Page; name: string; short: string }[] = [
  { id: 'sources', name: '来源与导入', short: '来源' },
  { id: 'books', name: '图书与版本', short: '图书' },
  { id: 'workspace', name: '整理工作台', short: '整理' },
  { id: 'review', name: '校订待办', short: '校订' },
  { id: 'jobs', name: '任务中心', short: '任务' },
  { id: 'exports', name: '整理稿导出', short: '导出' },
  { id: 'settings', name: '项目设置', short: '设置' },
];

const route = (page: Page) => '#/' + page;
const readPage = () =>
  navigation.find((item) => route(item.id) === window.location.hash)?.id ?? 'sources';
const plainClick = (event: MouseEvent<HTMLAnchorElement>) =>
  event.button === 0 && !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey;

export default function App() {
  const {
    state,
    ready,
    loading,
    connected,
    changedProject,
    busy,
    refresh,
    run,
    notify,
    hasUnsavedEdits,
    remember,
  } = useWorkbench();
  const [page, setPage] = useState(readPage);
  const [visited, setVisited] = useState(() => new Set([readPage()]));
  const [sourceId, setSourceId] = useState('');
  const [bookId, setBookId] = useState('');
  const [browseBookId, setBrowseBookId] = useState('');
  const [revisionId, setRevisionId] = useState('');
  const [revisionFocus, setRevisionFocus] = useState<RevisionFocus>();
  const [sourceFocus, setSourceFocus] = useState<RevisionFocus>();
  const [requestId, setRequestId] = useState('');
  const [reviewVisit, setReviewVisit] = useState(0);
  const [selections, setSelections] = useState<SelectedSpan[]>([]);
  const openingRevision = useRef<AbortController | null>(null);
  const main = useRef<HTMLElement>(null);
  const focusOnNavigation = useRef(false);
  useEffect(() => () => openingRevision.current?.abort(), []);
  const activate = (next: Page) => {
    openingRevision.current?.abort();
    focusOnNavigation.current = true;
    setPage(next);
    setVisited((previous) => (previous.has(next) ? previous : new Set(previous).add(next)));
    window.scrollTo({ top: 0 });
  };
  useEffect(() => {
    const onPop = () => activate(readPage());
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);
  const activePage = navigation.find((item) => item.id === page)!;
  useEffect(() => {
    document.title = activePage.name + ' · 阅藏';
    if (focusOnNavigation.current) {
      main.current?.focus({ preventScroll: true });
      focusOnNavigation.current = false;
    }
  }, [activePage]);
  const navigate = (next: Page) => {
    if (next !== page) window.history.pushState(null, '', route(next));
    activate(next);
    if (next === page) {
      main.current?.focus({ preventScroll: true });
      focusOnNavigation.current = false;
    }
  };
  const follow = (event: MouseEvent<HTMLAnchorElement>, next: Page) => {
    if (!plainClick(event)) return;
    event.preventDefault();
    navigate(next);
  };
  const add = (spans: SelectedSpan[]) => {
    setSelections((previous) => {
      const keys = new Set(previous.map(spanKey));
      return [
        ...previous,
        ...spans.filter((span) => {
          const key = spanKey(span);
          if (keys.has(key)) return false;
          keys.add(key);
          return true;
        }),
      ];
    });
  };
  const remove = (key: string) =>
    setSelections((previous) => previous.filter((span) => spanKey(span) !== key));
  const reorder = (index: number, delta: number) =>
    setSelections((previous) => {
      const next = [...previous];
      const target = index + delta;
      if (target < 0 || target >= next.length) return next;
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  const openRevision = async (id: string, focus?: RevisionFocus) => {
    if (hasUnsavedEdits && id !== revisionId) {
      notify('当前整理稿尚有未保存修改，请先保存或放弃修改。');
      navigate('workspace');
      return;
    }
    openingRevision.current?.abort();
    const controller = new AbortController();
    openingRevision.current = controller;
    const init = { signal: controller.signal };
    try {
      const revision =
        state.revisions.find((item) => item.id === id) ??
        (await api<Revision>(`/api/revisions/${encodeURIComponent(id)}?summary=true`, init));
      const book =
        state.books.find((item) => item.id === revision.book_id) ??
        (await api<Book>(`/api/books/${encodeURIComponent(revision.book_id)}`, init));
      if (controller.signal.aborted) return;
      remember('revisions', [revision]);
      remember('books', [book]);
      setBookId(book.id);
      setRevisionId(revision.id);
      setRevisionFocus(focus);
      navigate('workspace');
    } catch (error) {
      if (!controller.signal.aborted)
        notify(error instanceof Error ? error.message : '无法打开整理稿。', 'error');
    }
  };
  const openReviewRequest = (id: string) => {
    setRequestId(id);
    setReviewVisit((n) => n + 1);
    navigate('review');
  };
  const pending = state.state_counts?.proposals?.pending ?? 0;
  const running =
    (state.state_counts?.jobs?.queued ?? 0) + (state.state_counts?.jobs?.running ?? 0);
  return (
    <div className="app-shell">
      <a
        className="skip-link"
        href="#main-content"
        onClick={(event) => {
          event.preventDefault();
          main.current?.focus();
        }}
      >
        跳到主要内容
      </a>
      <aside className="sidebar">
        <a
          className="brand"
          href={route('sources')}
          aria-label="阅藏首页"
          onClick={(event) => follow(event, 'sources')}
        >
          <span className="brand-mark" aria-hidden="true">
            阅
          </span>
          <strong>阅藏</strong>
        </a>
        <nav aria-label="工作台导航">
          {navigation.map((item) => (
            <a
              key={item.id}
              className={`nav-item ${page === item.id ? 'active' : ''}`}
              href={route(item.id)}
              aria-label={item.name}
              aria-current={page === item.id ? 'page' : undefined}
              title={item.name}
              onClick={(event) => follow(event, item.id)}
            >
              <Icon name={item.id} />
              <span className="nav-label">{item.name}</span>
              <span className="nav-label-compact">{item.short}</span>
              {item.id === 'review' && pending > 0 && <b>{pending}</b>}
              {item.id === 'jobs' && running > 0 && <b>{running}</b>}
            </a>
          ))}
        </nav>
        <div className="sidebar-bottom">
          {ready && (
            <small>
              {state.totals?.sources ?? state.sources.length} 份来源 ·{' '}
              {state.totals?.books ?? state.books.length} 本图书
            </small>
          )}
        </div>
      </aside>
      <div className="main-shell">
        <header className="topbar">
          <div className="project-name" title={state.project?.path}>
            {state.project?.name || '阅藏'}
          </div>
          <div className="topbar-actions">
            {busy > 0 && (
              <span className="working-label">
                <span className="spinner" />
                正在处理
              </span>
            )}
            <span className={`connection-indicator ${connected ? 'online' : ''}`} role="status">
              <i aria-hidden="true" />
              {changedProject
                ? '书库已切换'
                : connected
                  ? '已连接'
                  : loading
                    ? '连接中'
                    : '连接中断'}
            </span>
            <button
              className="icon-button"
              aria-label="刷新工作区"
              title="刷新工作区"
              onClick={() => void refresh()}
            >
              <Icon name="refresh" size={17} />
            </button>
          </div>
        </header>
        <main id="main-content" ref={main} tabIndex={-1} className="main-content">
          {changedProject && (
            <div className="project-changed" role="alert">
              <p>本地服务打开了另一个书库。重新加载后可进入新书库。</p>
              <button className="button" onClick={() => window.location.reload()}>
                进入新书库
              </button>
            </div>
          )}
          {connected && state.worker_state === 'stopped' && (
            <div className="worker-stopped">
              <p role="alert">
                <strong>后台任务进程已停止。</strong>
                书库仍可阅读和保存。重新启动后台后，可在任务中心查看恢复情况。
              </p>
              <div className="button-group">
                <button
                  className="button primary"
                  disabled={busy > 0}
                  onClick={() =>
                    void run('已请求重新启动后台。', () => post('/api/worker/restart'))
                  }
                >
                  重新启动后台
                </button>
                {page !== 'jobs' && (
                  <a
                    className="button"
                    href={route('jobs')}
                    onClick={(event) => follow(event, 'jobs')}
                  >
                    查看任务
                  </a>
                )}
              </div>
            </div>
          )}
          {!ready && loading ? (
            <div className="startup-state">
              <span className="spinner" />
              <h2>正在打开阅藏工作台</h2>
              <p>读取本地项目与任务状态…</p>
            </div>
          ) : !ready ? (
            <div className="startup-state">
              <Icon name="sources" size={34} />
              <h2>暂时无法连接本地服务</h2>
              <p>请保持阅藏启动器运行，再重新连接。尚未读取任何项目内容。</p>
              <button className="button primary" onClick={() => void refresh()}>
                重新连接
              </button>
            </div>
          ) : (
            <>
              {visited.has('sources') && (
                <Screen active={page === 'sources'} suspended={changedProject}>
                  <Sources
                    selected={sourceId}
                    focus={sourceFocus}
                    setSelected={(id) => {
                      setSourceFocus(undefined);
                      setSourceId(id);
                    }}
                    selections={selections}
                    add={add}
                    remove={remove}
                    openWorkspace={() => navigate('workspace')}
                  />
                </Screen>
              )}
              {visited.has('books') && (
                <Screen active={page === 'books'} suspended={changedProject}>
                  <Books
                    selected={browseBookId || bookId}
                    setSelected={setBrowseBookId}
                    openWorkspace={(id, revision) => {
                      if (
                        hasUnsavedEdits &&
                        (id !== bookId || (revision && revision !== revisionId))
                      ) {
                        notify('当前整理稿尚有未保存修改，请先保存或放弃修改。');
                        navigate('workspace');
                        return;
                      }
                      if (revision) {
                        void openRevision(revision);
                        return;
                      }
                      setBookId(id);
                      if (id !== bookId) setRevisionId('');
                      navigate('workspace');
                    }}
                  />
                </Screen>
              )}
              {visited.has('workspace') && (
                <Screen active={page === 'workspace'} suspended={changedProject}>
                  <Workspace
                    bookId={bookId}
                    setBookId={setBookId}
                    sourceId={sourceId}
                    revisionId={revisionId}
                    focus={revisionFocus}
                    setRevisionId={(id, focus) => {
                      setRevisionFocus(focus);
                      setRevisionId(id);
                    }}
                    selections={selections}
                    add={add}
                    remove={remove}
                    reorder={reorder}
                    clear={() => setSelections([])}
                    openBooks={() => navigate('books')}
                    onReviewRequest={openReviewRequest}
                  />
                </Screen>
              )}
              {visited.has('review') && (
                <Screen active={page === 'review'} suspended={changedProject}>
                  <Review
                    key={reviewVisit}
                    requestId={requestId}
                    setRequestId={setRequestId}
                    openRevision={openRevision}
                    openSource={(id, focus) => {
                      setSourceFocus(focus);
                      setSourceId(id);
                      navigate('sources');
                    }}
                  />
                </Screen>
              )}
              {visited.has('jobs') && (
                <Screen active={page === 'jobs'} suspended={changedProject}>
                  <Jobs />
                </Screen>
              )}
              {visited.has('exports') && (
                <Screen active={page === 'exports'} suspended={changedProject}>
                  <Exports
                    preferredRevision={revisionId}
                    openRevision={openRevision}
                    openReview={openReviewRequest}
                  />
                </Screen>
              )}
              {visited.has('settings') && (
                <Screen active={page === 'settings'} suspended={changedProject}>
                  <Settings />
                </Screen>
              )}
            </>
          )}
        </main>
      </div>
    </div>
  );
}
