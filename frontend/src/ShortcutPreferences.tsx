import { useEffect, useState } from 'react';
import {
  defaultKeys,
  keyChoices,
  readShortcuts,
  shortcutLabels,
  type ShortcutScope,
  type Shortcuts,
} from './shortcuts';
import './shortcuts.css';

export function useShortcuts(scope: ShortcutScope) {
  const storageKey = 'yuecang:shortcuts:1:' + scope;
  const [prefs, setPrefs] = useState(() => {
    try {
      return readShortcuts(scope, localStorage.getItem(storageKey));
    } catch {
      return readShortcuts(scope, null);
    }
  });
  const [storageError, setStorageError] = useState(false);
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === storageKey || event.key === null) {
        setPrefs(readShortcuts(scope, event.newValue));
        setStorageError(false);
      }
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, [scope, storageKey]);
  const update = (next: Shortcuts) => {
    setPrefs(next);
    try {
      localStorage.setItem(storageKey, JSON.stringify(next));
      setStorageError(false);
    } catch {
      setStorageError(true);
    }
  };
  return { prefs, update, scope, storageError };
}

export default function ShortcutPreferences({
  prefs,
  scope,
  update,
  storageError,
}: ReturnType<typeof useShortcuts>) {
  const reading = scope === 'reading';
  const [open, setOpen] = useState(false);
  return (
    <details className="shortcut-preferences" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>{reading ? '阅读快捷键' : '校订快捷键'}</summary>
      {open && (
        <>
          <p className="field-help">
            {reading
              ? '在阅读导航或正文块框内使用。'
              : '用 Tab 进入建议列表。接受和拒绝仅在待审卡片有焦点时生效。'}
            按键设置保存在此浏览器。
          </p>
          <label className="inline-check">
            <input
              type="checkbox"
              checked={prefs.enabled}
              onChange={(e) => update({ ...prefs, enabled: e.target.checked })}
            />
            启用{reading ? '阅读' : '校订'}快捷键
          </label>
          <div className="shortcut-mapping">
            {Object.entries(shortcutLabels[scope]).map(([action, label]) => (
              <label key={action}>
                {label}
                <select
                  aria-label={label + '快捷键'}
                  value={prefs.keys[action]}
                  disabled={!prefs.enabled}
                  onChange={(e) =>
                    update({ ...prefs, keys: { ...prefs.keys, [action]: e.target.value } })
                  }
                >
                  <option value="">未绑定</option>
                  {keyChoices.map((key) => (
                    <option
                      key={key}
                      value={key}
                      disabled={Object.entries(prefs.keys).some(
                        ([other, value]) => other !== action && value === key,
                      )}
                    >
                      {key.toUpperCase()}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          <button
            type="button"
            className="button small"
            onClick={() => update({ ...prefs, keys: { ...defaultKeys[scope] } })}
          >
            恢复默认按键
          </button>
          {storageError && <p role="status">浏览器未能保存偏好，本页已应用更改。</p>}
        </>
      )}
    </details>
  );
}
