import {
  createContext,
  useContext,
  useEffect,
  type DependencyList,
  type EffectCallback,
  type ReactNode,
} from 'react';

const Visible = createContext(true);

type Props = { active: boolean; children: ReactNode };

export function VisiblePanel({ active, children }: Props) {
  const parent = useContext(Visible);
  return <Visible.Provider value={parent && active}>{children}</Visible.Provider>;
}

export function Screen({ active, children }: Props) {
  return (
    <VisiblePanel active={active}>
      <div hidden={!active}>{children}</div>
    </VisiblePanel>
  );
}

// Pause reads and timers on a hidden screen without unmounting local drafts.
export function useVisibleEffect(effect: EffectCallback, dependencies: DependencyList) {
  const visible = useContext(Visible);
  useEffect(() => {
    if (visible) return effect();
  }, [visible, ...dependencies]);
}
