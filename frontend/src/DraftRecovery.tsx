import { date } from './components';
import type { DraftEntry } from './manuscriptDraft';

export default function DraftRecovery({ entries, revision, busy, restore, discard }: {
  entries: DraftEntry[];
  revision: string;
  busy: boolean;
  restore: (entry: DraftEntry) => void;
  discard: (entry: DraftEntry) => void;
}) {
  if (!entries.length) return null;
  return (
    <section className="writing-recovery" aria-label="可恢复的本地草稿">
      <h3>本浏览器有未保存草稿</h3>
      <ul>
        {entries.map(entry => {
          const edits = Object.values(entry.draft.edits).sort((a, b) => a.number - b.number);
          const stale = entry.draft.revision !== revision;
          return <li key={entry.key}>
            <p>{date(entry.draft.updated)} · {edits.length + Number(!!entry.draft.append)} 段
              {stale && ' · 基于旧版本'}</p>
            <div className="timeline-actions">
              {!stale && <button type="button" className="button small" disabled={busy}
                onClick={() => restore(entry)}>恢复草稿</button>}
              <button type="button" className="text-button" disabled={busy}
                onClick={() => discard(entry)}>丢弃此草稿</button>
            </div>
            <details>
              <summary>{stale ? '查看并复制草稿文字' : '预览草稿'}</summary>
              {stale && <p>当前稿已变化，可复制文字后在当前稿中重新编辑。</p>}
              {edits.map(edit => <label key={edit.number}>原稿第 {edit.number} 块
                <textarea readOnly rows={3} value={edit.text} /></label>)}
              {entry.draft.append && <label>待新增正文
                <textarea readOnly rows={3} value={entry.draft.append} /></label>}
            </details>
          </li>;
        })}
      </ul>
    </section>
  );
}
