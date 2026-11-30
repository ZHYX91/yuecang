import { useEffect, useState } from 'react';
import { api, post } from './api';
import { Issues, shortId } from './components';
import { useWorkbench } from './store';
import { characterLength, textOf, type Revision, type RevisionFocus } from './types';

interface Note {
  id: string;
  revision_id: string;
  block_id: string;
  start: number;
  end: number;
  state: 'open' | 'resolved';
  body: string;
  anchors: { source_id: string; block_id: string; start: number; end: number; role: string }[];
}
interface Term {
  id: string;
  spelling: string;
  preferred: string;
}

export default function EditorialRecords({
  revision,
  branch,
  disabled,
  canNavigate,
  range,
  locate,
  openRevision,
}: {
  revision: Revision;
  branch: string;
  disabled: boolean;
  canNavigate: boolean;
  range: RevisionFocus | null;
  locate: (focus: RevisionFocus) => void;
  openRevision: (id: string, focus: RevisionFocus) => void;
}) {
  const { run, state } = useWorkbench();
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<{ notes: Note[]; terms: Term[] } | null>(null);
  const [error, setError] = useState('');
  const [body, setBody] = useState('');
  const [spelling, setSpelling] = useState('');
  const [preferred, setPreferred] = useState('');
  const [filter, setFilter] = useState('open');
  useEffect(() => {
    if (!open || !branch) return;
    const controller = new AbortController();
    setError('');
    void api<{ notes: Note[]; terms: Term[] }>(
      `/api/revisions/${revision.id}/editorial-records?branch_id=${encodeURIComponent(branch)}`,
      { signal: controller.signal },
    )
      .then((result) => {
        if (!controller.signal.aborted) setData(result);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      });
    return () => controller.abort();
  }, [revision.id, branch, open, state.event_id]);
  const blockNumber = (revision.blocks || []).findIndex((b) => b.id === range?.blockId) + 1;
  const selection = (range?.end ?? 0) > (range?.start ?? 0);
  const start = selection ? range!.start! : 0;
  const end = selection
    ? range!.end!
    : blockNumber
      ? characterLength(textOf(revision.blocks![blockNumber - 1]))
      : 0;
  const write = (path: string, payload: object) =>
    run('', () =>
      post(`/api/branches/${branch}/${path}`, { expected_revision_id: revision.id, ...payload }),
    );
  return (
    <details className="editorial-records" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>疑难批注与本书术语表</summary>
      {open && (
        <div className="stack">
          <Issues issues={error ? [error] : []} />
          <h3>疑难批注</h3>
          <p>
            {blockNumber
              ? `第 ${blockNumber} 块 · ${selection ? '选区' : '整块'} · 字符 ${start}–${end}`
              : '先在正文点选位置或选中要批注的文字。'}
          </p>
          <label>
            批注内容
            <textarea value={body} maxLength={4000} onChange={(e) => setBody(e.target.value)} />
          </label>
          <button
            type="button"
            className="button small"
            disabled={disabled || !blockNumber || !body.trim()}
            onClick={async () => {
              if (await write('reading-notes', { block_id: range?.blockId, start, end, body }))
                setBody('');
            }}
          >
            添加批注
          </button>
          <label>
            批注状态
            <select value={filter} onChange={(e) => setFilter(e.target.value)}>
              <option value="open">待核</option>
              <option value="resolved">已解决</option>
              <option value="all">全部</option>
            </select>
          </label>
          {data && !data.notes.some((note) => filter === 'all' || note.state === filter) && (
            <p className="muted">此状态下没有批注。</p>
          )}
          <ul className="editorial-notes">
            {data?.notes
              .filter((note) => filter === 'all' || note.state === filter)
              .map((note) => {
                const i = (revision.blocks || []).findIndex((b) => b.id === note.block_id);
                return (
                  <li key={note.id}>
                    <p>{note.body}</p>
                    <small>
                      {note.state === 'open' ? '待核' : '已解决'} · 创建于修订{' '}
                      {shortId(note.revision_id)} · 字符 {note.start}–{note.end}
                    </small>
                    {note.anchors.length > 0 && (
                      <details>
                        <summary>{note.anchors.length} 处来源范围</summary>
                        <ul>
                          {note.anchors.map((a, index) => (
                            <li key={index}>
                              来源 {shortId(a.source_id)} · 块 {shortId(a.block_id)} · {a.start}–
                              {a.end}
                            </li>
                          ))}
                        </ul>
                      </details>
                    )}
                    <div className="button-group">
                      {i >= 0 ? (
                        <button
                          type="button"
                          className="text-button"
                          onClick={() =>
                            locate({ blockId: note.block_id, start: note.start, end: note.end })
                          }
                        >
                          定位第 {i + 1} 块
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="text-button"
                          disabled={!canNavigate}
                          onClick={() => openRevision(note.revision_id, {
                            blockId: note.block_id, start: note.start, end: note.end,
                          })}
                        >
                          查看批注原修订
                        </button>
                      )}
                      <button
                        type="button"
                        className="button small"
                        disabled={disabled}
                        onClick={() =>
                          void write('reading-notes/' + note.id, {
                            state: note.state === 'open' ? 'resolved' : 'open',
                          })
                        }
                      >
                        {note.state === 'open' ? '标为已解决' : '重新待核'}
                      </button>
                    </div>
                  </li>
                );
              })}
          </ul>
          <h3>本书术语表</h3>
          <p>收录要保留的专名、异体字，或指定推荐写法。导出检查会标出待核词形。</p>
          <label>
            收录词形
            <input value={spelling} maxLength={80} onChange={(e) => setSpelling(e.target.value)} />
          </label>
          <label>
            推荐写法（留空表示保留原写法）
            <input
              value={preferred}
              maxLength={80}
              onChange={(e) => setPreferred(e.target.value)}
            />
          </label>
          <button
            type="button"
            className="button small"
            disabled={disabled || !spelling.trim() || spelling.trim() === preferred.trim()}
            onClick={async () => {
              if (await write('terms', { spelling, preferred })) {
                setSpelling('');
                setPreferred('');
              }
            }}
          >
            添加词条
          </button>
          <ul>
            {data?.terms.map((term) => (
              <li key={term.id}>
                {term.spelling} · {term.preferred ? '推荐写作 ' + term.preferred : '保留原写法'}{' '}
                <button
                  type="button"
                  className="text-button"
                  disabled={disabled}
                  onClick={() => void write('terms/' + term.id + '/remove', {})}
                >
                  移除词条
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </details>
  );
}
