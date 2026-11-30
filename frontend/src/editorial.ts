import type { RevisionFocus } from './types';

export const reviewModes = {
  proofread: ['校对', '检查错字、OCR 错误和标点。保留原意，不补写缺失内容。'],
  repair_breaks: ['修复误断行', '只修复错误断开的句子，保留正常分段、标题、列表和诗行。'],
  polish: ['润色', '改善措辞与句子流畅度，保留事实、语气和原意。'],
  condense: ['精简', '删去重复与冗余，保留必要事实与原意。'],
  expand: ['扩写', '在选定范围内扩写，区分新增的创作文字与来源原文。'],
} as const;
export type ReviewMode = keyof typeof reviewModes;

// Browsers expose textarea selections in UTF-16 after normalizing CRLF and CR.
export function frozenOffset(text: string, browserOffset: number) {
  let frozen = 0;
  let visible = 0;
  while (frozen < text.length && visible < browserOffset) {
    if (text.startsWith('\r\n', frozen)) frozen += 2;
    else frozen++;
    visible++;
  }
  return Array.from(text.slice(0, frozen)).length;
}
export function browserOffset(text: string, codepoints: number) {
  return Array.from(text).slice(0, codepoints).join('').replace(/\r\n?/g, '\n').length;
}
export function focusText(element: HTMLTextAreaElement, text: string, focus: RevisionFocus) {
  element.focus({ preventScroll: true });
  const from = focus.start ?? 0;
  const to = focus.end ?? from;
  element.setSelectionRange(browserOffset(text, from), browserOffset(text, to));
  element.scrollIntoView({ block: 'center' });
}
export function visibleWhitespace(text: string) {
  return text
    .replace(/\r\n|\r|\n/g, '↵\n')
    .replace(/\t/g, '⇥')
    .replace(/ /g, '·');
}
export function joinPreview(left: string, right: string, separator: string) {
  return left.replace(/[\r\n]+$/, '') + separator + right.replace(/^[\r\n]+/, '');
}

export function splitEndpoints(text: string, offset: number) {
  const chars = Array.from(text);
  if (
    offset <= 0 ||
    offset >= chars.length ||
    (chars[offset - 1] === '\r' && chars[offset] === '\n')
  )
    return null;
  let left = offset,
    right = offset;
  if (chars[offset - 1] === '\n') left -= chars[offset - 2] === '\r' ? 2 : 1;
  else if (chars[offset - 1] === '\r') left--;
  else if (chars[offset] === '\r') right += chars[offset + 1] === '\n' ? 2 : 1;
  else if (chars[offset] === '\n') right++;
  return left > 0 && right < chars.length ? { left, right } : null;
}

// Recover the unchanged prefix and suffix from the frozen text. Typing one word
// in a CRLF block must not turn all its other line breaks into unrelated edits.
export function textareaEdit(previous: string, value: string) {
  if (!previous.includes('\r')) return value;
  const normalized = previous.replace(/\r\n?/g, '\n');
  if (normalized === value) return previous;
  let left = 0;
  while (left < normalized.length && left < value.length && normalized[left] === value[left])
    left++;
  let oldEnd = normalized.length,
    newEnd = value.length;
  while (oldEnd > left && newEnd > left && normalized[oldEnd - 1] === value[newEnd - 1]) {
    oldEnd--;
    newEnd--;
  }
  const originalOffset = (offset: number) => {
    let i = 0;
    for (let visible = 0; visible < offset; visible++) i += previous.startsWith('\r\n', i) ? 2 : 1;
    return i;
  };
  return (
    previous.slice(0, originalOffset(left)) +
    value.slice(left, newEnd) +
    previous.slice(originalOffset(oldEnd))
  );
}

export function changedRange(original: string, revised: string) {
  const before = Array.from(original);
  const after = Array.from(revised);
  let start = 0;
  while (start < before.length && start < after.length && before[start] === after[start]) start++;
  let end = before.length;
  let nextEnd = after.length;
  while (end > start && nextEnd > start && before[end - 1] === after[nextEnd - 1]) {
    end--;
    nextEnd--;
  }
  return {
    start,
    end,
    text: after.slice(start, nextEnd).join(''),
    old_text: before.slice(start, end).join(''),
  };
}


export type ChapterFilter = 'all' | 'attention' | 'waiting' | 'unreviewed' | 'complete';

export function chapterProgress(chapter: { reviewed_blocks?: number; block_ids?: unknown[] }) {
  const total = Array.isArray(chapter.block_ids) ? chapter.block_ids.length : 0;
  const raw = Number(chapter.reviewed_blocks ?? 0);
  const reviewed = Math.min(total, Math.max(0, Number.isFinite(raw) ? raw : 0));
  return { total, reviewed, percent: total ? Math.round((reviewed / total) * 100) : 0 };
}

export function chapterMatches(
  chapter: { status?: string; title?: string },
  filter: ChapterFilter,
  query = '',
) {
  const status = chapter.status || '';
  const matchesStatus =
    filter === 'all' ||
    (filter === 'attention' && ['stale', 'needs_attention', 'pending'].includes(status)) ||
    (filter === 'waiting' && status === 'waiting') ||
    (filter === 'unreviewed' && status === 'unreviewed') ||
    (filter === 'complete' && status === 'complete');
  const needle = query.trim().toLocaleLowerCase();
  return matchesStatus && (!needle || (chapter.title || '').toLocaleLowerCase().includes(needle));
}
