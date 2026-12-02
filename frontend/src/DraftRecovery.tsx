import { useState } from 'react';
import { date } from './components';
import type { DraftEntry } from './manuscriptDraft';

type DraftActions = {
  busy: boolean;
  restore: (entry: DraftEntry) => void;
  discard: (entry: DraftEntry) => void;
};

export default function DraftRecovery({ entries, revision, ...actions }: DraftActions & {
  entries: DraftEntry[];
  revision: string;
}) {
  if (!entries.length) return null;
  return (
    <section className="writing-recovery" aria-label="可恢复的本地草稿">
      <h3>本浏览器有未保存草稿</h3>
      <ul>
        {entries.map(entry => <DraftOffer key={`${entry.key}/${entry.draft.updated}`}
          entry={entry} stale={entry.draft.revision !== revision} {...actions} />)}
      </ul>
    </section>
  );
}

function DraftOffer({ entry, stale, busy, restore, discard }: DraftActions & {
  entry: DraftEntry;
  stale: boolean;
}) {
  const [preview, setPreview] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const { edits, append, updated } = entry.draft;
  const editIds = Object.keys(edits);
  const canRestore = !stale && (!append || !editIds.length);
  return <li>
    <p>{date(updated)} · {editIds.length + Number(!!append)} 段{stale && ' · 基于旧版本'}</p>
    <div className="timeline-actions">
      {canRestore && <button type="button" className="button small" disabled={busy}
        onClick={() => restore(entry)}>恢复草稿</button>}
      {confirming ? <>
        <button type="button" className="button small" disabled={busy}
          onClick={() => discard(entry)}>确认丢弃</button>
        <button type="button" className="text-button" onClick={() => setConfirming(false)}>取消</button>
      </> : <button type="button" className="text-button" disabled={busy}
        onClick={() => setConfirming(true)}>丢弃此草稿</button>}
    </div>
    <details onToggle={event => setPreview(event.currentTarget.open)}>
      <summary>{canRestore ? '预览草稿' : '查看并复制草稿文字'}</summary>
      {preview && <>
        {!canRestore && <p>可复制下方文字，在当前稿中继续编辑。</p>}
        {editIds.sort((a, b) => edits[a].number - edits[b].number).map(id => <label key={id}>
          原稿第 {edits[id].number} 块<textarea readOnly rows={3} value={edits[id].text} />
        </label>)}
        {append && <label>待新增正文<textarea readOnly rows={3} value={append} /></label>}
      </>}
    </details>
  </li>;
}
