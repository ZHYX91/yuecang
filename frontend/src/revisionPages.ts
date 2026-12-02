import { useCallback, useRef, useState } from 'react';
import { api } from './api';
import type { Block, RecordData, Revision } from './types';
import { useVisibleEffect } from './visibility';

export const manuscriptPageSize = 12;

interface RevisionPage {
  revision: Revision;
  blocks: Block[];
  neighbors: Record<number, Block>;
  changes: RecordData[];
  offset: number;
  total: number;
}

export function useRevisionPage(revisionId: string, reload: number, remember: (rows: Revision[]) => void) {
  const [destination, setDestination] = useState({ revisionId: '', query: '' });
  const [loaded, setLoaded] = useState<{ key: string; data: RevisionPage }>();
  const [failure, setFailure] = useState({ key: '', message: '', missing: false });
  const request = destination.revisionId === revisionId ? destination.query : '';
  const endpoint = '/api/revisions/' + encodeURIComponent(revisionId) + '/blocks?limit=' + manuscriptPageSize + request;
  const key = endpoint + '/' + reload;
  const lastSuccess = useRef('');
  useVisibleEffect(() => {
    if (!revisionId || lastSuccess.current === key) return;
    const controller = new AbortController();
    api<RevisionPage>(endpoint, { signal: controller.signal }).then(data => {
      if (controller.signal.aborted) return;
      lastSuccess.current = key;
      setLoaded({ key, data });
      setFailure({ key: '', message: '', missing: false });
      remember([data.revision]);
    }).catch(error => {
      if (!controller.signal.aborted)
        setFailure({ key, message: error.message, missing: error.code === 'block_missing' });
    });
    return () => controller.abort();
  }, [revisionId, endpoint, key, remember]);
  const go = useCallback((query: string) => setDestination(previous =>
    previous.revisionId === revisionId && previous.query === query ? previous : { revisionId, query }
  ), [revisionId]);
  const setPage = useCallback((page: number) => go('&offset=' + page * manuscriptPageSize), [go]);
  const locate = useCallback((id: string) => go('&block_id=' + encodeURIComponent(id)), [go]);
  return {
    data: loaded?.data.revision.id === revisionId ? loaded.data : undefined,
    loading: loaded?.key !== key && failure.key !== key,
    missing: failure.key === key && failure.missing,
    error: failure.key === key && !failure.missing ? failure.message : '',
    locate,
    setPage,
  };
}
