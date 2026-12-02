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
  captures?: (string | undefined)[];
  capturesOmitted?: boolean;
  named?: Record<string, string | undefined>;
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
  return prepareTextSearch(blocks, options)(page);
}

// Keep cumulative match counts per block after the first scan. Subsequent
// pages need to decode only the blocks that can contain their matches.
export function prepareTextSearch(blocks: SearchBlock[], options: SearchOptions) {
  const { query, regex, caseSensitive, wholeWord } = options;
  if (!query) throw new Error('请输入查找文字。');
  const escaped = query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const pattern = new RegExp(regex ? query : escaped, caseSensitive ? 'gu' : 'giu');
  const segmenter = wholeWord ? new Intl.Segmenter('zh', { granularity: 'word' }) : null;
  let blockEnds: number[] | undefined;
  return (page: number): SearchPage => {
    const matches: SearchHit[] = [];
    const pageStart = page * hitsPerPage;
    const building: number[] = [];
    let startBlock = 0;
    let right = blocks.length;
    if (blockEnds) {
      while (startBlock < right) {
        const middle = Math.floor((startBlock + right) / 2);
        if (blockEnds[middle] <= pageStart) startBlock = middle + 1;
        else right = middle;
      }
    }
    let count = blockEnds?.[startBlock - 1] ?? 0;
    let groupBudget = 4_000_000;
    for (let block = startBlock; block < blocks.length; block++) {
      if (blockEnds && (matches.length === hitsPerPage || count === blockEnds.at(-1))) break;
      if (blockEnds?.[block] === count) continue;
      const { id, number, text } = blocks[block];
      let endOfPrevious = 0;
      let codepoints = 0;
      const boundary = segmenter && wordBoundaries(segmenter, text);
      for (const match of text.matchAll(pattern)) {
        const at = match.index!;
        const old = match[0];
        if (!old) throw new Error('表达式命中了空字符串，请改为匹配实际文字后再查找。');
        const end = at + old.length;
        if (boundary && !(boundary(at) && boundary(end))) continue;
        if (count++ < pageStart || matches.length === hitsPerPage) continue;
        const start = codepoints + codepointCount(text.slice(endOfPrevious, at));
        codepoints = start + codepointCount(old);
        let groups: Pick<SearchHit, 'captures' | 'capturesOmitted' | 'named'> = {};
        if (regex && match.length > 1) {
          const captures = match.slice(1);
          const size = captures.reduce((length, value) => length + (value?.length ?? 0), 0);
          if (size <= groupBudget) {
            groups = { captures, named: match.groups };
            groupBudget -= size;
          } else {
            groups = { capturesOmitted: true };
          }
        }
        matches.push({
          block_id: id,
          number,
          start,
          end: codepoints,
          old_text: old,
          ...groups,
          before: Array.from(text.slice(Math.max(0, at - 50), at))
            .slice(-24)
            .join(''),
          after: Array.from(text.slice(end, end + 50))
            .slice(0, 24)
            .join(''),
        });
        endOfPrevious = end;
        if (blockEnds && matches.length === hitsPerPage) break;
      }
      if (!blockEnds) building.push(count);
    }
    blockEnds ??= building;
    return { matches, count: blockEnds.at(-1) ?? 0 };
  };
}

// Only expand explicitly supported group references. Exact text is sent to the server,
// which validates each old span against the same frozen revision before committing.
export function expandReplacement(template: string, hit: SearchHit, remaining: number): string {
  const parts: string[] = [];
  let cursor = 0;
  const append = (value: string) => {
    remaining -= value.length;
    if (remaining < 0) throw new Error('替换预览太大，请缩小范围或缩短替换文字。');
    parts.push(value);
  };
  for (const token of template.matchAll(/\$(?:\$|&|[1-9]\d?|<([^<>]*)>)/g)) {
    append(template.slice(cursor, token.index));
    const ref = token[0].slice(1);
    if (ref === '$') append('$');
    else if (ref === '&') append(hit.old_text);
    else if (hit.capturesOmitted) throw new Error('捕获内容过长，请缩小范围或简化表达式。');
    else if (token[1] !== undefined) {
      if (!hit.named || !Object.prototype.hasOwnProperty.call(hit.named, token[1]))
        throw new Error('找不到捕获组 ' + token[0]);
      append(hit.named![token[1]] ?? '');
    } else {
      if (Number(ref) > (hit.captures?.length || 0)) throw new Error('找不到捕获组 ' + token[0]);
      append(hit.captures![Number(ref) - 1] ?? '');
    }
    cursor = token.index! + token[0].length;
  }
  append(template.slice(cursor));
  return parts.join('');
}
