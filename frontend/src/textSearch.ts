export interface SearchBlock {
  id: string;
  number: number;
  text: string;
}

export interface SearchOptions {
  query: string;
  regex: boolean;
  caseSensitive: boolean;
  wholeWord: boolean;
}

export interface SearchHit {
  block_id: string;
  number: number;
  start: number;
  end: number;
  old_text: string;
  before: string;
  after: string;
}

export const hitsPerPage = 40;
export interface SearchPage {
  matches: SearchHit[];
  count: number;
}

// A word boundary is a boundary in the browser's Chinese word segmentation.
// Advance the iterator only as far as the next candidate to bound working memory.
function wordBoundaries(segmenter: Intl.Segmenter, text: string) {
  const iterator = segmenter.segment(text)[Symbol.iterator]();
  let current = iterator.next();
  return (index: number) => {
    while (!current.done && current.value.index < index) current = iterator.next();
    return index === text.length || (!current.done && current.value.index === index);
  };
}

function codepointCount(text: string) {
  let count = 0;
  for (const _ of text) count++;
  return count;
}

export function findTextPage(
  blocks: SearchBlock[],
  options: SearchOptions,
  page: number,
): SearchPage {
  const { query, regex, caseSensitive, wholeWord } = options;
  if (!query) throw new Error('请输入查找文字。');
  const escaped = query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const pattern = new RegExp(regex ? query : escaped, caseSensitive ? 'gu' : 'giu');
  const segmenter = wholeWord ? new Intl.Segmenter('zh', { granularity: 'word' }) : null;
  const matches: SearchHit[] = [];
  let count = 0;
  for (const { id, number, text } of blocks) {
    let endOfPrevious = 0;
    let codepoints = 0;
    const boundary = segmenter && wordBoundaries(segmenter, text);
    for (const match of text.matchAll(pattern)) {
      const at = match.index!;
      const old = match[0];
      if (!old) throw new Error('表达式命中了空字符串，请改为匹配实际文字后再查找。');
      const end = at + old.length;
      if (boundary && !(boundary(at) && boundary(end))) continue;
      if (count >= page * hitsPerPage && matches.length < hitsPerPage) {
        const start = codepoints + codepointCount(text.slice(endOfPrevious, at));
        codepoints = start + codepointCount(old);
        matches.push({
          block_id: id,
          number,
          start,
          end: codepoints,
          old_text: old,
          before: Array.from(text.slice(Math.max(0, at - 50), at))
            .slice(-24)
            .join(''),
          after: Array.from(text.slice(end, end + 50))
            .slice(0, 24)
            .join(''),
        });
        endOfPrevious = end;
      }
      count++;
    }
  }
  return { matches, count };
}
