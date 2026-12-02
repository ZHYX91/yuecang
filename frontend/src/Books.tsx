import { useVisibleEffect } from './visibility';
import { useRef, useState } from 'react';
import { api, post } from './api';
import { useCollection } from './collections';
import {
  Badge,
  Empty,
  Icon,
  JsonDetails,
  Pager,
  Search,
  SectionHeading,
  shortId,
} from './components';
import { useWorkbench } from './store';
import type { Book } from './types';

export default function Books({
  selected,
  setSelected,
  openWorkspace,
}: {
  selected: string;
  setSelected: (id: string) => void;
  openWorkspace: (bookId: string, revisionId?: string) => void;
}) {
  const { state, run, busy, remember, hasUnsavedEdits } = useWorkbench();
  const [query, setQuery] = useState('');
  const [creating, setCreating] = useState<'book' | 'original' | null>(null);
  const [title, setTitle] = useState('');
  const [author, setAuthor] = useState('');
  const [language, setLanguage] = useState('zh');
  const details = useRef<HTMLElement>(null);
  const createBookButton = useRef<HTMLButtonElement>(null);
  const createOriginalButton = useRef<HTMLButtonElement>(null);
  const [analysis, setAnalysis] = useState<{ bookId: string; result: unknown } | null>(null);
  const [bookError, setBookError] = useState<{ bookId: string; message: string } | null>(null);
  const pagination = useCollection('books', { search: query.trim() }, 18);
  const editionPage = useCollection('editions', { book_id: selected }, 20, !!selected);
  const branchPage = useCollection('branches', { book_id: selected }, 20, !!selected);
  const book = state.books.find((item) => item.id === selected);
  const missingBook = selected && !book ? selected : '';
  useVisibleEffect(() => {
    if (!missingBook) return;
    const controller = new AbortController();
    setBookError(null);
    void api<Book>(`/api/books/${encodeURIComponent(missingBook)}`, { signal: controller.signal })
      .then((value) => {
        if (!controller.signal.aborted) remember('books', [value]);
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setBookError({
            bookId: missingBook,
            message: error instanceof Error ? error.message : '无法读取图书。',
          });
      });
    return () => controller.abort();
  }, [missingBook, remember]);
  const createBook = async (event: React.FormEvent) => {
    event.preventDefault();
    const original = creating === 'original';
    const result = await run(original ? '原创稿已建立。' : '图书已建立，可以开始归属来源。', () =>
      post(original ? '/api/originals' : '/api/books', {
        title: title.trim(),
        author: author.trim(),
        language: language.trim(),
      }),
    );
    if (result) {
      if (result.book) remember('books', [result.book]);
      const bookId = result.book_id || result.id;
      setSelected(bookId);
      if (original) openWorkspace(bookId, result.revision_id);
      else details.current?.focus();
      setCreating(null);
      setTitle('');
      setAuthor('');
      setLanguage('zh');
    }
  };
  return (
    <>
      <SectionHeading
        title="图书与版本"
        description="管理图书与版本，整理已有材料，或新建原创稿开始写作。"
        actions={
          <>
            <button
              ref={createOriginalButton}
              className="button"
              aria-expanded={creating === 'original'}
              disabled={busy > 0 || hasUnsavedEdits}
              onClick={() => setCreating(creating === 'original' ? null : 'original')}
            >
              新建原创稿
            </button>
            <button
              ref={createBookButton}
              className="button primary"
              aria-expanded={creating === 'book'}
              disabled={busy > 0}
              onClick={() => setCreating(creating === 'book' ? null : 'book')}
            >
              <Icon name="plus" />
              建立图书
            </button>
          </>
        }
      />
      {creating && (
        <form className="card inline-form" onSubmit={(event) => void createBook(event)}>
          <label>
            书名
            <input
              autoFocus
              required
              disabled={busy > 0}
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              placeholder="输入准确书名"
            />
          </label>
          <label>
            作者
            <input
              value={author}
              disabled={busy > 0}
              onChange={(event) => setAuthor(event.target.value)}
              placeholder="可留空，后续确认"
            />
          </label>
          <label>
            图书语言
            <input
              value={language}
              required
              disabled={busy > 0}
              onChange={(event) => setLanguage(event.target.value)}
              placeholder="如 zh 或 en"
            />
          </label>
          <button
            className="button primary"
            disabled={
              busy > 0 ||
              !title.trim() ||
              !language.trim() ||
              (creating === 'original' && hasUnsavedEdits)
            }
          >
            {creating === 'original' ? '开始写作' : '建立'}
          </button>
          <button
            type="button"
            className="button"
            disabled={busy > 0}
            onClick={() => {
              const trigger =
                creating === 'original' ? createOriginalButton.current : createBookButton.current;
              setCreating(null);
              trigger?.focus();
            }}
          >
            取消
          </button>
        </form>
      )}
      {pagination.error && <p role="alert">{pagination.error}</p>}
      <div className="book-layout">
        <section>
          <div className="list-toolbar">
            <Search
              value={query}
              onChange={(value) => {
                setQuery(value);
                pagination.setPage(0);
              }}
              placeholder="搜索书名或作者"
            />
            <span className="muted">{pagination.total} 本图书</span>
          </div>
          {pagination.loading && (
            <p role="status" className="field-help">
              正在读取图书…
            </p>
          )}
          <div className="book-grid">
            {pagination.items.map((item, index) => (
              <button
                key={item.id}
                className={`book-card ${selected === item.id ? 'selected' : ''}`}
                aria-pressed={selected === item.id}
                onClick={() => {
                  remember('books', [item]);
                  setSelected(item.id);
                  details.current?.focus();
                }}
              >
                <div className={`book-cover cover-${index % 4}`} aria-hidden="true">
                  <strong>{Array.from(item.title).slice(0, 14).join('')}</strong>
                </div>
                <div className="book-card-info">
                  <h3>{item.title}</h3>
                  <p>{item.author || '作者待确认'}</p>
                  <div>
                    <Badge status={item.default_revision_id ? 'finalized' : 'draft'}>
                      {item.default_revision_id ? '已定版' : '未定版'}
                    </Badge>
                  </div>
                </div>
              </button>
            ))}
          </div>
          {!pagination.loading && !pagination.error && !pagination.items.length && (
            <Empty title={query ? '没有找到图书' : '建立第一本图书'}>
              <p>新建原创稿可以直接写第一段，建立图书可以归集已有来源。</p>
            </Empty>
          )}
          <Pager
            page={pagination.page}
            total={pagination.total}
            size={pagination.size}
            onChange={pagination.setPage}
          />
        </section>
        <aside className="card book-detail" ref={details} tabIndex={-1} aria-label="图书详情">
          {book ? (
            <>
              <h2>{book.title}</h2>
              <p className="muted">{book.author || '作者待确认'}</p>
              <button className="button primary full-width" onClick={() => openWorkspace(book.id)}>
                进入整理台 <Icon name="arrow" />
              </button>
              <div className="detail-section">
                <div className="card-heading">
                  <h3>原有版本</h3>
                  <span className="count">{editionPage.total}</span>
                </div>
                {editionPage.items.length
                  ? editionPage.items.map((edition) => (
                      <div className="edition-row" key={edition.id}>
                        <strong>{edition.label || edition.name || '版本待确认'}</strong>
                        <span>
                          {edition.language || '语言待确认'}
                          {edition.translator ? ` · ${edition.translator} 译` : ''}
                        </span>
                      </div>
                    ))
                  : !editionPage.loading &&
                    !editionPage.error && <p className="muted">暂未区分版本。</p>}
                {editionPage.error && <p role="alert">{editionPage.error}</p>}
                <Pager
                  page={editionPage.page}
                  total={editionPage.total}
                  size={editionPage.size}
                  onChange={editionPage.setPage}
                />
                <EditionForm key={book.id} book={book} />
              </div>
              <div className="detail-section">
                <h3>整理分支</h3>
                {branchPage.items.map((branch) => (
                  <button
                    className="branch-row"
                    key={branch.id}
                    onClick={() => openWorkspace(book.id, branch.head_revision_id)}
                  >
                    <span>{branch.name || '整理稿'}</span>
                    <code>{shortId(branch.head_revision_id)}</code>
                    <Icon name="arrow" size={15} />
                  </button>
                ))}
                {!branchPage.items.length && !branchPage.loading && !branchPage.error && (
                  <p className="muted">选择来源片段后创建整理稿。</p>
                )}
                {branchPage.error && <p role="alert">{branchPage.error}</p>}
                <Pager
                  page={branchPage.page}
                  total={branchPage.total}
                  size={branchPage.size}
                  onChange={branchPage.setPage}
                />
              </div>
              <button
                className="button full-width"
                disabled={busy > 0}
                onClick={async () => {
                  const result = await run('分析请求已处理，结果见下方。', () =>
                    post(`/api/books/${book.id}/analyze`),
                  );
                  if (result) setAnalysis({ bookId: book.id, result });
                }}
              >
                分析来源与版本
              </button>
              {analysis?.bookId === book.id && (
                <JsonDetails title="查看分析结果与待处理关系" value={analysis.result} />
              )}
            </>
          ) : bookError?.bookId === selected ? (
            <p role="alert">{bookError.message}</p>
          ) : selected ? (
            <p className="muted" role="status">
              正在读取图书…
            </p>
          ) : (
            <Empty title="选择一本图书">
              <p>查看版本、整理分支和来源关系。</p>
            </Empty>
          )}
        </aside>
      </div>
    </>
  );
}

function EditionForm({ book }: { book: Book }) {
  const { run, busy } = useWorkbench();
  const [label, setLabel] = useState('');
  const [language, setLanguage] = useState(book.language || 'zh');
  const [translator, setTranslator] = useState('');
  return (
    <form
      className="stack-form small-form"
      onSubmit={async (event) => {
        event.preventDefault();
        const result = await run('版本已添加。', () =>
          post(`/api/books/${encodeURIComponent(book.id)}/editions`, {
            label: label.trim(),
            language: language.trim(),
            translator: translator.trim(),
          }),
        );
        if (result) {
          setLabel('');
          setTranslator('');
        }
      }}
    >
      <label>
        添加版本
        <input
          required
          disabled={busy > 0}
          placeholder="如：第二版 / 初版"
          value={label}
          onChange={(event) => setLabel(event.target.value)}
        />
      </label>
      <div className="form-row">
        <label>
          语言
          <input
            required
            disabled={busy > 0}
            value={language}
            onChange={(event) => setLanguage(event.target.value)}
            placeholder="如 zh 或 en"
          />
        </label>
        <label>
          译者
          <input
            disabled={busy > 0}
            value={translator}
            onChange={(event) => setTranslator(event.target.value)}
            placeholder="可选"
          />
        </label>
      </div>
      <button className="button small" disabled={!label.trim() || !language.trim() || busy > 0}>
        添加版本
      </button>
    </form>
  );
}
