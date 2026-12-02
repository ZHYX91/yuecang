import { Fragment, useEffect, useRef, useState } from 'react';
import { api, post } from './api';
import { useCollection } from './collections';
import { Badge, Issues, Pager, date } from './components';
import { HighlightedText, type Comparison } from './RevisionHistory';
import { useWorkbench } from './store';
import type { RecordData, RevisionFocus } from './types';
import { useVisibleEffect } from './visibility';
import './writing.css';

type Navigate = (revision: string, target?: RevisionFocus) => void;
type Restore = (revision: string, expectedHead: string) => Promise<boolean>;

const labels: Record<string, string> = {
  create_original: '新建原创稿',
  assemble: '生成整理稿',
  insert_block: '新增正文',
  insert_source: '插入来源段落',
  remove_block: '删除段落',
  move_block: '移动段落',
  split_block: '拆分段落',
  join_blocks: '合并段落',
  replace_match: '批量替换',
  restore_block: '恢复历史段落',
  reinsert_block: '找回已删除段落',
  metadata: '更新书稿信息',
};
const day = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'full' });
const clock = new Intl.DateTimeFormat('zh-CN', { timeStyle: 'medium' });
const eventKey = (row: RecordData) => row.category + '/' + row.id;

function label(item: RecordData) {
  if (item.category === 'checkpoint') return item.name;
  if (item.category === 'restore') return '恢复整稿';
  if (item.actor?.startsWith('user-adjusted-ai')) return '调整后采纳 AI 建议';
  if (item.actor?.startsWith('ai-')) return '采纳 AI 建议';
  if (item.actor === 'merge-approved') return '合并分支';
  return labels[item.operation] || '保存修改';
}

export default function RevisionTimeline({
  branch, viewing, dirty, onClose, onNavigate, onRestore,
}: {
  branch: RecordData;
  viewing: string;
  dirty: boolean;
  onClose: () => void;
  onNavigate: Navigate;
  onRestore: Restore;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const closed = useRef(false);
  const [selected, setSelected] = useState('');
  const rows = useCollection(`branches/${branch.id}/timeline`, {}, 16);
  const item = rows.items.find(row => eventKey(row) === selected) || rows.items[0];
  const head = branch.head_revision_id;
  useEffect(() => {
    const element = dialog.current;
    if (element && !element.open) element.showModal();
  }, []);
  const finishClose = () => {
    if (closed.current) return;
    closed.current = true;
    onClose();
  };
  const dismiss = () => {
    if (!dialog.current?.open) return;
    dialog.current.close();
    finishClose();
  };
  const navigate: Navigate = (id, focus) => {
    if (!dialog.current?.open) return;
    dismiss();
    onNavigate(id, focus);
  };
  return (
    <dialog ref={dialog} className="revision-timeline" aria-labelledby="revision-timeline-title" onClose={finishClose}>
      <header className="timeline-header">
        <div>
          <h2 id="revision-timeline-title">修订时间线</h2>
          <p>{branch.name}</p>
        </div>
        <button type="button" className="button small" autoFocus onClick={dismiss}>关闭</button>
      </header>
      {dirty && <p className="timeline-notice">可以查看已保存的版本。保存或放弃目前的编辑后，即可打开旧稿或恢复内容。</p>}
      <div className="timeline-layout">
        <nav aria-label="修订记录">
          <Issues issues={rows.error ? [rows.error] : []} />
          {rows.loading && <p role="status">正在读取修订…</p>}
          {!rows.loading && !rows.error && !rows.total && <p>当前分支还没有修订。</p>}
          <ol className="timeline-entries">
            {rows.items.map((row, index) => {
              const stamp = new Date(row.created * 1000);
              const group = day.format(stamp);
              const previous = rows.items[index - 1];
              return <Fragment key={eventKey(row)}>
                {(!previous || day.format(new Date(previous.created * 1000)) !== group) &&
                  <li className="timeline-day">{group}</li>}
                <li>
                  <button type="button" className="timeline-entry" aria-pressed={item === row}
                    onClick={() => setSelected(eventKey(row))}>
                    <span>{label(row)}</span>
                    <small><time dateTime={stamp.toISOString()}>{clock.format(stamp)}</time>
                      {row.category === 'checkpoint' && ' · 检查点'}
                      {row.category === 'revision' && row.revision_id === head && ' · 当前稿'}
                    </small>
                  </button>
                </li>
              </Fragment>;
            })}
          </ol>
          <Pager page={rows.page} total={rows.total} size={rows.size} onChange={rows.setPage} />
        </nav>
        {item && <RevisionEntry key={eventKey(item)} item={item} branchId={branch.id} head={head} viewing={viewing}
          dirty={dirty} onNavigate={navigate} onRestore={async (id, expectedHead) => {
            if (!await onRestore(id, expectedHead)) return false;
            dismiss();
            return true;
          }} />}
      </div>
    </dialog>
  );
}

function RevisionEntry({
  item, branchId, head, viewing, dirty, onNavigate, onRestore,
}: {
  item: RecordData;
  branchId: string;
  head: string;
  viewing: string;
  dirty: boolean;
  onNavigate: Navigate;
  onRestore: Restore;
}) {
  const { busy } = useWorkbench();
  const [mode, setMode] = useState<'previous' | 'current'>('previous');
  const [confirmedHead, setConfirmedHead] = useState<string>();
  const [restoreProblem, setRestoreProblem] = useState(false);
  const restoreButton = useRef<HTMLButtonElement>(null);
  const cancelButton = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef(false);
  const id: string = item.revision_id;
  const canCompareHead = id !== head && item.on_current_path;
  const compareHead = canCompareHead && (mode === 'current' || !item.parent_id);
  const after = compareHead ? head : id;
  const before = compareHead ? id : item.parent_id;
  useEffect(() => {
    if (confirmedHead) cancelButton.current?.focus();
    else if (restoreFocus.current) restoreButton.current?.focus();
    restoreFocus.current = false;
  }, [confirmedHead]);
  return (
    <section className="timeline-detail" aria-label="修订详情">
      <div className="timeline-detail-title">
        <h3>{label(item)}</h3>
        <Badge status={item.status} />
      </div>
      <p className="muted">{date(item.created)}</p>
      <div className="timeline-actions">
        {id !== viewing && <button type="button" className="button small" disabled={dirty || !!busy}
          onClick={() => onNavigate(id)}>打开此版本</button>}
        {id !== head && !confirmedHead && <button ref={restoreButton} type="button" className="button small" disabled={dirty || !!busy}
          onClick={() => {
            setRestoreProblem(false);
            setConfirmedHead(head);
          }}>恢复整稿</button>}
      </div>
      {confirmedHead && <div className="timeline-confirm" role="group" aria-label="确认整稿恢复">
        <p id="timeline-confirm-text">将此版本设为当前稿。之后保存的版本仍可从时间线打开。</p>
        {confirmedHead !== head && <p role="alert">当前稿已更新。请取消并核对新版本后再恢复。</p>}
        <div className="timeline-actions">
          <button type="button" className="button primary small" aria-describedby="timeline-confirm-text"
            disabled={dirty || !!busy || confirmedHead !== head}
            onClick={async () => {
              if (await onRestore(id, confirmedHead)) setConfirmedHead(undefined);
              else setRestoreProblem(true);
            }}>确认恢复整稿</button>
          <button ref={cancelButton} type="button" className="button small" aria-describedby="timeline-confirm-text"
            disabled={!!busy} onClick={() => {
              restoreFocus.current = true;
              setConfirmedHead(undefined);
            }}>取消</button>
        </div>
        {restoreProblem && <p role="alert">恢复未完成。请核对当前稿后再试。</p>}
      </div>}
      {before ? <>
        <div className="timeline-actions" aria-label="选择对照版本">
          {item.parent_id && <button type="button" className="button small" aria-pressed={!compareHead}
            onClick={() => setMode('previous')}>与上一版比较</button>}
          {canCompareHead && <button type="button" className="button small" aria-pressed={compareHead}
            onClick={() => setMode('current')}>与当前稿比较</button>}
        </div>
        <TimelineChanges key={after + '/' + before} after={after} before={before} branchId={branchId}
          canRestore={after === head} disabled={dirty || !!busy} onNavigate={onNavigate} />
      </> : <p className="timeline-notice">这是该稿的初始版本。</p>}
    </section>
  );
}

function TimelineChanges({
  after, before, branchId, canRestore, disabled, onNavigate,
}: {
  after: string;
  before: string;
  branchId: string;
  canRestore: boolean;
  disabled: boolean;
  onNavigate: Navigate;
}) {
  const { run } = useWorkbench();
  const [selected, select] = useState('');
  const [restoreProblem, setRestoreProblem] = useState(false);
  const [result, setResult] = useState<{ url: string; diff?: Comparison & { current_text: string }; error?: string }>();
  const changes = useCollection(`revisions/${after}/changed-blocks`, { ancestor_revision_id: before }, 10);
  const block = changes.items.find(row => row.block_id === selected && row.old_id);
  const url = block ? `/api/revisions/${after}/blocks/${block.block_id}/history?ancestor_revision_id=${before}&include_current=true` : '';
  useVisibleEffect(() => {
    if (!url) return;
    const controller = new AbortController();
    void api<Comparison & { current_text: string }>(url, { signal: controller.signal })
      .then(diff => { if (!controller.signal.aborted) setResult({ url, diff }); })
      .catch(error => { if (!controller.signal.aborted) setResult({ url, error: error.message }); });
    return () => controller.abort();
  }, [url]);
  const detail = url && result?.url === url ? result : undefined;
  const diff = detail?.diff;
  return (
    <div className="timeline-changes">
      <Issues issues={[changes.error, detail?.error].filter(Boolean)} />
      {changes.loading && <p role="status">正在比较…</p>}
      {!changes.loading && !changes.total && !changes.error && <p>两次修订的正文与段落顺序一致。</p>}
      <ol className="timeline-change-list" aria-label="有改动的段落">
        {changes.items.map(row => {
          const number = row.number ?? row.old_number;
          const text = row.kind === 'current_only' ? '新增或结构变化' : row.kind === 'historical_only'
            ? '删除或结构变化' : row.kind === 'changed'
              ? (row.reordered ? '正文或来源及顺序变化' : '正文或来源变化') : '顺序变化';
          return <li key={row.kind + (row.block_id || row.old_id)}>
            <strong>第 {number} 块</strong> <span>{text}</span>
            <p>{row.excerpt || '（空块）'}</p>
            <div className="timeline-actions">
              {row.block_id && row.old_id && <button type="button" className="text-button"
                aria-expanded={!!block && block.block_id === row.block_id}
                onClick={() => {
                  setRestoreProblem(false);
                  select(selected === row.block_id ? '' : row.block_id);
                }}>查看第 {number} 块差异</button>}
              <button type="button" className="text-button" disabled={disabled}
                onClick={() => onNavigate(row.block_id ? after : before, { blockId: row.block_id || row.old_id })}>定位正文</button>
            </div>
            {block && block.block_id === row.block_id && <>
              {!detail && <p role="status">正在读取文字差异…</p>}
              {diff && <div className="timeline-word-diff" aria-label="文字差异">
                <div><strong>改动前</strong><HighlightedText value={diff.historical_text} changes={diff.differences} side="before" /></div>
                <div><strong>改动后</strong><HighlightedText value={diff.current_text} changes={diff.differences} side="after" /></div>
                {diff.coarse && <p>改动范围较大，已按整块对照。</p>}
                {!diff.differences.length && <p className="muted">
                  {diff.changed ? '文字相同，块属性或来源记录有变化。' : '此块的文字与来源一致。'}
                </p>}
                {canRestore && diff.changed && <button type="button" className="button small" disabled={disabled}
                  onClick={async () => {
                    setRestoreProblem(false);
                    const response = await run('已恢复这个段落。', () => post(`/api/branches/${branchId}/restore-block`, {
                      expected_revision_id: after, block_id: row.block_id, ancestor_revision_id: before,
                    }));
                    if (response?.revision_id) onNavigate(response.revision_id, { blockId: diff.historical_block_id });
                    else setRestoreProblem(true);
                  }}>仅恢复此块</button>}
                {restoreProblem && <p role="alert">恢复未完成。请核对当前稿后再试。</p>}
              </div>}
            </>}
          </li>;
        })}
      </ol>
      <Pager page={changes.page} total={changes.total} size={changes.size} onChange={changes.setPage} />
    </div>
  );
}
