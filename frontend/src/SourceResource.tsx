import { useState } from 'react';
import type { RecordData } from './types';

export function SourceResource({ sourceId, resource }: { sourceId: string; resource: RecordData }) {
  const [open, setOpen] = useState(false);
  const url = `/api/sources/${encodeURIComponent(sourceId)}/resources/${encodeURIComponent(resource.sha256)}`;
  const raster = resource.mime
    ? ['image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/bmp'].includes(resource.mime)
    : /\.(png|jpe?g|gif|webp|bmp)$/i.test(resource.name || '');
  return (
    <div className="source-resource">
      <div className="button-group">
        {raster && (
          <button className="text-button" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? '收起原图' : '核对原图'}
          </button>
        )}
        <a href={url} download>
          {resource.name || '下载来源资源'}
        </a>
      </div>
      {raster && open && (
        <img src={url} alt={resource.name || '来源原图，用于核对提取内容'} loading="lazy" />
      )}
    </div>
  );
}
