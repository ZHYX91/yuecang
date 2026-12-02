import { useVisibleEffect } from './visibility';
import { Fragment, useEffect, useRef, useState } from 'react';
import { api, post } from './api';
import { useCollection } from './collections';
import { Issues, Pager, date, shortId } from './components';
import { visibleWhitespace } from './editorial';
import { useWorkbench } from './store';
import { textOf, type Block, type Revision, type RevisionFocus } from './types';

type Difference = { before: [number, number]; after: [number, number] };
export type Comparison = {
  historical_block_id: string;
  historical_text: string;
  changed: boolean;
  differences: Difference[];
  coarse: boolean;
};

export function HighlightedText({
  value,
  changes,
  side,
}: {
  value: string;
  changes: Difference[];
  side: 'before' | 'after';
}) {
  const chars = Array.from(value);
  const Tag = side === 'before' ? 'del' : 'ins';
  let offset = 0;
  const parts = changes.map((item, i) => {
    const [start, end] = item[side];
    const prefix = chars.slice(offset, start).join('');
    offset = end;
    return (
      <Fragment key={i}>
        {visibleWhitespace(prefix)}
        {end > start && <Tag>{visibleWhitespace(chars.slice(start, end).join(''))}</Tag>}
      </Fragment>
    );
  });
  return (
    <p>
      {parts}
      {visibleWhitespace(chars.slice(offset).join('')) || (!value && '（空块）')}
    </p>
  );
}

export default function RevisionHistory({
  revision,
  branchId,
  isHead,
  dirty,
  visible,
  firstIndex,
  onNavigate,
  onComparePage,
  onLocate,
}: {
  revision: Revision;
  branchId: string;
  isHead: boolean;
  dirty: boolean;
  visible: Block[];
  firstIndex: number;
  onNavigate: (revisionId: string, target?: RevisionFocus) => void;
  onComparePage: (number: number) => void;
  onLocate: (target: RevisionFocus) => void;
}) {
  const { run, busy } = useWorkbench();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [reference, setReference] = useState<{ id: string; label: string }>();
  const [selected, setSelected] = useState('');
  const checkpoints = useCollection(`branches/${branchId}/checkpoints`, {}, 20, open);
  const ancestors = useCollection(
    `revisions/${revision.id}/ancestors`,
    { branch_id: branchId },
    20,
    open && !!revision.parent_id,
  );
  const references = new Map<string, string>();
  if (revision.parent_id) references.set(revision.parent_id, '上一修订');
  if (reference) references.set(reference.id, reference.label);
  for (const item of ancestors.items) {
    const label = item.depth === 1 ? '上一修订' : `往前 ${item.depth} 版 · ${date(item.created)}`;
    references.set(item.id, item.checkpoint ? `${label} · ${item.checkpoint}` : label);
  }
  const ancestorId = reference?.id || revision.parent_id || '';
  const [focusDiff, setFocusDiff] = useState<{
    blockId: string;
    ancestorId: string;
    trigger: Element | null;
  }>();
  const pendingBlock = focusDiff?.ancestorId === ancestorId;
  const block = visible.find((b) => b.id === selected) || (pendingBlock ? undefined : visible[0]);
  const endpoint =
    open && ancestorId && block
      ? `/api/revisions/${revision.id}/blocks/${block.id}/history?ancestor_revision_id=${encodeURIComponent(ancestorId)}`
      : '';
  const [loaded, setLoaded] = useState<{ endpoint: string; data?: Comparison; error?: string }>();
  useVisibleEffect(() => {
    if (!endpoint) return;
    const controller = new AbortController();
    api<Comparison>(endpoint, { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) setLoaded({ endpoint, data });
      })
      .catch((e) => {
        if (!controller.signal.aborted) setLoaded({ endpoint, error: e.message });
      });
    return () => controller.abort();
  }, [endpoint]);
  const result = loaded?.endpoint === endpoint ? loaded : undefined;
  const data = result?.data;
  const comparison = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (
      !focusDiff ||
      !result ||
      focusDiff.blockId !== block?.id ||
      focusDiff.ancestorId !== ancestorId
    )
      return;
    if (
      data &&
      (document.activeElement === focusDiff.trigger || document.activeElement === document.body)
    )
      comparison.current?.focus();
    setFocusDiff(undefined);
  }, [data, result, block?.id, ancestorId, focusDiff]);
  return (
    <details className="editorial-history" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>检查点与单块恢复</summary>
      {open && (
        <>
          {isHead && (
            <div className="button-group">
              <label>
                检查点名称{' '}
                <input value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
              </label>
              <button
                className="button small"
                disabled={dirty || !!busy || !name.trim()}
                onClick={async () => {
                  const saved = await run('已保存当前修订的检查点。', () =>
                    post(`/api/branches/${branchId}/checkpoints`, {
                      expected_revision_id: revision.id,
                      name: name.trim(),
                    }),
                  );
                  if (saved) {
                    setName('');
                    checkpoints.setPage(0);
                  }
                }}
              >
                保存检查点
              </button>
            </div>
          )}
          {checkpoints.items.length > 0 && (
            <ul>
              {checkpoints.items.map((c) => (
                <li key={c.id}>
                  {c.name} · {shortId(c.revision_id)}{' '}
                  {c.revision_id === revision.id ? (
                    '当前查看'
                  ) : (
                    <button
                      className="text-button"
                      disabled={dirty || !!busy}
                      onClick={() => onNavigate(c.revision_id)}
                    >
                      查看此检查点
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
          {checkpoints.total > checkpoints.size && (
            <Pager
              page={checkpoints.page}
              size={checkpoints.size}
              total={checkpoints.total}
              onChange={checkpoints.setPage}
            />
          )}
          <Issues issues={checkpoints.error ? [checkpoints.error] : []} />
          {isHead && (
            <RemovedBlocks
              revisionId={revision.id}
              branchId={branchId}
              visible={visible}
              firstIndex={firstIndex}
              disabled={dirty || !!busy}
              onNavigate={onNavigate}
            />
          )}
          {ancestorId && (
            <>
              <div className="option-grid">
                <label>
                  对照修订{' '}
                  <select
                    aria-label="对照修订"
                    value={ancestorId}
                    onChange={(e) => {
                      const id = e.target.value;
                      const label = references.get(id);
                      if (!label) return;
                      setFocusDiff(undefined);
                      setReference({ id, label });
                    }}
                  >
                    {Array.from(references, ([id, label]) => (
                      <option key={id} value={id}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
                {visible.length > 0 && (
                  <label>
                    对照本页内容块{' '}
                    <select
                      aria-label="对照本页内容块"
                      value={block?.id || ''}
                      onChange={(e) => {
                        setFocusDiff(undefined);
                        setSelected(e.target.value);
                      }}
                    >
                      {!block && (
                        <option value="" disabled>
                          正在定位所选块…
                        </option>
                      )}
                      {visible.map((b, i) => (
                        <option key={b.id} value={b.id}>
                          第 {firstIndex + i + 1} 块 · {textOf(b).slice(0, 32)}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </div>
              {ancestors.loading && <p role="status">正在读取对照修订…</p>}
              <Issues issues={ancestors.error ? [ancestors.error] : []} />
              {ancestors.total > ancestors.size && (
                <Pager
                  page={ancestors.page}
                  size={ancestors.size}
                  total={ancestors.total}
                  onChange={ancestors.setPage}
                />
              )}
              <ChangeInventory
                revision={revision.id}
                ancestor={ancestorId}
                disabled={dirty || !!busy}
                compare={(id, number) => {
                  if (block?.id === id && data) comparison.current?.focus();
                  else setFocusDiff({ blockId: id, ancestorId, trigger: document.activeElement });
                  setSelected(id);
                  onComparePage(number);
                }}
                locate={onLocate}
                openAncestor={(id) => onNavigate(ancestorId, { blockId: id })}
              />
              {endpoint && !result && <p role="status">正在读取文字差异…</p>}
              {result?.error && <Issues issues={[result.error]} />}
              {block && data && (
                <>
                  <div
                    ref={comparison}
                    tabIndex={-1}
                    role="region"
                    aria-label="所选块逐字对照"
                    className="option-grid"
                  >
                    <div>
                      <strong>历史块</strong>
                      <HighlightedText
                        value={data.historical_text}
                        changes={data.differences}
                        side="before"
                      />
                    </div>
                    <div>
                      <strong>当前块</strong>
                      <HighlightedText
                        value={textOf(block)}
                        changes={data.differences}
                        side="after"
                      />
                    </div>
                  </div>
                  {data.coarse && <p className="muted">差异范围较大，已按整块显示。</p>}
                  {!data.differences.length && (
                    <p className="muted">
                      {data.changed
                        ? '文字相同，块属性或来源记录有变化。'
                        : '两次修订中的此块相同。'}
                    </p>
                  )}
                  {isHead && data.changed && (
                    <button
                      className="button"
                      disabled={dirty || !!busy}
                      onClick={async () => {
                        const saved = await run('已恢复所选内容块并保留其他改动。', () =>
                          post(`/api/branches/${branchId}/restore-block`, {
                            expected_revision_id: revision.id,
                            block_id: block.id,
                            ancestor_revision_id: ancestorId,
                          }),
                        );
                        if (saved?.revision_id)
                          onNavigate(saved.revision_id, { blockId: data.historical_block_id });
                      }}
                    >
                      仅恢复此块
                    </button>
                  )}
                </>
              )}
            </>
          )}
        </>
      )}
    </details>
  );
}

function ChangeInventory({
  revision,
  ancestor,
  disabled,
  compare,
  locate,
  openAncestor,
}: {
  revision: string;
  ancestor: string;
  disabled: boolean;
  compare: (id: string, number: number) => void;
  locate: (target: RevisionFocus) => void;
  openAncestor: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const rows = useCollection(
    `revisions/${revision}/changed-blocks`,
    { ancestor_revision_id: ancestor },
    20,
    open,
  );
  return (
    <details className="changed-blocks" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>全稿差异清单</summary>
      {open && (
        <>
          <Issues issues={rows.error ? [rows.error] : []} />
          {rows.loading && <p role="status">正在核对两次修订的内容块…</p>}
          {!rows.loading && !rows.error && !rows.total && <p>两次修订的内容块与顺序一致。</p>}
          {rows.items.length > 0 && (
            <ol>
              {rows.items.map((item) => (
                <li key={item.kind + (item.block_id || item.old_id)}>
                  <strong>
                    {item.number ? `当前第 ${item.number} 块` : `历史第 ${item.old_number} 块`}
                  </strong>
                  {' · '}
                  {item.kind === 'current_only'
                    ? '仅当前稿可定位'
                    : item.kind === 'historical_only'
                      ? '仅对照稿可定位'
                      : item.kind === 'changed'
                        ? item.reordered
                          ? '内容和相对顺序有变化'
                          : '内容或来源有变化'
                        : '相对顺序有变化'}
                  <p>{item.excerpt || '（空块）'}</p>
                  {item.old_id && item.block_id ? (
                    <button
                      className="text-button"
                      type="button"
                      onClick={() => compare(item.block_id, item.number)}
                    >
                      查看第 {item.number} 块差异
                    </button>
                  ) : item.block_id ? (
                    <button
                      className="text-button"
                      type="button"
                      disabled={disabled}
                      onClick={() => locate({ blockId: item.block_id })}
                    >
                      定位当前块
                    </button>
                  ) : (
                    <button
                      className="text-button"
                      type="button"
                      disabled={disabled}
                      onClick={() => openAncestor(item.old_id)}
                    >
                      定位历史块
                    </button>
                  )}
                </li>
              ))}
            </ol>
          )}
          {rows.items.some((item) => !item.old_id || !item.block_id) && (
            <p className="muted">新增、删除或拆合后的块可能只在一侧有确切位置。</p>
          )}
          {rows.total > rows.size && (
            <Pager page={rows.page} size={rows.size} total={rows.total} onChange={rows.setPage} />
          )}
        </>
      )}
    </details>
  );
}

function RemovedBlocks({
  revisionId,
  branchId,
  visible,
  firstIndex,
  disabled,
  onNavigate,
}: {
  revisionId: string;
  branchId: string;
  visible: Block[];
  firstIndex: number;
  disabled: boolean;
  onNavigate: (id: string, target?: RevisionFocus) => void;
}) {
  const { run } = useWorkbench();
  const [open, setOpen] = useState(false);
  const list = useCollection(`revisions/${revisionId}/removed-blocks`, {}, 10, open);
  const [selected, setSelected] = useState('');
  const [before, setBefore] = useState('');
  const removal = list.items.find((item) => item.id === selected) || list.items[0];
  const removalId: string = removal?.id || '';
  const [preview, setPreview] = useState<{ id: string; text?: string; error?: string }>();
  useVisibleEffect(() => {
    if (!open || !removalId) return;
    const controller = new AbortController();
    api(`/api/revisions/${revisionId}/removed-blocks/${removalId}`, { signal: controller.signal })
      .then((info) => {
        if (!controller.signal.aborted) setPreview({ id: removalId, text: info.text });
      })
      .catch((error) => {
        if (!controller.signal.aborted) setPreview({ id: removalId, error: error.message });
      });
    return () => controller.abort();
  }, [open, removalId, revisionId]);
  const result = preview?.id === removalId ? preview : undefined;
  const anchorValid = before === 'end' || visible.some((b) => b.id === before);
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>找回已删除的块</summary>
      {open && (
        <>
          {list.error && <Issues issues={[list.error]} />}
          {!list.loading && !list.error && !list.total && <p>当前修订历史没有可恢复的删除记录。</p>}
          {removal && (
            <>
              <label>
                删除记录{' '}
                <select
                  aria-label="删除记录"
                  value={removalId}
                  onChange={(e) => {
                    setSelected(e.target.value);
                    setBefore('');
                  }}
                >
                  {list.items.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.number ? '原第 ' + item.number + ' 块' : shortId(item.block_id)} ·{' '}
                      {item.excerpt || shortId(item.id)}
                    </option>
                  ))}
                </select>
              </label>
              {list.total > list.size && (
                <Pager
                  page={list.page}
                  size={list.size}
                  total={list.total}
                  onChange={(page) => {
                    list.setPage(page);
                    setBefore('');
                  }}
                />
              )}
              {result?.error && <Issues issues={[result.error]} />}
              {!result && <p role="status">正在读取被删除的块…</p>}
              {result?.text !== undefined && (
                <>
                  <p className="editorial-preview">
                    {visibleWhitespace(result.text) || '（空块）'}
                  </p>
                  <label>
                    插回位置{' '}
                    <select
                      aria-label="插回位置"
                      value={anchorValid ? before : ''}
                      onChange={(e) => setBefore(e.target.value)}
                    >
                      <option value="">选择插入位置</option>
                      {visible.map((b, i) => (
                        <option key={b.id} value={b.id}>
                          第 {firstIndex + i + 1} 块之前 · {textOf(b).slice(0, 32)}
                        </option>
                      ))}
                      <option value="end">稿末</option>
                    </select>
                  </label>
                  <button
                    className="button"
                    disabled={disabled || !anchorValid}
                    onClick={async () => {
                      const saved = await run('已将历史块插回所选位置。', () =>
                        post(`/api/branches/${branchId}/reinsert-block`, {
                          expected_revision_id: revisionId,
                          removal_id: removalId,
                          before_block_id: before === 'end' ? null : before,
                        }),
                      );
                      if (saved?.revision_id)
                        onNavigate(saved.revision_id, { blockId: removal.block_id });
                    }}
                  >
                    恢复到此位置
                  </button>
                </>
              )}
            </>
          )}
        </>
      )}
    </details>
  );
}
