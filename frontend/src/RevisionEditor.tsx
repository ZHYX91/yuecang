import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, post } from './api';
import { Badge, Empty, Issues, Pager, Search, date, shortId } from './components';
import { manuscriptPageSize, useRevisionPage } from './revisionPages';
import { useVisibleEffect } from './visibility';
import { useCollection } from './collections';
import { useWorkbench } from './store';
import {
  characterLength,
  textOf,
  payloadSpan,
  spanKey,
  type RecordData,
  type Revision,
  type RevisionFocus,
  type SelectedSpan,
} from './types';
import EditorialRecords from './EditorialRecords';
import BlockActions from './BlockActions';
import SourceWitness, { ReadingNavigation } from './SourceWitness';
import RevisionTools, { rememberReading, savedReading } from './RevisionTools';
import {
  focusText,
  frozenOffset,
  reviewModes,
  textareaEdit,
  changedRange,
  type ReviewMode,
} from './editorial';
import './editorial.css';
import { WritingSuggestion, WritingToggle, configuredModel, modelDestination, useWritingSuggestions, type ModelTarget, type Suggestion } from './WritingAssistant';
import RevisionAdvanced from './RevisionAdvanced';
import RevisionHistory from './RevisionHistory';
import RevisionTimeline from './RevisionTimeline';
import { BlockChanges, Provenance } from './RevisionBlockDetails';
import DraftRecovery from './DraftRecovery';
import { useManuscriptDraft } from './manuscriptDraft';

export default function RevisionEditor({
  revisionId,
  selectRevision,
  onReviewRequest,
  focus,
  selections = [],
}: {
  revisionId: string;
  selectRevision: (id: string, focus?: RevisionFocus) => void;
  focus?: RevisionFocus | null;
  selections?: SelectedSpan[];
  onReviewRequest: (id: string) => void;
}) {
  const { state, run, busy, notify, remember, setHasUnsavedEdits } = useWorkbench();
  const [provider, setProvider] = useState<'offline' | 'http'>('offline');
  const [reviewTarget, setReviewTarget] = useState<ModelTarget | null>(null);
  const [instruction, setInstruction] = useState(
    '检查错字、OCR 错误和标点。保留原意，不补写缺失内容。',
  );
  const [mode, setMode] = useState<ReviewMode>('proofread');
  const [scope, setScope] = useState<'all' | 'selected' | 'blocks' | 'chapter' | 'remaining'>(
    'all',
  );
  const [remaining, setRemaining] = useState<{ block_id: string; start: number; end: number }[]>(
    [],
  );
  const [chapter, setChapter] = useState({ id: '', title: '' });
  const [checked, setChecked] = useState<{ id: string; number: number; length: number }[]>([]);
  const checkedIds = useMemo(() => checked.map(b => b.id), [checked]);
  const [suggestionDraft, setSuggestionDraft] = useState<{ item: Suggestion; text: string } | null>(null);
  const [writingConsent, setWritingConsent] = useState<{ modelKey: string; branch: string } | null>(null);
  const appended = useRef<{ revision: string; index: number } | null>(null);
  const saving = useRef(false);
  const [emptySource, setEmptySource] = useState('');
  const emptySelection = selections.find((s) => spanKey(s) === emptySource);
  const [range, setRange] = useState<RevisionFocus | null>(null);
  const [jump, setJump] = useState<(RevisionFocus & { reading?: boolean; index?: number }) | null>(null);
  const [compareSource, setCompareSource] = useState(false);
  const [readingId, setReadingId] = useState('');
  const fields = useRef<Record<string, HTMLTextAreaElement | null>>({});
  const composer = useRef<HTMLTextAreaElement>(null);
  const timelineTrigger = useRef<HTMLElement | null>(null);
  const reviewForm = useRef<HTMLDivElement>(null);
  const [showReview, setShowReview] = useState(false);
  const [showTimeline, setShowTimeline] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [branchChoice, setBranchChoice] = useState<{ id: string; revisionId: string } | null>(null);
  const [branchQuery, setBranchQuery] = useState('');
  const [historyQuery, setHistoryQuery] = useState('');
  const [branchDetail, setBranchDetail] = useState<{
    id: string;
    row?: RecordData;
    error?: string;
  } | null>(null);
  const [advancedDirty, setAdvancedDirty] = useState(false);
  const rememberRevision = useCallback((rows: Revision[]) => remember('revisions', rows), [remember]);
  const { data, loading, error, missing, locate, setPage } = useRevisionPage(revisionId, reloadKey, rememberRevision);
  const revision = data?.revision;
  const blocks = data?.blocks || [];
  const total = data?.total || 0;
  const offset = data?.offset || 0;
  const page = Math.floor(offset / manuscriptPageSize);
  const blockAt = (index: number) => blocks[index - offset] || data?.neighbors[index];
  useEffect(() => {
    setEmptySource('');
    setRemaining([]);
    setChecked([]);
    setRange(null);
    setScope('all');
    setChapter({ id: '', title: '' });
    setShowReview(false);
    setJump(null);
  }, [revisionId]);
  const bookId = revision?.book_id;
  const branches = useCollection(
    'branches',
    { book_id: bookId, search: branchQuery.trim() },
    20,
    !!bookId,
  );
  const history = useCollection(
    'revisions',
    { book_id: bookId, search: historyQuery.trim() },
    20,
    !!bookId,
  );
  const branchId = branchChoice?.revisionId === revisionId ? branchChoice.id : revision?.branch_id;
  const pageBranch = branchId
    ? branches.items.find((item) => item.id === branchId)
    : branches.items.find((item) => item.head_revision_id === revisionId) ||
      (!branchQuery.trim() && branches.total === 1 ? branches.items[0] : undefined);
  const recentBranch = branchId && state.branches.find((row) => row.id === branchId && row.book_id === bookId);
  const missingBranch = branchId && !pageBranch && !recentBranch ? branchId : '';
  useVisibleEffect(() => {
    if (!missingBranch) return;
    const controller = new AbortController();
    void api(`/api/branches/${encodeURIComponent(missingBranch)}`, { signal: controller.signal })
      .then((row) => {
        if (!controller.signal.aborted) setBranchDetail({ id: missingBranch, row });
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setBranchDetail({
            id: missingBranch,
            error: error instanceof Error ? error.message : '无法读取整理分支。',
          });
      });
    return () => controller.abort();
  }, [missingBranch, state.versions.branches]);
  const detail = branchDetail?.id === branchId ? branchDetail : null;
  const branch = recentBranch || pageBranch || (detail?.row?.book_id === bookId ? detail?.row : undefined);
  const bookBranches = branch && !pageBranch ? [branch, ...branches.items] : branches.items;
  const selectHistory = (id: string, target?: RevisionFocus) => {
    if (branch) setBranchChoice({ id: branch.id, revisionId: id });
    selectRevision(id, target);
  };
  const isHead = !!branch && branch.head_revision_id === revisionId;
  const projectKey: string | undefined = state.project?.key;
  const draft = useManuscriptDraft(projectKey, branch?.id, revisionId);
  const { edits, append: emptyText } = draft;
  const config = state.settings.ai || {};
  const modelTarget = configuredModel(config);
  const modelKey = JSON.stringify([projectKey, modelTarget]);
  const writingEnabled = !!modelTarget && !!branch && writingConsent?.modelKey === modelKey &&
    writingConsent.branch === branch.id;
  useEffect(() => {
    setWritingConsent(consent => consent?.modelKey === modelKey ? consent : null);
  }, [modelKey]);
  const polishOption = writingEnabled ? { auto_polish: modelTarget } : {};
  const reviewTargetChanged = provider === 'http' && !!modelTarget &&
    (modelTarget.endpoint !== reviewTarget?.endpoint || modelTarget.model !== reviewTarget?.model);
  const reviewTargetReady = provider === 'offline' || (!!reviewTarget && !!modelTarget && !reviewTargetChanged);
  const reading = blocks.find(b => b.id === readingId) || blocks[0];
  const suggestionBlocks = compareSource ? reading?.id || '' : blocks.map(block => block.id).join(',');
  const suggestions = useWritingSuggestions(revisionId, isHead ? branch!.id : '', suggestionBlocks);
  const readingIndex = reading ? offset + blocks.indexOf(reading) : -1;
  const sourceRange = reading && edits[reading.id] === undefined && range?.blockId === reading.id
    && (range.end ?? 0) > (range.start ?? 0) ? range : undefined;
  const navigate = (index: number) => {
    if (index >= 0 && index < total) {
      setRange(null);
      setJump({ blockId: '', index, reading: true });
    }
  };
  const previousChapter = reading?.previous_chapter ?? -1;
  const nextChapter = reading?.next_chapter ?? -1;
  const restored = useRef('');
  useEffect(() => {
    if (!revision || !branch?.id) return;
    const key = JSON.stringify([projectKey, branch.id, revision.id]);
    if (restored.current === key) return;
    restored.current = key;
    if (focus) return;
    const target = appended.current;
    if (target?.revision === revision.id) {
      appended.current = null;
      setJump({ blockId: '', index: target.index, reading: true });
      return;
    }
    const blockId = savedReading(projectKey, branch.id);
    if (blockId) setJump({ blockId });
  }, [revision, projectKey, branch?.id, focus]);
  useEffect(() => {
    if (focus && revision?.id) setJump(focus);
  }, [focus, revision?.id]);
  useEffect(() => {
    if (!jump || !data) return;
    const block = jump.index !== undefined ? data.blocks[jump.index - data.offset]
      : data.blocks.find(b => b.id === jump.blockId);
    if (!block) {
      if (missing && !loading) {
        setJump(null);
        setPage(Math.floor(data.offset / manuscriptPageSize));
      } else if (jump.index !== undefined) {
        setPage(Math.floor(jump.index / manuscriptPageSize));
      } else {
        locate(jump.blockId);
      }
      return;
    }
    setReadingId(block.id);
    const field = fields.current[block.id];
    if (!field) return; // The compared block may still be mounting after a page jump.
    if (jump.reading) {
      const article = field.closest('article');
      article?.focus({ preventScroll: true });
      article?.scrollIntoView({ block: 'center' });
      rememberReading(projectKey, branch?.id, block.id);
    } else {
      const edited = edits[block.id] !== undefined;
      focusText(field, edited ? field.value : textOf(block), edited ? { blockId: block.id } : jump);
      // A programmatic selection across editor pages need not fire React's onSelect.
      setRange(edited || jump.start === undefined ? null : { blockId: jump.blockId, start: jump.start, end: jump.end ?? jump.start });
    }
    setJump(null);
  }, [jump, data, readingId, projectKey, branch?.id, missing, loading, setPage, locate, edits]);
  const beginReview = (next: typeof scope) => {
    setScope(next);
    setReviewTarget(provider === 'http' ? modelTarget : null);
    setShowReview(true);
    requestAnimationFrame(() => reviewForm.current?.scrollIntoView({ block: 'center' }));
  };
  const selectionValid = !!range && (range.end ?? 0) > (range.start ?? 0);
  const scopeValid =
    scope === 'all' ||
    (scope === 'remaining' && remaining.length > 0) ||
    (scope === 'chapter' && !!chapter.id) ||
    (scope === 'selected' && selectionValid) ||
    (scope === 'blocks' && checked.length > 0);
  const textDirty = Object.keys(edits).length;
  const dirty = textDirty + Number(!!emptyText) + Number(!!suggestionDraft);
  const visibleDraft = suggestionDraft && suggestions.items.some(item => item.id === suggestionDraft.item.id
    && (!compareSource || item.block_id === reading?.id));
  const editSuggestion = (item: Suggestion, text: string | null) => {
    setSuggestionDraft(previous => {
      if (text !== null) return { item, text };
      return previous?.item.id === item.id ? null : previous;
    });
  };
  useEffect(() => {
    setHasUnsavedEdits(dirty > 0 || advancedDirty);
    return () => setHasUnsavedEdits(false);
  }, [dirty, advancedDirty, setHasUnsavedEdits]);
  useEffect(() => {
    if (!dirty && !advancedDirty) return;
    const handler = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', handler);
    return () => window.removeEventListener('beforeunload', handler);
  }, [dirty, advancedDirty]);
  const reportPolish = (result: RecordData) => {
    const status = result.auto_polish?.status;
    if (status === 'queued') notify('已保存，后台正在准备润色。你可以继续写作。');
    if (status === 'provider_changed') {
      setWritingConsent(null);
      notify('已保存。模型设置已变更，请确认服务后重新开启润色。');
    }
    if (status === 'no_paragraphs') notify('已保存。本次修改没有可润色的普通正文段落。');
  };
  const save = async () => {
    if (!revision || !branch || !isHead || saving.current || busy > 0 || !dirty || suggestionDraft || advancedDirty) return;
    if (emptyText && !textDirty) {
      await applyStructure({ type: 'insert_block', before_block_id: null, text: emptyText });
      return;
    }
    const operations = Object.entries(edits).map(([id, edit]) => ({
      block_id: id, ...changedRange(edit.original, edit.text),
    }));
    saving.current = true;
    try {
      const result = await run('修改已保存为新修订，原有版本仍可查看。', () =>
        post(`/api/branches/${branch.id}/edits?compact=true`, { expected_revision_id: revisionId, operations, ...polishOption }),
      );
      if (result) {
        reportPolish(result);
        if (!draft.markSaved()) return;
        const next = result.revision_id || result.revision?.id || result.id;
        if (next) selectHistory(next);
        else setReloadKey((value) => value + 1);
      }
    } finally {
      saving.current = false;
    }
  };
  const applyStructure = async (operation: RecordData) => {
    const addingDraft = !!emptyText && operation.type === 'insert_block' && operation.before_block_id === null && operation.text === emptyText;
    if (!isHead || !branch || saving.current || busy > 0 || suggestionDraft || textDirty || (emptyText && !addingDraft) || advancedDirty) return false;
    saving.current = true;
    try {
      const result = await run('块结构已保存为新修订。', () =>
        post(`/api/branches/${branch.id}/structure?compact=true`, { expected_revision_id: revisionId, operation, ...(operation.type === 'insert_block' && polishOption) }),
      );
      if (result?.revision_id) {
        reportPolish(result);
        if (addingDraft) {
          if (!draft.markSaved()) return true;
          appended.current = { revision: result.revision_id, index: total };
        }
        selectHistory(result.revision_id);
      }
      return !!result;
    } finally {
      saving.current = false;
    }
  };
  const restoreRevision = async (id: string, expectedHead: string) => {
    if (!branch || !expectedHead || expectedHead !== branch.head_revision_id ||
        !!dirty || advancedDirty || busy > 0) return false;
    const result = await run('已将所选版本设为当前稿。', () =>
      post(`/api/branches/${branch.id}/select`, {
        expected_revision_id: expectedHead,
        revision_id: id,
      }),
    );
    if (!result) return false;
    if (id === revisionId) setReloadKey(value => value + 1);
    else selectHistory(id);
    return true;
  };
  const requestReview = async () => {
    if (!scopeValid || !isHead || dirty || advancedDirty || !reviewTargetReady || busy > 0) return;
    let reviewRanges = scope === 'remaining' ? remaining : undefined;
    if (scope === 'selected' && range)
      reviewRanges = [{ block_id: range.blockId, start: range.start!, end: range.end! }];
    if (scope === 'blocks')
      reviewRanges = [...checked].sort((a, b) => a.number - b.number)
        .map(b => ({ block_id: b.id, start: 0, end: b.length }));
    const result = await run(
      provider === 'offline' ? '离线审阅请求已准备。' : '模型审阅任务已提交。',
      () =>
        post(`/api/revisions/${revisionId}/review`, {
          provider,
          instruction,
          mode,
          ranges: reviewRanges,
          chapter_id: scope === 'chapter' ? chapter.id : undefined,
          branch_id: branch?.id,
          ...(provider === 'http' && { expected_provider: reviewTarget }),
        }),
    );
    if (result) {
      if (result.batch_count > 1)
        notify(`已准备 ${result.batch_count} 个审阅分片，请逐片处理；单次预算按每片分别计算。`);
      setShowReview(false);
      onReviewRequest(
        result.request_id || result.review_request_id || result.request?.id || result.id || '',
      );
    }
  };
  const loadError = error && <div className="inline-banner warm" role="alert">
    <Issues issues={[error]} />
    <button className="button small" onClick={() => setReloadKey(value => value + 1)}>重试加载内容</button>
  </div>;
  if (!revisionId)
    return (
      <Empty title="尚未打开整理稿">
        <p>从来源生成整理稿，或在上方选择已有修订。</p>
      </Empty>
    );
  if (loading && !revision)
    return (
      <div className="loading-inline">
        <span className="spinner" />
        正在打开整理稿…
      </div>
    );
  if (!revision) return loadError || null;
  return (
    <div className="revision-editor" onKeyDown={event => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey ||
          event.key.toLowerCase() !== 's' || event.defaultPrevented || event.nativeEvent.isComposing ||
          event.nativeEvent.keyCode === 229 || showTimeline) return;
      event.preventDefault();
      if (!event.repeat) void save();
    }}>
      <div className="editor-heading">
        <div>
          <div className="eyebrow">
            {branch?.name || '整理稿'} · 修订 {shortId(revision.id)}
          </div>
          <h2>
            {revision.metadata?.title ||
              state.books.find((book) => book.id === revision.book_id)?.title ||
              '未命名整理稿'}
          </h2>
          <p className="muted">
            {revision.metadata?.author || '作者待确认'} · {total} 个内容块 ·{' '}
            {date(revision.created_at ?? revision.created)}
          </p>
        </div>
        <Badge status={revision.status || 'draft'} />
      </div>
      <details className="source-tools">
        <summary>搜索与翻页 · 整理分支和修订</summary>
        <div className="option-grid">
          <div>
            <Search
              value={branchQuery}
              onChange={(value) => {
                setBranchQuery(value);
                branches.setPage(0);
              }}
              placeholder="搜索分支名称"
            />
            <Pager
              page={branches.page}
              total={branches.total}
              size={branches.size}
              onChange={branches.setPage}
            />
          </div>
          <div>
            <Search
              value={historyQuery}
              onChange={(value) => {
                setHistoryQuery(value);
                history.setPage(0);
              }}
              placeholder="按题名或编号搜索本书修订"
            />
            <Pager
              page={history.page}
              total={history.total}
              size={history.size}
              onChange={history.setPage}
            />
          </div>
        </div>
      </details>
      <Issues issues={[branches.error, history.error, detail?.error].filter(Boolean)} />
      {loadError}
      <div className="editor-toolbar">
        <label>
          整理分支
          <select
            aria-label="整理分支"
            disabled={dirty > 0 || advancedDirty}
            value={branch?.id || ''}
            onChange={(event) => {
              const next = bookBranches.find((item) => item.id === event.target.value);
              if (!next) return;
              const id = isHead && next.head_revision_id ? next.head_revision_id : revisionId;
              setBranchChoice({ id: next.id, revisionId: id });
              if (id !== revisionId) selectRevision(id);
            }}
          >
            <option value="">选择目标分支</option>
            {bookBranches.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name || shortId(item.id)}
              </option>
            ))}
          </select>
        </label>
        <label>
          查看修订
          <select
            aria-label="查看修订"
            value={revisionId}
            disabled={dirty > 0 || advancedDirty}
            onChange={(event) => selectHistory(event.target.value)}
          >
            {history.items.map((item) => (
              <option key={item.id} value={item.id}>
                {shortId(item.id)} ·{' '}
                {['final', 'finalized'].includes(item.status) ? '已定版' : '草稿'}{' '}
                {branch?.head_revision_id === item.id ? '· 当前' : ''}
              </option>
            ))}
            {!history.items.some((item) => item.id === revisionId) && (
              <option value={revisionId}>{shortId(revisionId)}</option>
            )}
          </select>
        </label>
        <div className="button-group">
          <button type="button" className="button" aria-haspopup="dialog" disabled={!branch}
            onClick={event => {
              timelineTrigger.current = event.currentTarget;
              setShowTimeline(true);
            }}>修订时间线</button>
          <button
            className="button"
            disabled={busy > 0 || dirty > 0 || advancedDirty || !isHead}
            onClick={() =>
              showReview
                ? setShowReview(false)
                : beginReview(checked.length ? 'blocks' : selectionValid ? 'selected' : 'all')
            }
          >
            AI 校订
          </button>
          <button
            className="button"
            disabled={busy > 0 || dirty > 0 || advancedDirty}
            onClick={async () => {
              const result = await run('整理稿已定版。', () =>
                post(`/api/revisions/${revisionId}/finalize`),
              );
              if (result) setReloadKey((value) => value + 1);
            }}
          >
            定版
          </button>
          <button
            className="button primary"
            aria-keyshortcuts="Control+S Meta+S"
            disabled={!dirty || !!suggestionDraft || busy > 0 || !isHead || advancedDirty}
            onClick={() => void save()}
          >
            保存修改{dirty ? `（${dirty}）` : ''}
          </button>
        </div>
      </div>
      {isHead && <div className="writing-status" data-dirty={dirty > 0 || advancedDirty}>
        <span role="status">{dirty || advancedDirty ? '有未保存的修改' : '当前稿已保存'}</span>
        {total > 0 && revision.metadata?.writing_mode === 'original' && !textDirty && !suggestionDraft && !advancedDirty &&
          <button type="button" className="text-button" disabled={busy > 0}
            onClick={() => composer.current?.focus()}>继续写作</button>}
      </div>}
      {branch && showTimeline && <RevisionTimeline key={branch.id} branch={branch} viewing={revisionId}
        dirty={dirty > 0 || advancedDirty} onNavigate={selectHistory} onRestore={restoreRevision}
        onClose={() => {
          setShowTimeline(false);
          timelineTrigger.current?.focus({ preventScroll: true });
        }} />}
      <Issues issues={draft.problem ? [draft.problem] : []} />
      {isHead && !dirty && !advancedDirty && <DraftRecovery entries={draft.offers} revision={revisionId}
        busy={busy > 0} discard={draft.discard} restore={entry => {
          if (!draft.recover(entry)) return;
          const first = Object.entries(entry.draft.edits).sort((a, b) => a[1].number - b[1].number)[0];
          if (first) setJump({ blockId: first[0] });
          else composer.current?.focus();
          notify('已恢复本地草稿。');
        }} />}
      {isHead && <WritingToggle config={config} enabled={writingEnabled}
        toggle={on => setWritingConsent(on && branch ? { modelKey, branch: branch.id } : null)} />}
      {!isHead && (
        <div className="inline-banner">
          <span>
            {dirty || advancedDirty
              ? '当前稿已在别处更新。未保存的内容仍在本页。'
              : branch ? '正在查看历史修订，内容为只读。' : '请选择整理分支，查看当前稿或恢复此修订。'}
          </span>
          <button
            className="button small"
            disabled={!branch || !!dirty || advancedDirty}
            onClick={() => branch && selectHistory(branch.head_revision_id)}
          >
            查看当前稿
          </button>
          {branch && !!(textDirty || emptyText) && !suggestionDraft && !advancedDirty && (
            <button className="button small" disabled={busy > 0} onClick={() => {
              if (!draft.keep()) return;
              selectHistory(branch.head_revision_id);
              notify('未保存正文已保留在本地草稿中。');
            }}>保留草稿，打开新稿</button>
          )}
          <button type="button" className="button small" aria-haspopup="dialog"
            disabled={busy > 0 || !branch || !!dirty || advancedDirty}
            onClick={event => {
              timelineTrigger.current = event.currentTarget;
              setShowTimeline(true);
            }}>在时间线中恢复</button>
        </div>
      )}
      {dirty > 0 && (
        <div className="inline-banner warm">
          <span>{suggestionDraft ? '建议调整尚未保存，请在该建议上采纳或取消调整。' : `${dirty} 处修改尚未保存。保存前，修订切换和AI校订暂不可用。`}</span>
          <button
            className="text-button"
            disabled={busy > 0}
            onClick={() => {
              draft.clear();
              setSuggestionDraft(null);
              notify('已放弃本次未保存修改。');
            }}
          >
            放弃本次修改
          </button>
        </div>
      )}
      {suggestionDraft && !visibleDraft && <div className="editorial-operation" aria-label="保留的建议调整">
        <p>这条建议当前未显示在段落旁，调整文字已保留。可返回对应段落核对，或复制后取消调整。</p>
        <button className="text-button" onClick={() => setJump({ blockId: suggestionDraft.item.block_id })}>定位对应段落</button>
        <WritingSuggestion item={suggestionDraft.item} revisionId={revisionId} disabled open={selectHistory}
          replacement={suggestionDraft.text} onReplacement={text => editSuggestion(suggestionDraft.item, text)} />
      </div>}
      <Issues issues={revision.issues} />
      {branch && <RevisionHistory
        key={'history/' + revision.id + '/' + branch.id} revision={revision} branchId={branch.id} isHead={isHead}
        dirty={dirty > 0 || advancedDirty} visible={blocks}
        firstIndex={offset} onNavigate={selectHistory}
        onComparePage={number => setPage(Math.floor((number - 1) / manuscriptPageSize))} onLocate={setJump}
      />}
      <RevisionAdvanced
        revision={revision}
        branch={branch}
        isHead={isHead}
        textDirty={dirty > 0}
        onDirtyChange={setAdvancedDirty}
        onUpdated={(result) => {
          if (result.branch_id)
            setBranchChoice({ id: result.branch_id, revisionId: result.revision_id || revisionId });
          if (result.revision_id && result.revision_id !== revisionId)
            selectRevision(result.revision_id);
          else setReloadKey((value) => value + 1);
        }}
      />
      {showReview && (
        <div className="review-request-form" ref={reviewForm}>
          <label>
            审阅范围
            <select
              aria-label="审阅范围"
              value={scope}
              onChange={(e) => setScope(e.target.value as typeof scope)}
            >
              <option value="all">整份整理稿</option>
              {!!remaining.length && (
                <option value="remaining">本章未审范围（{remaining.length} 处）</option>
              )}
              <option value="selected" disabled={!selectionValid}>
                所选文字{selectionValid ? `（${range!.end! - range!.start!} 字符）` : ''}
              </option>
              <option value="blocks" disabled={!checked.length}>
                勾选的块（{checked.length}）
              </option>
              <option value="chapter" disabled={!chapter.id}>
                当前章
                {chapter.id ? ' · ' + chapter.title : ''}
              </option>
            </select>
          </label>
          <label>
            处理方式
            <select
              aria-label="处理方式"
              value={mode}
              onChange={(event) => {
                const next = event.target.value as ReviewMode;
                setMode(next);
                setInstruction(reviewModes[next][1]);
              }}
            >
              {Object.entries(reviewModes).map(([value, [label]]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          {mode === 'expand' && (
            <p className="muted">扩写会生成创作提案，接受后标记为新增创作内容。</p>
          )}
          <label>
            审阅方式
            <select
              aria-label="审阅方式"
              value={provider}
              onChange={(event) => {
                const next = event.target.value === 'http' ? 'http' : 'offline';
                setReviewTarget(next === 'http' ? modelTarget : null);
                setProvider(next);
              }}
            >
              <option value="offline">离线审阅 · 导出请求后导入响应</option>
              <option value="http">已配置的模型服务</option>
            </select>
          </label>
          <label>
            审阅要求
            <textarea
              rows={3}
              value={instruction}
              onChange={(event) => setInstruction(event.target.value)}
            />
          </label>
          {provider === 'offline' && <p className="muted">生成包含当前文本和证据范围的请求。处理后导入结构化响应，逐项审阅。</p>}
          {provider === 'http' && reviewTarget && <p className="muted">
            本次会将所选范围的正文及允许的来源证据发送至 {modelDestination(reviewTarget)}。修改以提案返回，接受后才写入新修订。
          </p>}
          <p className="muted">长书自动拆成多个请求，每片分别计量和处理。</p>
          {provider === 'http' && !modelTarget && <p role="status">请先在项目设置中配置模型。</p>}
          {reviewTargetChanged && <div className="inline-banner warm">
            <span role="status">模型设置已更新。请核对服务后再发送正文。</span>
            <button className="button small" disabled={busy > 0} onClick={() => setReviewTarget(modelTarget)}>
              使用 {modelTarget && modelDestination(modelTarget)}
            </button>
          </div>}
          <div className="button-group">
            <button
              className="button primary"
              disabled={busy > 0 || !isHead || !!dirty || advancedDirty || !scopeValid || !reviewTargetReady}
              onClick={() => void requestReview()}
            >
              创建审阅请求
            </button>
            <button className="button" onClick={() => setShowReview(false)}>
              取消
            </button>
          </div>
        </div>
      )}
      <RevisionTools
        selectedBlockIds={checkedIds}
        revision={revision}
        branchId={branch?.id || ''}
        isHead={isHead}
        disabled={busy > 0 || !!dirty || advancedDirty}
        onSaved={selectRevision}
        onLocate={(blockId, start, end) => setJump({ blockId, start, end })}
        onRequest={onReviewRequest}
        onReviewRanges={(items) => {
          setRemaining(items);
          beginReview('remaining');
        }}
        onChapterReview={(id, title) => {
          setChapter({ id, title });
          beginReview('chapter');
        }}
      />
      {branch && <EditorialRecords key={revision.id + branch.id} revision={revision} branch={branch.id}
        disabled={!isHead || busy > 0 || !!dirty || advancedDirty} canNavigate={!dirty && !advancedDirty} blocks={blocks} offset={offset} range={range} locate={setJump} openRevision={selectHistory} />}
      {!!checked.length && (
        <div className="inline-banner">
          <span>已选 {checked.length} 个块</span>
          <button
            className="button small"
            disabled={!!dirty || advancedDirty || !isHead || busy > 0}
            onClick={() => beginReview('blocks')}
          >
            审阅勾选的块
          </button>
          <button className="text-button" onClick={() => setChecked([])}>
            取消勾选
          </button>
        </div>
      )}
      {!total && (isHead || !!emptyText) && (
        <div className="editorial-operation writing-composer">
          <label>
            第一个正文块
            <textarea ref={composer} readOnly={!isHead || busy > 0 || advancedDirty} value={emptyText}
              placeholder="从第一段开始" onChange={event => draft.appendText(event.target.value)} />
          </label>
          <button
            className="button small"
            disabled={!isHead || !emptyText || advancedDirty || busy > 0}
            onClick={() =>
              void applyStructure({ type: 'insert_block', before_block_id: null, text: emptyText })
            }
          >
            添加正文块
          </button>
          {!!selections.length && (
            <>
              <label>
                来源选段
                <select value={emptySource} onChange={(e) => setEmptySource(e.target.value)}>
                  <option value="">选择整理片段</option>
                  {selections.map((s) => (
                    <option key={spanKey(s)} value={spanKey(s)}>
                      {s.source_name} · {s.text.slice(0, 35)}
                    </option>
                  ))}
                </select>
              </label>
              <button
                className="button small"
                disabled={!isHead || !emptySelection || !!dirty || busy > 0}
                onClick={() =>
                  void applyStructure({
                    type: 'insert_source',
                    before_block_id: null,
                    source: payloadSpan(emptySelection!),
                  })
                }
              >
                插入来源块
              </button>
            </>
          )}
        </div>
      )}
      <ReadingNavigation total={total} readingIndex={readingIndex} compareSource={compareSource}
        previousChapter={previousChapter} nextChapter={nextChapter} navigate={navigate}
        toggleSource={() => setCompareSource(v => !v)}>
      <div className="editable-blocks">
        {blocks.map((block, index) => (!compareSource || block.id === reading?.id) && (
          <article
            className={`edit-block ${edits[block.id] !== undefined ? 'dirty' : ''}`}
            key={block.id}
            tabIndex={-1}
            onFocusCapture={() => setReadingId(block.id)}
          >
            <div className="block-heading">
              <span>
                <span className="block-number">
                  {String(offset + index + 1).padStart(2, '0')}
                </span>
                {block.type === 'heading'
                  ? '标题'
                  : block.type === 'paragraph'
                    ? '正文'
                    : block.type}
              </span>
              {isHead && (
                <label className="checkbox-label">
                  <input
                    type="checkbox"
                    checked={checkedIds.includes(block.id)}
                    aria-label={`勾选第 ${offset + index + 1} 块`}
                    onChange={(e) =>
                      setChecked((prev) =>
                        e.target.checked
                          ? [...prev, { id: block.id, number: offset + index, length: characterLength(textOf(block)) }]
                          : prev.filter((b) => b.id !== block.id),
                      )
                    }
                  />
                  送审
                </label>
              )}
              {edits[block.id] !== undefined && <span className="unsaved">未保存</span>}
            </div>
            <textarea
              aria-label={`编辑第 ${offset + index + 1} 块`}
              ref={(el) => {
                fields.current[block.id] = el;
              }}
              onFocus={() => rememberReading(projectKey, branch?.id, block.id)}
              readOnly={!isHead || busy > 0 || !!emptyText || !!suggestionDraft || advancedDirty}
              onSelect={(e) => {
                const el = e.currentTarget,
                  text = edits[block.id]?.text ?? textOf(block);
                setRange({
                  blockId: block.id,
                  start: frozenOffset(text, el.selectionStart),
                  end: frozenOffset(text, el.selectionEnd),
                });
              }}
              value={edits[block.id]?.text ?? textOf(block)}
              rows={Math.max(
                2,
                Math.min(15, Math.ceil((edits[block.id]?.text ?? textOf(block)).length / 65)),
              )}
              onChange={(event) => {
                draft.edit(block.id, {
                  original: textOf(block),
                  text: textareaEdit(edits[block.id]?.text ?? textOf(block), event.target.value),
                  number: offset + index + 1,
                });
              }}
            />
            {isHead && (
              <div className="block-review-controls">
                {range?.blockId === block.id && selectionValid && (
                  <button
                    className="button small"
                    disabled={!!dirty || advancedDirty || busy > 0}
                    onClick={() => beginReview('selected')}
                  >
                    审阅所选文字
                  </button>
                )}
                <BlockActions
                  revisionId={revisionId} block={block} total={total}
                  previous={blockAt(offset + index - 1)} next={blockAt(offset + index + 1)}
                  afterNext={blockAt(offset + index + 2)}
                  index={offset + index}
                  cursor={
                    range?.blockId === block.id && range.start === range.end
                      ? range.start
                      : undefined
                  }
                  selections={selections}
                  disabled={!!dirty || advancedDirty || busy > 0}
                  apply={applyStructure}
                />
              </div>
            )}
            {suggestions.items.filter(item => item.block_id === block.id).map(item =>
              <WritingSuggestion key={item.id} item={item} revisionId={revisionId}
                disabled={!!textDirty || !!emptyText || advancedDirty || (!!suggestionDraft && suggestionDraft.item.id !== item.id)}
                replacement={suggestionDraft?.item.id === item.id ? suggestionDraft.text : null}
                onReplacement={text => editSuggestion(item, text)} open={selectHistory} />)}
            <BlockChanges changes={data?.changes || []} blockId={block.id} />
            <Provenance block={block} metadata={revision.metadata} />
          </article>
        ))}
      </div>
      {compareSource && reading && <SourceWitness
        key={[revision.id, reading.id, sourceRange?.start, sourceRange?.end].join('/')}
        revisionId={revision.id} blockId={reading.id} number={readingIndex + 1}
        selection={sourceRange} dirty={edits[reading.id] !== undefined}
        canLocate={id => edits[id] === undefined} onLocate={setJump} />}
      </ReadingNavigation>
      {suggestions.error && <Issues issues={[suggestions.error]} />}
      {suggestions.total > 40 && <Pager page={Math.floor(suggestions.offset / 40)} total={suggestions.total}
        size={40} onChange={n => suggestions.setOffset(n * 40)} />}
      {(isHead || !!emptyText) && total > 0 && revision.metadata?.writing_mode === 'original' && (
        <div className="editorial-operation writing-composer">
          <label>写下一段<textarea ref={composer} value={emptyText}
            readOnly={!isHead || busy > 0 || !!textDirty || !!suggestionDraft || advancedDirty}
            placeholder="接着写…" onChange={event => draft.appendText(event.target.value)} /></label>
          <button className="button small" disabled={!isHead || !emptyText || busy > 0 || !!textDirty || advancedDirty}
            onClick={() => void save()}>保存新段落</button>
        </div>
      )}
      <Pager
        page={page}
        total={total}
        size={manuscriptPageSize}
        onChange={setPage}
      />
    </div>
  );
}
