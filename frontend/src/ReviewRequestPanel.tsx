import { useId, useRef, useState } from 'react';
import { api, post } from './api';
import { useCollection } from './collections';
import { Badge, Issues, Pager, Search, shortId } from './components';
import { useWorkbench } from './store';
import { jobRecoveryRequest, type RecordData } from './types';
import { useVisibleEffect } from './visibility';

type DeliveryJob = { id: string; state: string; error: string | null };
type ReviewRequest = RecordData & {
  id: string;
  provider: 'offline' | 'http';
  status: string;
  delivery_status?: string;
  job?: DeliveryJob | null;
  can_recover_response?: boolean;
  revision_id: string;
};

const offlineStatus: Record<string, string> = { ready: '等待导入响应', completed: '已完成' };
const deliveryStatus: Record<string, string> = {
  unqueued: '任务尚未提交',
  queued: '排队中',
  running: '模型处理中',
  paused: '已暂停',
  cancelled: '已取消',
  failed: '任务失败',
  needs_attention: '结果待核实',
  completed: '已收到响应',
};

export default function ReviewRequestPanel({
  panelId,
  requestId,
  setRequestId,
  openRevision,
}: {
  panelId: string;
  requestId: string;
  setRequestId: (id: string) => void;
  openRevision: (id: string) => void;
}) {
  const { state } = useWorkbench();
  const [loaded, setLoaded] = useState<ReviewRequest>();
  const [failure, setFailure] = useState<{ id: string; message: string }>();
  const [retry, setRetry] = useState(0);
  const [search, setSearch] = useState('');
  const requests = useCollection('review_requests', { search: search.trim() }, 15);
  const request = loaded?.id === requestId ? loaded : undefined;
  const error = failure?.id === requestId ? failure.message : '';
  const headingId = useId();
  useVisibleEffect(() => {
    if (!requestId) return;
    const controller = new AbortController();
    setFailure(undefined);
    void api<ReviewRequest>(`/api/review-requests/${encodeURIComponent(requestId)}`, {
      signal: controller.signal,
    })
      .then((data) => {
        if (!controller.signal.aborted) setLoaded(data);
      })
      .catch((problem: unknown) => {
        if (!controller.signal.aborted) {
          const message = problem instanceof Error ? problem.message : '暂时无法读取审阅请求。';
          setFailure({ id: requestId, message });
        }
      });
    return () => controller.abort();
  }, [requestId, state.versions.review_requests, retry]);
  return (
    <section className="card offline-review" id={panelId} aria-labelledby={headingId}>
      <div className="card-heading">
        <h2 id={headingId}>
          {request?.provider === 'offline'
            ? '离线审阅'
            : request?.provider === 'http'
              ? '模型审阅'
              : '审阅请求'}
        </h2>
        {request?.provider === 'offline' && (
          <button className="button small" onClick={() => downloadRequest(request)}>
            下载请求 JSON
          </button>
        )}
      </div>
      <Search
        value={search}
        onChange={(value) => {
          setSearch(value);
          requests.setPage(0);
        }}
        placeholder="搜索审阅请求或修订编号"
      />
      <label>
        审阅请求
        <select
          aria-label="审阅请求"
          value={requestId}
          onChange={(event) => setRequestId(event.target.value)}
        >
          <option value="">选择审阅请求</option>
          {requests.items.map((item) => (
            <option key={item.id} value={item.id}>
              {state.revisions.find((revision) => revision.id === item.revision_id)?.metadata
                ?.title || '整理稿'}
              {' · '}
              {shortId(item.revision_id)} / {shortId(item.id)} ·{' '}
              {item.provider === 'http' ? '模型审阅' : '离线审阅'}
              {item.status === 'completed' && ' · 已完成'}
            </option>
          ))}
          {requestId && !requests.items.some((item) => item.id === requestId) && (
            <option value={requestId}>{shortId(requestId)}</option>
          )}
        </select>
      </label>
      <Pager
        page={requests.page}
        total={requests.total}
        size={requests.size}
        onChange={requests.setPage}
      />
      <Issues issues={[requests.error, error].filter(Boolean)} />
      {!requestId && !requests.loading && !requests.total && !requests.error && (
        <p className="muted">在整理稿的「AI 校订」中创建请求后，可从这里选择。</p>
      )}
      {requestId && !request && !error && <p role="status">正在读取审阅请求…</p>}
      {error && (
        <button className="button small" onClick={() => setRetry((count) => count + 1)}>
          重新读取请求
        </button>
      )}
      {request?.provider === 'http' && !error && (
        <HttpDelivery request={request} openRevision={openRevision} />
      )}
      {request?.provider === 'offline' && <OfflineRequest key={request.id} request={request} />}
    </section>
  );
}

function BatchHeading({ request }: { request: ReviewRequest }) {
  const batch = request.payload?.batch;
  return (
    <strong>
      共 {batch?.count ?? 1} 片 · 当前第 {batch?.index ?? 1} 片
    </strong>
  );
}

function HttpDelivery({
  request,
  openRevision,
}: {
  request: ReviewRequest;
  openRevision: (id: string) => void;
}) {
  const { run, busy } = useWorkbench();
  const job = request.job;
  const status = request.delivery_status || request.status;
  const uncertain = job?.error === 'external_outcome_unknown' || status === 'needs_attention';
  const retryable = job && ['paused', 'failed', 'needs_attention', 'cancelled'].includes(status);
  const recover = () => {
    if (!job) return;
    const command = jobRecoveryRequest(
      job.id,
      status,
      (message) => window.confirm(message),
      job.error,
    );
    if (command) {
      void run(status === 'paused' ? '模型审阅已继续排队。' : '模型审阅已重新排队。', () =>
        post(command.path, command.body),
      );
    }
  };
  return (
    <>
      <div className="inline-banner warm review-batch">
        <div>
          <BatchHeading request={request} />
          {status === 'unqueued' && <p>此请求没有关联任务。可返回送审稿重新创建模型审阅。</p>}
          {uncertain && <p>请到模型服务核实前次调用结果。重新请求可能再次计费。</p>}
          {status === 'failed' && (
            <p>
              {job?.error === 'ai_provider_changed' || job?.error === 'writing_provider'
                ? '模型设置已变化，或旧请求缺少确认记录。请返回送审稿重新确认服务后发送。'
                : '可重试当前任务，或返回送审稿创建新请求。'}
            </p>
          )}
          {status === 'completed' && <p>审阅返回的建议会列在下方。</p>}
          <div className="button-group">
            {retryable && (
              <button className="button small" disabled={busy > 0} onClick={recover}>
                {uncertain ? '核实后重新请求' : status === 'paused' ? '继续审阅' : '重试审阅'}
              </button>
            )}
            {job && ['queued', 'running', 'paused'].includes(status) && (
              <button
                className="button small"
                disabled={busy > 0}
                onClick={() =>
                  void run('模型审阅已取消。', () => post(`/api/jobs/${job.id}/cancel`))
                }
              >
                取消审阅
              </button>
            )}
            <button className="button small" onClick={() => openRevision(request.revision_id)}>
              打开送审稿
            </button>
          </div>
        </div>
        <span role="status">
          <Badge status={status}>{deliveryStatus[status] || status}</Badge>
        </span>
      </div>
      {request.can_recover_response && (
        <details className="provenance-details">
          <summary>导入已取得的响应</summary>
          <StructuredResponse key={request.id} requestId={request.id} />
        </details>
      )}
    </>
  );
}

function downloadRequest(request: ReviewRequest) {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(request, null, 2)], { type: 'application/json' }),
  );
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = `yuecang-review-${shortId(request.id)}.json`;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function OfflineRequest({ request }: { request: ReviewRequest }) {
  const [showContents, setShowContents] = useState(false);
  return (
    <>
      <div className="inline-banner warm review-batch">
        <div>
          <BatchHeading request={request} />
          <p>每片分别下载请求并导入响应。</p>
        </div>
        <span role="status">
          <Badge status={request.status}>{offlineStatus[request.status] || request.status}</Badge>
        </span>
      </div>
      <details className="provenance-details">
        <summary>本片范围（原始块的 Unicode 码点）</summary>
        {(request.payload?.blocks || []).map((block: RecordData) => (
          <p key={`${block.id}:${block.start || 0}`}>
            块 {shortId(block.id)}：{block.start || 0}–
            {block.end ?? Array.from(block.text || '').length}
            {' / '}
            {block.block_length ?? Array.from(block.text || '').length} 字符
          </p>
        ))}
      </details>
      <details
        className="json-details"
        onToggle={(event) => setShowContents(event.currentTarget.open)}
      >
        <summary>查看请求文本与允许引用的证据</summary>
        {showContents && <pre>{JSON.stringify(request, null, 2)}</pre>}
      </details>
      {request.status !== 'completed' && <StructuredResponse requestId={request.id} />}
    </>
  );
}

function StructuredResponse({ requestId }: { requestId: string }) {
  const { run, busy, notify } = useWorkbench();
  const [responseText, setResponseText] = useState('');
  const readVersion = useRef(0);
  const submitResponse = async () => {
    let response: unknown;
    try {
      response = JSON.parse(responseText);
    } catch {
      notify('响应不是有效的 JSON，请检查引号、逗号和括号。', 'error');
      return;
    }
    ++readVersion.current;
    const result = await run('响应已校验并转为校订提案。', () =>
      post(`/api/review-requests/${requestId}/response`, { response }),
    );
    if (result) setResponseText('');
  };
  const readResponse = async (file: File) => {
    const version = ++readVersion.current;
    try {
      const text = await file.text();
      if (version === readVersion.current) setResponseText(text);
    } catch {
      if (version === readVersion.current) notify('无法读取响应文件。', 'error');
    }
  };
  return (
    <>
      <label>
        导入结构化响应
        <textarea
          className="code-input"
          rows={8}
          value={responseText}
          disabled={busy > 0}
          onChange={(event) => {
            ++readVersion.current;
            setResponseText(event.target.value);
          }}
        />
      </label>
      <p className="field-help">
        corrections 包含 block_id、start/end（Unicode 码点范围）、old_text、new_text、reason 和
        evidence。 坐标从原始块开始计数，证据只可引用本片提供的来源区间。
      </p>
      <div className="button-group">
        <button
          className="button primary"
          disabled={busy > 0 || !responseText.trim()}
          onClick={() => void submitResponse()}
        >
          校验并导入提案
        </button>
        <label className="button file-button">
          从 JSON 文件读取
          <input
            type="file"
            accept=".json,application/json"
            disabled={busy > 0}
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = '';
              if (file) void readResponse(file);
            }}
          />
        </label>
      </div>
    </>
  );
}
