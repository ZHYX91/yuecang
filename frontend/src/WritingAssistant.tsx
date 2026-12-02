import { useState } from 'react';
import { api, post } from './api';
import { useWorkbench } from './store';
import { useVisibleEffect } from './visibility';
import type { RecordData } from './types';

export type ModelTarget = { endpoint: string; model: string };

export function configuredModel(config: RecordData): ModelTarget | null {
  const { configured, endpoint, model } = config;
  return configured && typeof endpoint === 'string' && typeof model === 'string'
    ? { endpoint, model }
    : null;
}

export function modelDestination(target: ModelTarget) {
  try {
    return `${new URL(target.endpoint).host}（${target.model}）`;
  } catch {
    return target.model;
  }
}

export function WritingToggle({ config, enabled, toggle }: {
  config: RecordData; enabled: boolean; toggle: (enabled: boolean) => void;
}) {
  const target = configuredModel(config);
  return (
    <div className="writing-toggle">
      <label><input type="checkbox" checked={enabled} disabled={!target}
        onChange={event => toggle(event.target.checked)} /> 边写边润色</label>
      <span className="muted">{target
        ? `开启后，保存时将本次改动的普通正文段落发送至 ${modelDestination(target)}。建议由你采纳。`
        : '在项目设置中配置模型服务后，即可开启。'}</span>
    </div>
  );
}

export type Suggestion = {
  id: string; block_id: string; old_text: string; new_text: string; reason: string; risk: string; stale: boolean;
};

export function useWritingSuggestions(revisionId: string, branchId: string, blockIds: string) {
  const { state } = useWorkbench();
  const scope = [revisionId, branchId, blockIds].join('/');
  const [page, setPage] = useState({ scope, offset: 0 });
  const offset = page.scope === scope ? page.offset : 0;
  const [data, setData] = useState<{ scope: string; offset: number; items: Suggestion[]; total: number; error?: string }>();
  const pending = state.state_counts?.proposals?.pending ?? 0;
  const key = JSON.stringify([scope, offset, state.versions.proposals, pending]);
  useVisibleEffect(() => {
    if (!revisionId || !branchId || !blockIds || !pending) return;
    const controller = new AbortController();
    const query = new URLSearchParams({ branch_id: branchId, block_ids: blockIds, offset: String(offset) });
    void api(`/api/revisions/${revisionId}/writing-suggestions?${query}`, { signal: controller.signal })
      .then(result => {
        if (controller.signal.aborted) return;
        if (offset && offset >= result.total) setPage({ scope, offset: 0 });
        else setData({ scope, offset, items: result.items, total: result.total });
      }).catch(error => {
        if (!controller.signal.aborted) setData({ scope, offset, items: [], total: 0, error: error.message || '无法读取段落建议。' });
      });
    return () => controller.abort();
  }, [key]);
  const current = data?.scope === scope && data.offset === offset && pending ? data : undefined;
  return { items: current?.items || [], total: current?.total || 0, error: current?.error, offset,
    setOffset: (next: number) => setPage({ scope, offset: next }) };
}

export function WritingSuggestion({ item, revisionId, disabled, open, replacement, onReplacement }: {
  item: Suggestion; revisionId: string; disabled: boolean; open: (id: string) => void;
  replacement: string | null; onReplacement: (text: string | null) => void;
}) {
  const { run, busy } = useWorkbench();
  const accept = !disabled && !item.stale && !busy;
  const decide = async (apply: boolean) => {
    const result = await run(apply ? '已将建议保存为新修订。' : '已驳回建议。', () =>
      post(`/api/proposals/${item.id}/decide?compact=true`, {
        decision: apply ? 'accept' : 'reject',
        ...(apply && { expected_revision_id: revisionId }),
        ...(apply && replacement !== null && { replacement }),
      }));
    if (result) {
      onReplacement(null);
      if (apply && result.revision_id) open(result.revision_id);
    }
  };
  return <aside className="writing-suggestion" aria-label="段落润色建议">
    <strong>润色建议</strong> {item.risk === 'high' && <span className="unsaved">高风险，请核对原句</span>}
    <p>原句　{item.old_text || '（在此处插入）'}</p>
    <p>建议　{item.new_text || '（删除所选文字）'}</p>
    <p className="muted">{item.reason}</p>
    {item.stale && <p role="status">原句已改变，请重新审阅。</p>}
    {replacement !== null && <label>调整建议文字<textarea value={replacement} readOnly={!!busy}
      onChange={e => onReplacement(e.target.value)} /></label>}
    <div className="button-row">
      <button className="button small" disabled={!accept} onClick={() => void decide(true)}>
        {replacement === null ? '采纳' : '保存并采纳'}</button>
      <button className="button small" disabled={replacement === null ? !accept : !!busy} onClick={() => onReplacement(replacement === null ? item.new_text : null)}>
        {replacement === null ? '调整后采纳' : '取消调整'}</button>
      <button className="text-button" disabled={!!busy} onClick={() => void decide(false)}>驳回</button>
    </div>
  </aside>;
}
