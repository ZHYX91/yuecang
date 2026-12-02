import { memo } from 'react';
import { shortId } from './components';
import { visibleWhitespace } from './editorial';
import type { RecordData } from './types';

export const Provenance = memo(function Provenance({ block, metadata }: { block: RecordData; metadata?: RecordData }) {
  const edges =
    block.provenance ||
    block.sources ||
    block.source_spans ||
    (block.source_id
      ? [{ source_id: block.source_id, block_id: block.source_block_id || block.id }]
      : []);
  const list = Array.isArray(edges) ? edges : [edges];
  return (
    <div className="provenance">
      {list.length ? (
        list.map((edge: any, index: number) => {
          if (metadata?.writing_mode === 'original' && edge.actor === 'user' && edge.kind === 'authored') {
            return <span key={index} title={JSON.stringify(edge)}>
              作者自写{metadata.author && ` · ${metadata.author}`}
              {` · 字符 ${edge.output_start}–${edge.output_end}`}
            </span>;
          }
          return (
            <span key={index} title={JSON.stringify(edge)}>
              {edge.kind === 'edit' ||
              edge.kind === 'authored' ||
              edge.operation === 'edit' ||
              edge.type === 'manual'
                ? actorLabel(edge.actor, edge.creative)
                : '来源'}{' '}
              ·{' '}
              {edge.source_name || shortId(edge.source_id || edge.source?.source_id || edge.block_id)}
              {(edge.start ?? edge.source?.start) !== undefined
                ? ` / ${edge.start ?? edge.source?.start}–${edge.end ?? edge.source?.end}`
                : ''}
            </span>
          );
        })
      ) : (
        <span>此内容的来源信息请查看修订记录</span>
      )}
      {block.source_edition_ranges?.length > 0 && (
        <details>
          <summary>选材时的来源版本</summary>
          {block.source_edition_ranges.map((range: RecordData) => (
            <p
              key={`${range.source_id}:${range.block_id}:${range.start}:${range.end}:${range.edition_id}`}
            >
              {metadata?.source_editions?.[range.edition_id]?.label || shortId(range.edition_id)} · 来源{' '}
              {shortId(range.source_id)} · 块 {shortId(range.block_id)} · 字符 {range.start}–
              {range.end}
            </p>
          ))}
        </details>
      )}
    </div>
  );
});

function actorLabel(actor?: string, creative?: boolean) {
  if (actor === 'user-adjusted-ai-creative') return '人工调整的 AI 扩写（创作）';
  if (actor === 'user-adjusted-ai') return '人工调整的 AI 建议';
  if (creative || actor?.includes('creative')) return 'AI 扩写（创作）';
  if (actor?.startsWith('ai-')) return '已采纳 AI 建议';
  if (actor === 'merge' || actor === 'merge-approved') return '分支合并';
  return '人工编辑';
}
export const BlockChanges = memo(function BlockChanges({ changes, blockId }: { changes: RecordData[]; blockId: string }) {
  const relevant = changes.filter((row) => {
    const p = row.payload || {};
    return (
      p.output_block === blockId ||
      (p.type === 'move_block' && p.block_id === blockId) ||
      (p.output_blocks || []).includes(blockId)
    );
  });
  if (!relevant.length) return null;
  return (
    <details className="editorial-history">
      <summary>查看此块本次改动</summary>
      {relevant.map((row) => (
        <div key={row.id}>
          <strong>{actorLabel(row.actor, row.payload?.creative)}</strong>
          {
            (
              {
                join_blocks: ' · 合并相邻段落',
                split_block: ' · 拆分段落',
                insert_block: ' · 新增自写段落',
                insert_source: ' · 插入来源段落',
                move_block: ' · 移动段落',
                restore_block: ' · 恢复历史块',
                reinsert_block: ' · 恢复已删除的块',
              } as Record<string, string>
            )[row.payload?.type as string]
          }
          {row.payload?.start !== undefined && (
            <small>
              {' '}
              · 字符 {row.payload.start}–{row.payload.end}
            </small>
          )}
          {typeof row.payload?.old_text === 'string' && (
            <p>
              原文 <del>{visibleWhitespace(row.payload.old_text) || '（空）'}</del>
            </p>
          )}
          {typeof row.payload?.text === 'string' && (
            <p>
              改为 <ins>{visibleWhitespace(row.payload.text) || '（空）'}</ins>
            </p>
          )}
        </div>
      ))}
    </details>
  );
});
