import { api } from './api';
import { nameOf, type RecordData, type SelectedSpan } from './types';

export interface SourceRangeRequest {
  source_id: string;
  block_id: string;
  start?: number;
  end?: number;
  preview_start?: number;
}

export type SourceRange = Required<Omit<SourceRangeRequest, 'preview_start'>>;

export interface SourceRangePreview extends SourceRange, Omit<SelectedSpan, keyof SourceRange> {
  number: number;
  text_length: number;
  preview_start: number;
  preview_end: number;
  source_metadata?: RecordData;
  resource?: RecordData;
  resources?: RecordData[];
}

export const sourcePreviewLength = 4096;
export const sourceSelectionPreviewLength = 131;

export async function readSourceSpans(
  spans: SourceRangeRequest[],
  { signal, previewLimit }: { signal?: AbortSignal; previewLimit?: number } = {},
): Promise<SourceRangePreview[]> {
  // Capped requests can be split by their maximum response size before reading any blocks.
  const batchSize =
    previewLimit && previewLimit > 0
      ? Math.max(1, Math.min(100, Math.floor((256 * 1024) / previewLimit)))
      : 100;
  const results: SourceRangePreview[] = [];
  for (let index = 0; index < spans.length; index += batchSize) {
    signal?.throwIfAborted();
    const { spans: batch } = await api<{ spans: SourceRangePreview[] }>(
      '/api/source-spans/preview',
      {
        method: 'POST',
        body: JSON.stringify({
          spans: spans
            .slice(index, index + batchSize)
            .map(({ source_id, block_id, start, end, preview_start }) => ({
              source_id,
              block_id,
              start,
              end,
              preview_start,
            })),
          ...(previewLimit === undefined ? {} : { preview_limit: previewLimit }),
        }),
        signal,
      },
    );
    results.push(...batch);
  }
  return results;
}

export function sourceSpanName(preview: SourceRangePreview): string {
  return nameOf({
    id: preview.source_id,
    name: preview.source_name,
    metadata: preview.source_metadata,
  });
}

export function sourceSpanSelection(preview: SourceRangePreview): SelectedSpan {
  const { source_id, block_id, start, end, text, type } = preview;
  return {
    source_id,
    block_id,
    start,
    end,
    text: Array.from(text).slice(0, sourceSelectionPreviewLength).join(''),
    source_name: sourceSpanName(preview),
    type,
  };
}
