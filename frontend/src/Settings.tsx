import { useState } from 'react';
import { post } from './api';
import { Issues, JsonDetails, SectionHeading, bytes } from './components';
import { useWorkbench } from './store';
import type { RecordData } from './types';

const mebibyte = 1024 ** 2;

export default function Settings() {
  const { state, run, busy, notify } = useWorkbench();
  const ai = state.settings.ai || {};
  const [fieldEndpoint, setEndpoint] = useState<string>();
  const [fieldModel, setModel] = useState<string>();
  const [fieldBudget, setBudget] = useState<string>();
  const [fieldMaxTokens, setMaxTokens] = useState<string>();
  const endpoint: string = fieldEndpoint ?? ai.endpoint ?? '';
  const model = fieldModel ?? ai.model ?? '';
  const budget = fieldBudget ?? String(ai.token_budget ?? 20000);
  const maxTokens = fieldMaxTokens ?? String(ai.max_output_tokens ?? 3000);
  const [keyInput, setKeyInput] = useState<{ endpoint: string; value: string }>();
  const key = keyInput && keyInput.endpoint === endpoint.trim() ? keyInput.value : '';
  const [removeKeyFor, setRemoveKeyFor] = useState<string>();
  const clearKey = !!ai.has_api_key && removeKeyFor === endpoint.trim();
  const [cacheResult, setCacheResult] = useState<RecordData | null>(null);
  const [backupId, setBackupId] = useState('');
  const [fieldTemporary, setTemporary] = useState<string>();
  const [fieldMinimum, setMinimum] = useState<string>();
  const storageSettings = state.settings.storage || {};
  const temporary =
    fieldTemporary ?? String((storageSettings.temporary_bytes ?? 2048 * mebibyte) / mebibyte);
  const minimum =
    fieldMinimum ?? String((storageSettings.minimum_free_bytes ?? 256 * mebibyte) / mebibyte);
  const endpointChanged = endpoint.trim() !== (ai.endpoint ?? '');
  const storage = state.storage;
  return (
    <>
      <SectionHeading title="项目设置" description="配置模型服务、空间预算与项目备份。" />
      <div className="settings-layout">
        <section className="card settings-card">
          <div className="card-heading">
            <h2>模型服务</h2>
          </div>
          <p className="muted">
            手动发起模型审阅时发送所选范围及其证据。开启“边写边润色”后，保存时发送本次新增或改动的普通正文段落。你也可以手动整理和使用离线审阅。
          </p>
          <form
            className="stack-form"
            onSubmit={async (event) => {
              event.preventDefault();
              const changes = {
                ...(fieldEndpoint !== undefined || key || clearKey
                  ? { endpoint: endpoint.trim() }
                  : {}),
                ...(fieldModel !== undefined ? { model: model.trim() } : {}),
                ...(fieldBudget !== undefined ? { token_budget: Number(budget) } : {}),
                ...(fieldMaxTokens !== undefined ? { max_output_tokens: Number(maxTokens) } : {}),
                ...(clearKey ? { api_key: '' } : key ? { api_key: key } : {}),
              };
              const saved = await run('模型设置已保存。', () =>
                post('/api/settings', { ai: changes }),
              );
              if (saved) {
                setEndpoint(undefined);
                setModel(undefined);
                setBudget(undefined);
                setMaxTokens(undefined);
                setKeyInput(undefined);
                setRemoveKeyFor(undefined);
              }
            }}
          >
            <label>
              服务地址
              <input
                type="url"
                value={endpoint}
                onChange={(event) => {
                  setEndpoint(event.target.value);
                  setKeyInput(undefined);
                  setRemoveKeyFor(undefined);
                }}
                placeholder="https://服务地址/v1/chat/completions"
                autoComplete="off"
                disabled={busy > 0}
              />
            </label>
            <label>
              模型名称
              <input
                value={model}
                onChange={(event) => setModel(event.target.value)}
                placeholder="提供方的模型标识"
                autoComplete="off"
                disabled={busy > 0}
              />
            </label>
            <label>
              API 密钥
              <input
                type="password"
                value={key}
                onChange={(event) =>
                  setKeyInput({ endpoint: endpoint.trim(), value: event.target.value })
                }
                placeholder={
                  ai.has_api_key && !endpointChanged ? '留空保留已保存的密钥' : '按服务要求输入密钥'
                }
                autoComplete="new-password"
                disabled={busy > 0 || clearKey}
                aria-describedby="model-key-help"
              />
            </label>
            <p className="field-help" id="model-key-help">
              {ai.has_api_key ? '已保存的服务地址有密钥。' : '已保存的服务地址没有密钥。'}
              {endpointChanged && ' 更改地址时请重新输入该服务的密钥，或留空使用无需密钥的服务。'}
            </p>
            {ai.has_api_key && !endpointChanged && (
              <label className="checkbox-label">
                <input
                  type="checkbox"
                  checked={clearKey}
                  disabled={busy > 0}
                  onChange={(event) => {
                    setRemoveKeyFor(event.target.checked ? endpoint.trim() : undefined);
                    if (event.target.checked) setKeyInput(undefined);
                  }}
                />
                移除已保存密钥
              </label>
            )}
            <div className="form-row">
              <label>
                单次请求 token 预算
                <input
                  type="number"
                  min="1"
                  step="1"
                  required
                  disabled={busy > 0}
                  value={budget}
                  onChange={(event) => setBudget(event.target.value)}
                />
              </label>
              <label>
                单次最大输出 token
                <input
                  type="number"
                  min="1"
                  step="1"
                  required
                  disabled={busy > 0}
                  value={maxTokens}
                  onChange={(event) => setMaxTokens(event.target.value)}
                />
              </label>
            </div>
            <p className="field-help">
              长书自动分片，每片分别受此预算限制。全书用量按请求累加，此设置不是总费用上限。
            </p>
            <button className="button primary" disabled={busy > 0}>
              保存模型设置
            </button>
          </form>
        </section>
        <div>
          <section className="card settings-card">
            <h2>项目存储</h2>
            {state.project?.path && <p className="export-path">{state.project.path}</p>}
            <div className="storage-grid">
              <div>
                <span>已存内容对象</span>
                <strong>
                  {bytes(storage.object_bytes ?? storage.objects_bytes ?? storage.used_bytes)}
                </strong>
              </div>
              <div>
                <span>临时空间预留</span>
                <strong>{bytes(storage.reserved_bytes)}</strong>
              </div>
              <div>
                <span>卷剩余空间</span>
                <strong>
                  {storage.free_bytes !== undefined ? bytes(storage.free_bytes) : '待统计'}
                </strong>
              </div>
            </div>
            <form
              className="stack-form"
              onSubmit={async (event) => {
                event.preventDefault();
                const temporaryBytes = Number(temporary) * mebibyte;
                const minimumBytes = Number(minimum) * mebibyte;
                if (
                  ![temporaryBytes, minimumBytes].every(
                    (value) => Number.isSafeInteger(value) && value >= 0,
                  )
                ) {
                  notify('请输入可精确换算为字节的非负空间预算。', 'error');
                  return;
                }
                const saved = await run('空间预算已保存。', () =>
                  post('/api/settings', {
                    storage: {
                      ...(fieldTemporary !== undefined ? { temporary_bytes: temporaryBytes } : {}),
                      ...(fieldMinimum !== undefined ? { minimum_free_bytes: minimumBytes } : {}),
                    },
                  }),
                );
                if (saved) {
                  setTemporary(undefined);
                  setMinimum(undefined);
                }
              }}
            >
              <div className="form-row">
                <label>
                  临时空间预算（MiB）
                  <input
                    type="number"
                    min="0"
                    step="any"
                    required
                    value={temporary}
                    disabled={busy > 0}
                    onChange={(event) => setTemporary(event.target.value)}
                  />
                </label>
                <label>
                  最低卷剩余空间（MiB）
                  <input
                    type="number"
                    min="0"
                    step="any"
                    required
                    value={minimum}
                    disabled={busy > 0}
                    onChange={(event) => setMinimum(event.target.value)}
                  />
                </label>
              </div>
              <p className="field-help">超过临时预算或将使磁盘低于剩余空间下限的写入会停止。</p>
              <button
                className="button"
                disabled={busy > 0 || (fieldTemporary === undefined && fieldMinimum === undefined)}
              >
                保存空间预算
              </button>
            </form>
            <p className="muted">
              原件、人工整理稿和已导出成果保留。清理仅处理可重建缓存与已结束任务的临时文件。
            </p>
            <button
              className="button"
              disabled={busy > 0}
              onClick={async () => {
                const data = await run('', () => post('/api/maintenance/cache'));
                if (data) setCacheResult(data);
              }}
            >
              整理临时文件与缓存
            </button>
            {cacheResult && (
              <>
                <p className="field-help" role="status">
                  已清理 {cacheResult.deleted_objects ?? 0} 个缓存对象和{' '}
                  {cacheResult.deleted_temporary ?? 0} 项临时内容，合计{' '}
                  {bytes(cacheResult.deleted_bytes)}。
                </p>
                {cacheResult.partial_error && <Issues issues={[cacheResult.partial_error]} />}
                <JsonDetails title="查看缓存维护结果" value={cacheResult} />
              </>
            )}
          </section>
          <section className="card settings-card">
            <h2>项目备份</h2>
            <p className="muted">
              保存可整体恢复的项目副本，包括来源、修订、依据和已登记导出。模型密钥需在恢复后重新配置。
            </p>
            <button
              className="button primary"
              disabled={busy > 0}
              onClick={async () => {
                const data = await run('备份任务已提交，进度见任务中心。', () =>
                  post('/api/maintenance/backup'),
                );
                if (data) setBackupId(data.job?.id || '');
              }}
            >
              创建项目备份
            </button>
            {backupId && (
              <p className="export-path" role="status">
                备份任务 <code>{backupId}</code>。完成后在任务中心查看快照路径。
              </p>
            )}
          </section>
        </div>
      </div>
    </>
  );
}
