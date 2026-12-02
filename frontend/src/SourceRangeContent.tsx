import { useMemo, useState } from 'react';
import { Issues } from './components';
import { SourceResource } from './SourceResource';
import {
  readSourceSpans,
  sourcePreviewLength,
  type SourceRangePreview,
  type SourceRangeRequest,
} from './sourceSpans';
import { useVisibleEffect } from './visibility';

export function useSourceRangePreviews(spans: SourceRangeRequest[], enabled = true) {
  const [response, setResponse] = useState<{
    spans: SourceRangeRequest[];
    previews?: SourceRangePreview[];
    error?: string;
  }>();
  const [attempt, setAttempt] = useState(0);
  const current = response?.spans === spans ? response : undefined;

  useVisibleEffect(() => {
    if (!enabled || !spans.length || current?.previews) return;
    const controller = new AbortController();
    void readSourceSpans(spans, { signal: controller.signal, previewLimit: sourcePreviewLength })
      .then((previews) => {
        if (!controller.signal.aborted) setResponse({ spans, previews });
      })
      .catch((error) => {
        if (!controller.signal.aborted) setResponse({ spans, error: error.message });
      });
    return () => controller.abort();
  }, [spans, enabled, attempt]);

  return {
    previews: current?.previews,
    error: current?.error,
    retry: () => {
      setResponse(undefined);
      setAttempt((previous) => previous + 1);
    },
  };
}

export function SourceRangeReadStatus({ error, retry }: { error?: string; retry: () => void }) {
  if (!error) return <p role="status">正在读取原文…</p>;
  return (
    <>
      <Issues issues={[error]} />
      <button type="button" className="button small" onClick={retry}>
        重试读取原文
      </button>
    </>
  );
}

export function SourceRangeContent({ preview }: { preview: SourceRangePreview }) {
  const { source_id, block_id, start, end } = preview;
  const [offset, setOffset] = useState(preview.preview_start);
  const spans = useMemo(
    () => (offset === start ? [] : [{ source_id, block_id, start, end, preview_start: offset }]),
    [source_id, block_id, start, end, offset],
  );
  const { previews, error, retry } = useSourceRangePreviews(spans);
  const current = offset === start ? preview : previews?.[0];
  const resources = (preview.resources || []).filter((resource) => resource.sha256);
  const single = preview.resource;
  if (
    single?.sha256 &&
    !resources.some(
      (resource) => resource.sha256 === single.sha256 && resource.name === single.name,
    )
  ) {
    resources.push(single);
  }
  const windowEnd = Math.min(offset + sourcePreviewLength, end);

  return (
    <>
      {current ? (
        <pre>{current.text || '（无文字）'}</pre>
      ) : (
        <SourceRangeReadStatus {...{ error, retry }} />
      )}
      {preview.preview_end < end && (
        <div className="button-group">
          <button
            type="button"
            className="button small"
            disabled={offset === start}
            onClick={() => setOffset(Math.max(start, offset - sourcePreviewLength))}
          >
            上一段原文
          </button>
          <small>
            当前显示字符 {offset}–{windowEnd}
          </small>
          <button
            type="button"
            className="button small"
            disabled={windowEnd === end}
            onClick={() => setOffset(windowEnd)}
          >
            下一段原文
          </button>
        </div>
      )}
      {resources.map((resource, index) => (
        <SourceResource
          key={resource.sha256 + ':' + index}
          sourceId={source_id}
          resource={resource}
        />
      ))}
    </>
  );
}
