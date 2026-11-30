import { useEffect, useRef, useState } from 'react';
import { api, ApiError } from './api';
import { Issues } from './components';
import type { RecordData } from './types';
import './editorial-tools.css';

export default function TxtLayoutPreview({
  encoding,
  disabled,
  onImport,
}: {
  encoding: string;
  disabled: boolean;
  onImport: (file: File, layout: string) => Promise<boolean>;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [mode, setMode] = useState('paragraphs');
  const [index, setIndex] = useState(0);
  const [typed, setTyped] = useState('1');
  const [result, setResult] = useState<RecordData | null>(null);
  const [error, setError] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const [loaded, setLoaded] = useState<{
    file: File;
    encoding: string;
    token: string;
    first: RecordData;
  } | null>(null);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoaded(null);
    setResult(null);
    setError('');
    if (!file) return;
    if (file.size > 16 * 1024 * 1024) {
      setError('分段预览支持 16 MiB 以内的 TXT。较大文件可在导入选项选择分段方式后直接导入。');
      return;
    }
    const body = new FormData();
    body.append('files', file);
    body.append('encoding', encoding);
    void api('/api/imports/txt-preview', { method: 'POST', body, signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted)
          setLoaded({ file, encoding, token: data.preview_id, first: data });
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      });
    return () => controller.abort();
  }, [file, encoding, retry]);
  useEffect(() => {
    if (!loaded || loaded.file !== file || loaded.encoding !== encoding) return;
    setError('');
    setResult(null);
    if (mode === 'paragraphs' && index === 0) {
      setResult(loaded.first);
      return;
    }
    const controller = new AbortController();
    void api(`/api/imports/txt-preview/${loaded.token}`, {
      method: 'POST',
      body: JSON.stringify({ txt_layout: mode, block_index: index }),
      signal: controller.signal,
    })
      .then((data) => {
        if (!controller.signal.aborted) setResult(data);
      })
      .catch((e) => {
        if (controller.signal.aborted) return;
        if (e instanceof ApiError && e.code === 'txt_preview_expired') setRetry((n) => n + 1);
        else setError(e.message);
      });
    return () => controller.abort();
  }, [file, loaded, mode, index, encoding]);
  const reset = () => {
    setIndex(0);
    setTyped('1');
  };
  return (
    <details className="txt-layout-preview">
      <summary>预览 TXT 分段后导入</summary>
      <div className="option-grid">
        <label>
          TXT 文件
          <input
            ref={input}
            type="file"
            accept=".txt,text/plain"
            aria-label="预览分段的 TXT 文件"
            onChange={(e) => {
              setFile(e.target.files?.[0] || null);
              reset();
            }}
          />
        </label>
        <label>
          分段方式
          <select
            aria-label="分段方式"
            value={mode}
            onChange={(e) => {
              setResult(null);
              setMode(e.target.value);
              reset();
            }}
          >
            <option value="paragraphs">按空行分段</option>
            <option value="lines">每个非空行作为一段</option>
            <option value="inspect_breaks">按空行分段并检查疑似排版断行</option>
          </select>
        </label>
      </div>
      {file && (
        <>
          <form
            className="find-form"
            onSubmit={(e) => {
              e.preventDefault();
              const n = Number(typed);
              if (Number.isSafeInteger(n) && n >= 1) {
                setIndex(n - 1);
              }
            }}
          >
            <label>
              查看第几块附近
              <input
                type="number"
                min="1"
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
              />
            </label>
            <button className="button small">跳到该处</button>
          </form>
          {error ? (
            <Issues issues={[error]} />
          ) : !result ? (
            <p role="status">正在按所选方式预览…</p>
          ) : (
            <>
              <p>
                {file.name} · {result.encoding} · 共 {result.count} 个块
                {result.ambiguous ? ' · 编码有歧义，请核对显示文字' : ''}
              </p>
              <div className="txt-layout-columns">
                <div>
                  <h4>所选位置的原文</h4>
                  <pre>{result.original || '（空文件）'}</pre>
                </div>
                <div>
                  <h4>分块结果（含开头两块）</h4>
                  <ol>
                    {result.items.map((item: RecordData) => {
                      const chars = Array.from(item.text as string);
                      let cursor = 0;
                      const pieces: (string | React.JSX.Element)[] = [];
                      for (const cut of item.breaks) {
                        pieces.push(
                          chars.slice(cursor, cut.start).join(''),
                          <mark key={cut.start} title="疑似排版断行">
                            ↵
                          </mark>,
                        );
                        cursor = cut.end;
                      }
                      pieces.push(chars.slice(cursor).join(''));
                      return (
                        <li value={item.index + 1} key={item.index}>
                          <small>{item.type === 'heading' ? '标题' : '正文'}</small>
                          <pre>{pieces}</pre>
                        </li>
                      );
                    })}
                  </ol>
                </div>
              </div>
              {mode === 'inspect_breaks' && (
                <p>↵ 标出待核换行；原文按现状导入，可在整理稿中选择“修复断行”。</p>
              )}
              <button
                className="button primary"
                disabled={disabled || !result.count}
                onClick={async () => {
                  if (await onImport(file, mode)) {
                    setFile(null);
                    reset();
                    if (input.current) input.current.value = '';
                  }
                }}
              >
                按预览方式导入
              </button>
            </>
          )}
        </>
      )}
    </details>
  );
}
