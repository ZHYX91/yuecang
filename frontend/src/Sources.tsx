import { Screen, useVisibleEffect } from './visibility';
import { useRef, useState } from 'react';
import { api, post } from './api';
import {
  Badge,
  Empty,
  Icon,
  JsonDetails,
  Issues,
  Pager,
  Search,
  SectionHeading,
  bytes,
} from './components';
import { useCollection } from './collections';
import { SourcePanel } from './SourcePanel';
import OrganizationPanel from './OrganizationPanel';
import TxtLayoutPreview from './TxtLayoutPreview';
import { useWorkbench } from './store';
import {
  derivationOf,
  encodingOptions,
  fileNameOf,
  nameOf,
  type RecordData,
  type RevisionFocus,
  type SelectedSpan,
} from './types';

export default function Sources({
  selected,
  focus,
  setSelected,
  selections,
  add,
  remove,
  openWorkspace,
}: {
  selected: string;
  focus?: RevisionFocus | null;
  setSelected: (id: string) => void;
  selections: SelectedSpan[];
  add: (spans: SelectedSpan[]) => void;
  remove: (key: string) => void;
  openWorkspace: () => void;
}) {
  const { state, run, busy, notify, remember } = useWorkbench();
  const [query, setQuery] = useState('');
  const [organizing, setOrganizing] = useState(false);
  const [organizationIds, setOrganizationIds] = useState<string[]>([]);
  const [dragging, setDragging] = useState(false);
  const [analysis, setAnalysis] = useState<{ sourceId: string; result: RecordData } | null>(null);
  const [encoding, setEncoding] = useState('auto');
  const [txtLayout, setTxtLayout] = useState('paragraphs');
  const [converter, setConverter] = useState('auto');
  const [ocr, setOcr] = useState(false);
  const importing = useRef(false);
  const [importOptions, setImportOptions] = useState<RecordData | null>(null);
  const [optionsError, setOptionsError] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const preview = useRef<HTMLElement>(null);
  const showPreview = (id: string) => {
    setSelected(id);
    preview.current?.focus();
  };
  useVisibleEffect(() => {
    if (importOptions) return;
    const controller = new AbortController();
    void api('/api/import-options', { signal: controller.signal })
      .then(setImportOptions)
      .catch((error) => {
        if (error.name !== 'AbortError') setOptionsError(error.message);
      });
    return () => controller.abort();
  }, []);
  const pagination = useCollection('sources', { search: query.trim() }, 15);
  const candidates = (state.candidates || []).filter(
    (item: RecordData) =>
      item.source_id === selected &&
      item.other_source_id &&
      ['exact_text', 'related_content'].includes(item.kind),
  );
  const analyzeSelected = async () => {
    const result = await run('', () => post(`/api/sources/${selected}/analyze`));
    if (result) {
      setAnalysis({ sourceId: selected, result });
      notify(
        result.suggestions
          ? '来源分析已完成，请查看相关来源与范围建议。'
          : '分析任务已提交，结果将在任务中心更新。',
        'success',
      );
    }
  };
  const importFiles = async (
    files: FileList | File[] | null,
    layout = txtLayout,
    enableOcr = ocr,
  ) => {
    if (!files?.length || busy > 0 || importing.current) return false;
    if (files.length > 100) {
      notify('单次最多导入 100 个文件，请分批选择。', 'error');
      return false;
    }
    if (Array.from(files).some((file) => file.size > 256 * 1024 * 1024)) {
      notify('有文件超过 256 MiB 的单文件上限，请调整本批文件。', 'error');
      return false;
    }
    importing.current = true;
    const form = new FormData();
    Array.from(files).forEach((file) => form.append('files', file));
    form.append('encoding', encoding);
    form.append('doc_converter', converter);
    if (enableOcr) form.append('ocr', 'true');
    if (layout !== 'paragraphs') form.append('txt_layout', layout);
    try {
      const result = await run(`${files.length} 个文件已提交，提取状态会自动更新。`, () =>
        api('/api/imports', { method: 'POST', body: form }),
      );
      return !!result;
    } finally {
      importing.current = false;
    }
  };
  return (
    <>
      <SectionHeading
        title="来源与导入"
        actions={
          <button
            className="button primary"
            disabled={busy > 0}
            onClick={() => input.current?.click()}
          >
            <Icon name="plus" />
            导入文件
          </button>
        }
      />
      <input
        ref={input}
        type="file"
        multiple
        hidden
        aria-label="导入来源文件"
        onChange={(event) => {
          const files = Array.from(event.currentTarget.files || []);
          event.currentTarget.value = '';
          void importFiles(files);
        }}
      />
      <div
        className={`import-strip ${dragging ? 'dragging' : ''}`}
        onDragOver={(event) => {
          event.preventDefault();
          event.dataTransfer.dropEffect = busy > 0 ? 'none' : 'copy';
          if (busy === 0) setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          void importFiles(event.dataTransfer.files);
        }}
      >
        <div className="import-icon">
          <Icon name="upload" size={25} />
        </div>
        <div>
          <strong>
            将文件拖到这里，或
            <button
              className="text-button"
              disabled={busy > 0}
              onClick={() => input.current?.click()}
            >
              选择文件
            </button>
          </strong>
          <p>TXT、Markdown、EPUB、DOC、DOCX、PDF、图片 · 原件与处理结果分别保存</p>
        </div>
      </div>
      <details className="import-options">
        <summary>导入选项 · 编码、DOC 转换与 OCR</summary>
        <div className="option-grid">
          <label>
            TXT / Markdown 编码
            <select
              aria-label="导入文本编码"
              value={encoding}
              onChange={(event) => setEncoding(event.target.value)}
              disabled={busy > 0}
            >
              {(importOptions?.encodings || encodingOptions).map((option: RecordData) => (
                <option key={option.id} value={option.id}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label>
            TXT 分段方式
            <select
              aria-label="直接导入 TXT 分段方式"
              value={txtLayout}
              onChange={(e) => setTxtLayout(e.target.value)}
              disabled={busy > 0}
            >
              <option value="paragraphs">按空行分段</option>
              <option value="lines">每个非空行作为一段</option>
              <option value="inspect_breaks">标记疑似排版断行</option>
            </select>
          </label>
          <label>
            DOC 转换器
            <select
              aria-label="DOC 转换器"
              value={converter}
              onChange={(event) => setConverter(event.target.value)}
              disabled={busy > 0}
            >
              {(
                importOptions?.converters || [
                  { id: 'auto', label: '自动选择已安装的转换器', available: true },
                ]
              ).map((option: RecordData) => (
                <option
                  key={option.id}
                  value={option.id}
                  disabled={!option.available && option.id !== 'auto'}
                >
                  {option.label}
                  {!option.available && option.id !== 'auto' ? '（不可用）' : ''}
                </option>
              ))}
            </select>
          </label>
        </div>
        <label className="checkbox-label">
          <input
            type="checkbox"
            checked={ocr}
            disabled={busy > 0}
            onChange={(event) => setOcr(event.target.checked)}
          />
          对扫描 PDF 和图片启用 OCR
        </label>
        <p className="field-help">
          选项仅用于相应格式。DOC 需要本机转换器；OCR 需要本机 Tesseract 和语言包。
        </p>
        {(importOptions?.converters || [])
          .filter((option: RecordData) => !option.available && option.reason)
          .map((option: RecordData) => (
            <p className="field-help" key={option.id}>
              {option.label}：{option.reason}
            </p>
          ))}
        <Issues issues={optionsError ? [optionsError] : []} />
      </details>
      <TxtLayoutPreview
        encoding={encoding}
        disabled={busy > 0}
        onImport={(file, layout) => importFiles([file], layout, false)}
      />
      <p className="format-note">Markdown 配图缺失时会在提取结果中标记。</p>
      <div className="sources-layout">
        <section className="card source-list-card">
          <div className="card-heading">
            <h2>
              来源文件{' '}
              <span className="count">{state.totals?.sources ?? state.sources.length}</span>
            </h2>
            <Search
              value={query}
              onChange={(value) => {
                setQuery(value);
                pagination.setPage(0);
              }}
              placeholder="查找文件"
            />
          </div>
          <div className="guided-actions">
            <button
              className="button small"
              aria-expanded={organizing}
              onClick={() => setOrganizing(!organizing)}
            >
              批量归属{organizationIds.length ? `（已选 ${organizationIds.length} 份）` : ''}
            </button>
            {organizing && organizationIds.length > 0 && (
              <button className="button small" onClick={() => setOrganizationIds([])}>
                清空选择
              </button>
            )}
          </div>
          {organizing && <p className="field-help">可跨页选择，单次最多检查 20 份来源。</p>}
          {pagination.error && <Issues issues={[pagination.error]} />}
          {pagination.loading && (
            <p role="status" className="field-help">
              正在读取来源…
            </p>
          )}
          {pagination.items.length ? (
            <div className="source-list">
              {pagination.items.map((source) => (
                <div className="guided-source-row" key={source.id}>
                  {organizing && (
                    <input
                      type="checkbox"
                      checked={organizationIds.includes(source.id)}
                      disabled={
                        organizationIds.length >= 20 && !organizationIds.includes(source.id)
                      }
                      aria-label={`选择归属检查来源 ${nameOf(source)}`}
                      onChange={(event) =>
                        setOrganizationIds((current) =>
                          event.target.checked
                            ? [...current, source.id]
                            : current.filter((id) => id !== source.id),
                        )
                      }
                    />
                  )}
                  <button
                    data-source-id={source.id}
                    className={`source-list-row ${selected === source.id ? 'active' : ''}`}
                    aria-pressed={selected === source.id}
                    onClick={() => {
                      remember('sources', [source]);
                      showPreview(source.id);
                    }}
                  >
                    <span className="file-type">
                      {(source.extension || fileNameOf(source).split('.').pop() || 'FILE')
                        .replace('.', '')
                        .slice(0, 4)
                        .toUpperCase()}
                    </span>
                    <span className="source-row-main">
                      <strong title={nameOf(source)}>{nameOf(source)}</strong>
                      <small>
                        {derivationOf(source) ||
                          (source.byte_size !== undefined || source.size !== undefined
                            ? bytes(source.byte_size ?? source.size)
                            : '大小待统计')}{' '}
                        · {source.block_count ?? source.blocks_count ?? '—'} 个内容块
                      </small>
                    </span>
                    <Badge status={source.status} />
                  </button>
                </div>
              ))}
            </div>
          ) : !pagination.loading && !pagination.error ? (
            <Empty title={query ? '没有找到文件' : '来源库还是空的'} icon="sources">
              <p>{query ? '尝试更短的名称。' : '导入一份文件，开始建立你的书库。'}</p>
            </Empty>
          ) : null}
          <Pager
            page={pagination.page}
            total={pagination.total}
            size={pagination.size}
            onChange={pagination.setPage}
          />
        </section>
        <section
          className="card source-preview"
          ref={preview}
          tabIndex={-1}
          aria-labelledby="source-preview-heading"
        >
          <div className="card-heading">
            <h2 id="source-preview-heading">来源预览</h2>
            {selected && (
              <button
                className="button small"
                disabled={busy > 0}
                onClick={() => void analyzeSelected()}
              >
                分析候选
              </button>
            )}
            {selections.length > 0 && (
              <button className="button small accent" onClick={openWorkspace}>
                已选 {selections.length} 段，去整理 <Icon name="arrow" size={15} />
              </button>
            )}
          </div>
          {candidates.length > 0 && (
            <div className="related-candidates">
              <h3>相关来源候选</h3>
              <p className="muted">内容重叠只是线索，归属与版本仍由你确认。</p>
              {candidates.map((candidate: RecordData) => {
                const other = state.sources.find((item) => item.id === candidate.other_source_id);
                return (
                  <div className="segment-row" key={candidate.id}>
                    <span>
                      <strong>
                        {other ? nameOf(other) : candidate.evidence?.right_title || '相关来源'}
                      </strong>
                      <small>
                        {candidate.kind === 'exact_text' ? '原文文字一致' : '有共同文本片段'}
                      </small>
                    </span>
                    <button
                      className="button small"
                      onClick={() => showPreview(candidate.other_source_id)}
                    >
                      查看来源
                    </button>
                  </div>
                );
              })}
            </div>
          )}
          {analysis?.sourceId === selected && (
            <JsonDetails title="查看本次候选分析结果" value={analysis.result} />
          )}
          <SourcePanel
            key={selected}
            sourceId={selected}
            focus={focus}
            selections={selections}
            add={add}
            remove={remove}
          />
        </section>
      </div>
      <Screen active={organizing}>
        <OrganizationPanel
          sourceIds={organizationIds}
          onOpenSource={(id, name) => {
            remember('sources', [{ id, name }]);
            showPreview(id);
          }}
        />
      </Screen>
    </>
  );
}
