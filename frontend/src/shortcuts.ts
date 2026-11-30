export const shortcutLabels = {
  reading: {
    nextBlock: '下一块',
    previousBlock: '上一块',
    nextChapter: '下一章首',
    previousChapter: '上一章首',
    toggleSource: '开关原件对照',
  },
  review: {
    nextProposal: '下一条建议',
    previousProposal: '上一条建议',
    accept: '接受建议',
    reject: '拒绝建议',
  },
};

export type ShortcutScope = keyof typeof shortcutLabels;
export interface Shortcuts {
  enabled: boolean;
  keys: Record<string, string>;
}

export const defaultKeys: Record<ShortcutScope, Record<string, string>> = {
  reading: {
    nextBlock: 'j',
    previousBlock: 'k',
    nextChapter: ']',
    previousChapter: '[',
    toggleSource: 's',
  },
  review: { nextProposal: 'j', previousProposal: 'k', accept: 'a', reject: 'r' },
};

// Plain keys work in the focused work area and leave browser/OS combinations alone.
export const keyChoices = Array.from('abcdefghijklmnopqrstuvwxyz0123456789[]');

export function readShortcuts(scope: ShortcutScope, raw: string | null): Shortcuts {
  const fallback = { enabled: true, keys: { ...defaultKeys[scope] } };
  if (!raw) return fallback;
  try {
    const saved = JSON.parse(raw);
    if (typeof saved?.enabled !== 'boolean' || !saved.keys || typeof saved.keys !== 'object')
      return fallback;
    const keys: Record<string, string> = {};
    const used = new Set<string>();
    for (const action of Object.keys(defaultKeys[scope])) {
      const key = saved.keys[action];
      if (typeof key !== 'string' || (key !== '' && (!keyChoices.includes(key) || used.has(key))))
        return fallback;
      keys[action] = key;
      if (key) used.add(key);
    }
    return { enabled: saved.enabled, keys };
  } catch {
    return fallback;
  }
}

export function shortcutAction(prefs: Shortcuts, event: KeyboardEvent): string | undefined {
  if (
    !prefs.enabled ||
    !event.key ||
    event.defaultPrevented ||
    event.repeat ||
    event.isComposing ||
    event.keyCode === 229 ||
    event.ctrlKey ||
    event.altKey ||
    event.shiftKey ||
    event.metaKey
  )
    return;
  const key = event.key.toLowerCase();
  return Object.keys(prefs.keys).find((action) => prefs.keys[action] === key);
}
