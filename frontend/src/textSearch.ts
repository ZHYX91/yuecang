export interface SearchHit {
  block_id: string;
  number: number;
  start: number;
  end: number;
  old_text: string;
  captures?: (string | null)[];
  capturesOmitted?: boolean;
  named?: Record<string, string | null>;
  before: string;
  after: string;
}

export const hitsPerPage = 40;
export interface SearchPage {
  matches: SearchHit[];
  count: number;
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
