import { useState } from 'react';
import { joinPreview, splitEndpoints } from './editorial';
import {
  payloadSpan,
  spanKey,
  textOf,
  type Block,
  type SelectedSpan,
  type RecordData,
} from './types';

function blockLabel(block: Block, index: number) {
  return `${index + 1} · ${textOf(block).trim().replace(/\s+/g, ' ').slice(0, 32) || block.type}`;
}

type Action = 'join' | 'split' | 'move' | 'insert' | 'remove';

export default function BlockActions({
  blocks,
  index,
  cursor,
  selections,
  disabled,
  apply,
}: {
  blocks: Block[];
  index: number;
  cursor?: number;
  selections: SelectedSpan[];
  disabled: boolean;
  apply: (operation: RecordData) => Promise<boolean>;
}) {
  const [action, setAction] = useState<Action | ''>('');
  const [separator, setSeparator] = useState('');
  const [moveSide, setMoveSide] = useState('before');
  const [targetNumber, setTargetNumber] = useState('');
  const [targetQuery, setTargetQuery] = useState('');
  const [side, setSide] = useState('after');
  const [sourceKey, setSourceKey] = useState('');
  const [inputType, setInputType] = useState('text');
  const [text, setText] = useState('');
  const block = blocks[index];
  const next = blocks[index + 1];
  const original = textOf(block);
  const joinable = (b?: Block) => b?.can_structure_edit === true;
  const split = cursor === undefined ? null : splitEndpoints(original, cursor);
  const canSplit = joinable(block) && !!split;
  const send = async (operation: RecordData) => {
    if (await apply(operation)) setAction('');
  };
  function move(before: string | null) {
    return send({ type: 'move_block', block_id: block.id, before_block_id: before });
  }
  const insertionBefore = side === 'before' ? block.id : (next?.id ?? null);
  const source = selections.find((s) => spanKey(s) === sourceKey);
  const targetIndex = Number(targetNumber) - 1;
  const target = Number.isInteger(targetIndex) ? blocks[targetIndex] : undefined;
  const beforeIndex =
    moveSide === 'end' ? blocks.length : targetIndex + (moveSide === 'after' ? 1 : 0);
  const validTarget =
    (moveSide === 'end' || (target && target.id !== block.id)) &&
    beforeIndex !== index &&
    beforeIndex !== index + 1;
  const matching: number[] = [];
  const query = targetQuery.trim().toLocaleLowerCase();
  if (action === 'move' && query) {
    for (let i = 0; i < blocks.length && matching.length < 12; i++) {
      if (i !== index && textOf(blocks[i]).toLocaleLowerCase().includes(query)) matching.push(i);
    }
  }
  return (
    <details
      className="editorial-actions"
      onToggle={(event) => {
        if (!event.currentTarget.open) setAction('');
      }}
    >
      <summary>整理此块</summary>
      <fieldset disabled={disabled}>
        <div className="button-group">
          <button
            className="button small"
            disabled={!joinable(block) || !joinable(next)}
            onClick={() => setAction('join')}
          >
            与下一块合并
          </button>
          <button
            className="button small"
            disabled={!canSplit}
            title="先将光标放到正文中要断开的位置"
            onClick={() => setAction('split')}
          >
            在光标处拆分
          </button>
          <button
            className="button small"
            disabled={!index}
            onClick={() => void move(blocks[index - 1].id)}
          >
            上移
          </button>
          <button
            className="button small"
            disabled={!next}
            onClick={() => void move(blocks[index + 2]?.id ?? null)}
          >
            下移
          </button>
          <button
            className="button small"
            disabled={blocks.length < 2}
            onClick={() => setAction('move')}
          >
            移动到…
          </button>
          <button className="button small" onClick={() => setAction('insert')}>
            插入块
          </button>
          <button className="button small" onClick={() => setAction('remove')}>
            移除此块
          </button>
        </div>
        {action && (
          <div className="editorial-operation">
            {action === 'join' && next && (
              <>
                <label>
                  连接方式
                  <select value={separator} onChange={(e) => setSeparator(e.target.value)}>
                    <option value="">直接相连</option>
                    <option value=" ">加一个空格</option>
                  </select>
                </label>
                <p className="editorial-preview">
                  {joinPreview(original.slice(-90), textOf(next).slice(0, 90), separator)}
                </p>
                <button
                  className="button primary small"
                  onClick={() =>
                    void send({
                      type: 'join_blocks',
                      block_id: block.id,
                      next_block_id: next.id,
                      separator,
                    })
                  }
                >
                  确认合并
                </button>
              </>
            )}
            {action === 'split' && canSplit && (
              <>
                <div className="editorial-preview">
                  {Array.from(original)
                    .slice(Math.max(0, split!.left - 50), split!.left)
                    .join('')}
                  <hr />
                  {Array.from(original)
                    .slice(split!.right, split!.right + 50)
                    .join('')}
                </div>
                <button
                  className="button primary small"
                  onClick={() =>
                    void send({ type: 'split_block', block_id: block.id, offset: cursor })
                  }
                >
                  确认拆分
                </button>
              </>
            )}
            {action === 'move' && (
              <>
                <label>
                  目标位置
                  <select
                    aria-label="目标位置"
                    value={moveSide}
                    onChange={(e) => setMoveSide(e.target.value)}
                  >
                    <option value="before">指定块之前</option>
                    <option value="after">指定块之后</option>
                    <option value="end">文末</option>
                  </select>
                </label>
                {moveSide !== 'end' && (
                  <>
                    <label>
                      目标块号
                      <input
                        type="number"
                        min={1}
                        max={blocks.length}
                        value={targetNumber}
                        onChange={(e) => setTargetNumber(e.target.value)}
                      />
                    </label>
                    <label>
                      查找目标块
                      <input
                        type="search"
                        value={targetQuery}
                        placeholder="输入目标块中的文字"
                        onChange={(e) => setTargetQuery(e.target.value)}
                      />
                    </label>
                    {!!query && (
                      <div className="editorial-targets">
                        {matching.map((i) => (
                          <button
                            className="button small"
                            key={blocks[i].id}
                            onClick={() => {
                              setTargetNumber(String(i + 1));
                              setTargetQuery('');
                            }}
                          >
                            {blockLabel(blocks[i], i)}
                          </button>
                        ))}
                        {!matching.length && <small>没有匹配的目标块。</small>}
                      </div>
                    )}
                    {target && <p className="muted">已选 {blockLabel(target, targetIndex)}</p>}
                  </>
                )}
                <button
                  className="button primary small"
                  disabled={!validTarget}
                  onClick={() => void move(blocks[beforeIndex]?.id ?? null)}
                >
                  确认移动
                </button>
              </>
            )}
            {action === 'insert' && (
              <>
                <label>
                  插入位置
                  <select value={side} onChange={(e) => setSide(e.target.value)}>
                    <option value="after">此块之后</option>
                    <option value="before">此块之前</option>
                  </select>
                </label>
                <label>
                  内容来源
                  <select value={inputType} onChange={(e) => setInputType(e.target.value)}>
                    <option value="text">自写正文</option>
                    <option value="source">来源选段</option>
                  </select>
                </label>
                {inputType === 'text' ? (
                  <label>
                    新块正文
                    <textarea value={text} onChange={(e) => setText(e.target.value)} />
                  </label>
                ) : (
                  <label>
                    整理片段
                    <select value={sourceKey} onChange={(e) => setSourceKey(e.target.value)}>
                      <option value="">选择已放入篮子的片段</option>
                      {selections.map((s) => (
                        <option key={spanKey(s)} value={spanKey(s)}>
                          {s.source_name} · {s.text.slice(0, 45)}
                        </option>
                      ))}
                    </select>
                    <small>请在来源对照页选取已归属本书、本版本的原文。</small>
                  </label>
                )}
                <button
                  className="button primary small"
                  disabled={inputType === 'text' ? !text.length : !source}
                  onClick={() =>
                    void send(
                      inputType === 'text'
                        ? { type: 'insert_block', before_block_id: insertionBefore, text }
                        : {
                            type: 'insert_source',
                            before_block_id: insertionBefore,
                            source: payloadSpan(source!),
                          },
                    )
                  }
                >
                  确认插入
                </button>
              </>
            )}
            {action === 'remove' && (
              <>
                <p>从当前整理稿移除第 {index + 1} 块。旧修订保留原文。</p>
                <button
                  className="button small"
                  onClick={() => void send({ type: 'remove_block', block_id: block.id })}
                >
                  确认移除
                </button>
              </>
            )}
            <button className="text-button" onClick={() => setAction('')}>
              取消
            </button>
          </div>
        )}
      </fieldset>
    </details>
  );
}
