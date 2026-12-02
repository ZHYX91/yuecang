import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';

const moduleUrl = (script) =>
  `data:text/javascript;base64,${Buffer.from(script).toString('base64')}#${crypto.randomUUID()}`;

async function compile(name, imports = {}) {
  let source = await readFile(new URL(`../src/${name}`, import.meta.url), 'utf8');
  for (const [specifier, url] of Object.entries(imports)) {
    source = source.replace(`'${specifier}'`, JSON.stringify(url));
  }
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  });
  return moduleUrl(compiled.outputText);
}

const load = async (name) => import(await compile(name));

test('browser UTF-16 selections become Python code-point coordinates', async () => {
  const { codePointOffset, characterLength, payloadSpan, spanKey } = await load('types.ts');
  const source = '甲😀乙𝄞丙';
  assert.equal(characterLength(source), 5);
  assert.equal(codePointOffset(source, 3), 2);
  assert.equal(codePointOffset(source, 6), 4);
  const span = {
    source_id: 's1',
    block_id: 'b1',
    start: codePointOffset(source, 1),
    end: codePointOffset(source, 6),
    text: '😀乙𝄞',
    source_name: 'private.md',
    type: 'paragraph',
  };
  assert.deepEqual(payloadSpan(span), { source_id: 's1', block_id: 'b1', start: 1, end: 4 });
  assert.notEqual(spanKey(span), spanKey({ ...span, end: 5 }));
  assert.deepEqual(
    payloadSpan({ source_id: 's1', block_id: 'b2', text: 'body must not be submitted' }),
    { source_id: 's1', block_id: 'b2' },
  );
});

test('composite assembly defaults off and submits only explicit selection with source spans', async () => {
  const { assemblyPayload } = await load('types.ts');
  const spans = [
    {
      source_id: 'source-a',
      block_id: 'block-a',
      start: 2,
      end: 5,
      text: 'private body',
      source_name: 'private.txt',
    },
  ];
  assert.deepEqual(assemblyPayload(spans), {
    selections: [{ source_id: 'source-a', block_id: 'block-a', start: 2, end: 5 }],
    allow_composite: false,
  });
  assert.deepEqual(assemblyPayload(spans, 'edition-b', true), {
    edition_id: 'edition-b',
    selections: [{ source_id: 'source-a', block_id: 'block-a', start: 2, end: 5 }],
    allow_composite: true,
  });
});

test('source repair confirmation carries the exact preview fingerprint and no arbitrary text', async () => {
  const { textRecoveryPayload, encodingOptions } = await load('types.ts');
  assert.deepEqual(
    textRecoveryPayload({
      encoding: 'gb18030',
      repair: 'utf8-as-gb18030',
      expected_blocks_sha: 'preview-fingerprint',
      preview: '不得作为写入正文发送',
      original_preview: '原件',
      source_id: 'source-a',
    }),
    { encoding: 'gb18030', repair: 'utf8-as-gb18030', expected_blocks_sha: 'preview-fingerprint' },
  );
  assert.equal(
    encodingOptions.some((item) => item.id === 'auto'),
    true,
  );
  assert.equal(
    encodingOptions.some((item) => item.id === 'unicode_escape'),
    false,
  );
});

test('derived source display is distinct while the original filename and format stay unchanged', async () => {
  const { nameOf, fileNameOf, derivationOf } = await load('types.ts');
  const original = { id: 'source-original', name: '合成资料.txt', metadata: {} };
  const derived = {
    id: '12345678-new-source',
    name: original.name,
    metadata: {
      derived_from: original.id,
      recovery_options: { encoding: 'utf-8', repair: 'none' },
    },
  };
  const saved = structuredClone(derived);
  assert.equal(nameOf(original), '合成资料.txt');
  assert.match(nameOf(derived), /重新解码 · utf-8 · 12345678/);
  assert.equal(fileNameOf(derived), '合成资料.txt');
  assert.equal(
    derivationOf({
      ...derived,
      metadata: {
        ...derived.metadata,
        recovery_options: { encoding: 'utf-8', repair: 'utf8-as-latin1' },
      },
    }),
    '文本修复 · utf-8 · 12345678',
  );
  assert.deepEqual(derived, saved);
});

test('bounded source excerpts preserve the full provenance range and split large preview batches', async () => {
  const mockApi = moduleUrl(`
    export const requests = [];
    export async function api(path, init) {
      const body = JSON.parse(init.body);
      requests.push({ path, method: init.method, body, signal: init.signal });
      return { spans: body.spans.map((span) => ({
        ...span,
        preview_end: span.preview_start + body.preview_limit,
        source_name: '合成来源.txt',
        source_metadata: { derived_from: 'original', recovery_options: { encoding: 'utf-8' } },
        type: 'paragraph',
        text: '😀'.repeat(body.preview_limit),
      })) };
    }
  `);
  const types = await compile('types.ts');
  const { payloadSpan } = await import(types);
  const { requests } = await import(mockApi);
  const {
    readSourceSpans,
    sourcePreviewLength,
    sourceSelectionPreviewLength,
    sourceSpanSelection,
  } = await import(await compile('sourceSpans.ts', { './api': mockApi, './types': types }));
  const bounds = { source_id: '12345678-derived', start: 5, end: 9000, preview_start: 91 };
  const spans = Array.from({ length: 65 }, (_, index) => ({
    ...bounds,
    block_id: `b${index}`,
    edition_ranges: [{ edition_id: 'e1', start: 1, end: 3 }],
  }));
  const signal = new AbortController().signal;
  const previews = await readSourceSpans(spans, { signal, previewLimit: sourcePreviewLength });
  assert.deepEqual(
    requests.map(({ body }) => body.spans.length),
    [64, 1],
  );
  for (const request of requests) {
    assert.equal(request.path, '/api/source-spans/preview');
    assert.equal(request.method, 'POST');
    assert.equal(request.signal, signal);
    assert.equal(request.body.preview_limit, 4096);
  }
  assert.deepEqual(requests[0].body.spans[0], { ...bounds, block_id: 'b0' });
  assert.deepEqual(
    previews.map(({ block_id }) => block_id),
    spans.map(({ block_id }) => block_id),
  );
  const selection = sourceSpanSelection(previews[0]);
  assert.equal(selection.text, '😀'.repeat(sourceSelectionPreviewLength));
  assert.match(selection.source_name, /重新解码 · utf-8 · 12345678/);
  assert.deepEqual(payloadSpan(selection), {
    source_id: bounds.source_id,
    block_id: 'b0',
    start: 5,
    end: 9000,
  });
});

test('job recovery distinguishes pause, failure and explicitly acknowledged external retry', async () => {
  const { jobRecoveryRequest, canCancelJob } = await load('types.ts');
  const unexpectedConfirmation = () => {
    throw new Error('unexpected confirmation');
  };
  assert.deepEqual(jobRecoveryRequest('paused-job', 'paused', unexpectedConfirmation), {
    path: '/api/jobs/paused-job/resume',
    body: {},
  });
  assert.deepEqual(jobRecoveryRequest('failed-job', 'failed', unexpectedConfirmation), {
    path: '/api/jobs/failed-job/retry',
    body: {},
  });
  assert.deepEqual(jobRecoveryRequest('cancelled-job', 'cancelled', unexpectedConfirmation), {
    path: '/api/jobs/cancelled-job/retry',
    body: {},
  });
  assert.equal(
    jobRecoveryRequest('cancelled-send', 'cancelled', () => false, 'external_outcome_unknown'),
    null,
  );
  assert.deepEqual(
    jobRecoveryRequest('cancelled-send', 'cancelled', () => true, 'external_outcome_unknown'),
    { path: '/api/jobs/cancelled-send/retry', body: { acknowledge_external: true } },
  );
  const calls = [];
  const recover = (confirmed) => {
    const request = jobRecoveryRequest('external-job', 'needs_attention', (message) => {
      assert.equal(message, '前次请求结果未知，请确认已核实服务端状态；重新请求可能再次计费。');
      return confirmed;
    });
    if (request) calls.push(request);
  };
  recover(false);
  assert.equal(calls.length, 0);
  recover(true);
  assert.deepEqual(calls, [
    { path: '/api/jobs/external-job/retry', body: { acknowledge_external: true } },
  ]);
  assert.equal(jobRecoveryRequest('done-job', 'succeeded', unexpectedConfirmation), null);
  assert.equal(canCancelJob('failed'), true);
  assert.equal(canCancelJob('needs_attention'), true);
  assert.equal(canCancelJob('succeeded'), false);
  assert.equal(canCancelJob('cancelled'), false);
});

test('API attaches CSRF after session initialization and preserves conflict details', async () => {
  const previous = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (path, init) => {
    calls.push([path, init]);
    return path === '/api/session'
      ? new Response(JSON.stringify({ csrf_token: 'synthetic-token' }), {
          headers: { 'Content-Type': 'application/json' },
        })
      : new Response(
          JSON.stringify({
            error: {
              code: 'revision_conflict',
              message: '版本已变化',
              details: { expected: 'r1', current: 'r2' },
            },
          }),
          { status: 409, headers: { 'Content-Type': 'application/json' } },
        );
  };
  try {
    const { post, ApiError } = await load('api.ts');
    await assert.rejects(
      post('/api/branches/b1/edits', { expected_revision_id: 'r1' }),
      (error) =>
        error instanceof ApiError && error.status === 409 && error.details.current === 'r2',
    );
    assert.equal(calls[1][1].headers.get('X-Yuecang-CSRF'), 'synthetic-token');
    assert.equal(calls[1][1].credentials, 'same-origin');
    assert.equal(calls[1][1].headers.get('Content-Type'), 'application/json');
  } finally {
    globalThis.fetch = previous;
  }
});

test('HTML success and authentication redirects are never acknowledged as saved', async () => {
  const previous = globalThis.fetch;
  let redirected = false;
  globalThis.fetch = async (path) => {
    if (path === '/api/session')
      return new Response(JSON.stringify({ csrf_token: 'synthetic-token' }), {
        headers: { 'Content-Type': 'application/json' },
      });
    return {
      ok: true,
      status: 200,
      redirected,
      headers: new Headers({ 'Content-Type': 'text/html' }),
    };
  };
  try {
    const { post } = await load('api.ts');
    await assert.rejects(post('/api/branches/b1/edits'), /结果格式不正确/);
    redirected = true;
    await assert.rejects(post('/api/branches/b1/edits'), /会话已经改变/);
  } finally {
    globalThis.fetch = previous;
  }
});

test('unstructured server errors ask to inspect existing results before retrying', async () => {
  const previous = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (path) => {
    calls.push(path);
    if (path === '/api/session')
      return new Response(JSON.stringify({ csrf_token: 'synthetic-token' }), {
        headers: { 'Content-Type': 'application/json' },
      });
    return new Response('upstream unavailable', { status: 502 });
  };
  try {
    const { post, ApiError } = await load('api.ts');
    await assert.rejects(post('/api/exports', { revision_id: 'r1' }), (error) => {
      assert.ok(error instanceof ApiError);
      assert.equal(error.status, 502);
      assert.equal(
        error.message,
        '未收到操作结果（502）。请先刷新并核对任务或修改记录，再决定是否重试。',
      );
      return true;
    });
    assert.deepEqual(calls, ['/api/session', '/api/exports']);
  } finally {
    globalThis.fetch = previous;
  }
});

test('editorial ranges round trip through textarea-normalized CRLF and supplementary characters', async () => {
  const { frozenOffset, browserOffset, textareaEdit, splitEndpoints, joinPreview, changedRange } =
    await load('editorial.ts');
  const frozen = '甲😀\r\n乙\r丙';
  assert.equal(frozenOffset(frozen, 4), 4);
  assert.equal(browserOffset(frozen, 4), 4);
  assert.equal(frozenOffset(frozen, 6), 6);
  assert.equal(textareaEdit(frozen, '甲😀\n改\n丙'), '甲😀\r\n改\r丙');
  assert.equal(textareaEdit('甲😀\r\n', '甲😁\n'), '甲😁\r\n');
  assert.deepEqual(splitEndpoints(frozen, 2), { left: 2, right: 4 });
  assert.equal(splitEndpoints(frozen, 3), null);
  assert.deepEqual(splitEndpoints(frozen, 4), { left: 2, right: 4 });
  assert.deepEqual(splitEndpoints('A\n\nB', 2), { left: 1, right: 2 });
  assert.equal(splitEndpoints('\nA', 1), null);
  assert.deepEqual(changedRange('甲😀乙\r\n丙', '甲😀乙丙'), {
    start: 3,
    end: 5,
    text: '',
    old_text: '\r\n',
  });
  assert.equal(joinPreview('打开\r\n', '\n房门。', ''), '打开房门。');
});

test('chapter board progress and filters stay bounded and searchable', async () => {
  const { chapterProgress, chapterMatches } = await load('editorial.ts');
  const chapters = [
    {
      id: 'a',
      title: '第一章 开篇',
      status: 'complete',
      reviewed_blocks: 8,
      block_ids: Array(8).fill({}),
    },
    {
      id: 'b',
      title: '第二章 风景',
      status: 'stale',
      reviewed_blocks: 2,
      block_ids: Array(5).fill({}),
    },
    { id: 'c', title: '第三章 结尾', status: 'waiting', reviewed_blocks: 0, block_ids: [] },
    {
      id: 'd',
      title: '第四章 附录',
      status: 'unreviewed',
      reviewed_blocks: 99,
      block_ids: Array(4).fill({}),
    },
  ];
  assert.deepEqual(chapterProgress(chapters[0]), { total: 8, reviewed: 8, percent: 100 });
  assert.deepEqual(chapterProgress(chapters[1]), { total: 5, reviewed: 2, percent: 40 });
  assert.deepEqual(chapterProgress(chapters[2]), { total: 0, reviewed: 0, percent: 0 });
  assert.deepEqual(chapterProgress(chapters[3]), { total: 4, reviewed: 4, percent: 100 });
  assert.deepEqual(
    chapters.filter((item) => chapterMatches(item, 'attention')).map((item) => item.id),
    ['b'],
  );
  assert.deepEqual(
    chapters.filter((item) => chapterMatches(item, 'waiting')).map((item) => item.id),
    ['c'],
  );
  assert.deepEqual(
    chapters.filter((item) => chapterMatches(item, 'unreviewed', '附录')).map((item) => item.id),
    ['d'],
  );
  assert.deepEqual(
    chapters.filter((item) => chapterMatches(item, 'complete', '风景')),
    [],
  );
});

test('shortcut preferences preserve scoped choices and reject conflicting or reserved keys', async () => {
  const { readShortcuts, shortcutAction, defaultKeys } = await load('shortcuts.ts');
  const saved = { enabled: true, keys: { ...defaultKeys.review, accept: 'v', reject: '' } };
  const prefs = readShortcuts('review', JSON.stringify(saved));
  assert.deepEqual(prefs, saved);
  assert.equal(shortcutAction(prefs, { key: 'v' }), 'accept');
  assert.equal(shortcutAction(prefs, { key: 'r' }), undefined);
  assert.equal(shortcutAction({ ...prefs, enabled: false }, { key: 'v' }), undefined);
  for (const guard of [
    'repeat',
    'isComposing',
    'defaultPrevented',
    'altKey',
    'ctrlKey',
    'shiftKey',
    'metaKey',
  ]) {
    assert.equal(shortcutAction(prefs, { key: 'v', [guard]: true }), undefined);
  }
  assert.equal(shortcutAction(prefs, { key: 'v', keyCode: 229 }), undefined);
  for (const invalid of ['v', 'Enter', 'Control+a']) {
    const corrupt = { ...saved, keys: { ...saved.keys, reject: invalid } };
    assert.deepEqual(readShortcuts('review', JSON.stringify(corrupt)).keys, defaultKeys.review);
  }
  assert.deepEqual(readShortcuts('reading', '{broken').keys, defaultKeys.reading);
});

test('numbered and named capture replacements expand against each exact hit', async () => {
  const { expandReplacement } = await load('textSearch.ts');
  const first = {
    block_id: 'a',
    number: 1,
    start: 1,
    end: 4,
    old_text: '甲12',
    before: '😀',
    after: ' 乙3丙',
    captures: ['甲', '12', null],
    named: { name: '甲', suffix: null },
  };
  const second = {
    block_id: 'a',
    number: 1,
    start: 5,
    end: 8,
    old_text: '乙3丙',
    before: '😀甲12 ',
    after: '',
    captures: ['乙', '3', '丙'],
    named: { name: '乙', suffix: '丙' },
  };
  assert.equal(expandReplacement('$2/$<name>/$3/$$/$&', first, 100), '12/甲//$/' + first.old_text);
  assert.equal(expandReplacement('$<suffix>', first, 100), '');
  assert.equal(expandReplacement('$2/$<name>/$3', second, 100), '3/乙/丙');
  assert.throws(() => expandReplacement('$4', first, 100), /找不到捕获组/);
  assert.throws(() => expandReplacement('$<missing>', first, 100), /找不到捕获组/);
  assert.throws(() => expandReplacement('$&$&', first, 3), /预览太大/);
  assert.throws(
    () => expandReplacement('$1', { ...first, capturesOmitted: true }, 100),
    /捕获内容过长/,
  );
});

test('workspace GET renews a shared expired session once and writes are never replayed', async (t) => {
  let sessions = 0;
  let writes = 0;
  let reads = 0;
  let acceptFrom = 2;
  let guard = 'session';
  const json = (body, status = 200) => Response.json(body, { status });
  t.mock.method(globalThis, 'fetch', async (path, init) => {
    assert.equal(init.credentials, 'same-origin');
    if (path === '/api/session') return json({ csrf_token: String(++sessions) });
    if (init.method === 'POST') {
      writes++;
      assert.equal(init.headers.get('X-Yuecang-CSRF'), String(sessions));
      return json({ error: { code: 'session', message: 'expired' } }, 403);
    }
    reads++;
    return sessions >= acceptFrom ? json({ event_id: 19 }) : json({ error: { code: guard } }, 403);
  });
  const { api, post } = await load('api.ts');
  const path = '/api/workspace-state?after=8';
  assert.deepEqual(await Promise.all([api(path), api(path)]), [{ event_id: 19 }, { event_id: 19 }]);
  assert.equal(sessions, 2);
  assert.equal(reads, 4);
  await assert.rejects(post('/api/branches/b1/edits', {}), { code: 'session' });
  assert.equal(writes, 1);
  assert.equal(sessions, 2);

  acceptFrom = Infinity;
  reads = 0;
  await assert.rejects(api(path), { code: 'session' });
  assert.equal(reads, 2);
  assert.equal(sessions, 4);
  guard = 'origin';
  reads = 0;
  await assert.rejects(api(path), { code: 'origin' });
  assert.equal(reads, 1);
  assert.equal(sessions, 4);
});

test('an expired tab refuses a new session for another local library', async (t) => {
  let activeProject = 'first-library';
  const calls = [];
  const state = '/api/workspace-state';
  t.mock.method(globalThis, 'fetch', async (path, init) => {
    calls.push(path);
    if (path === '/api/session')
      return Response.json({ csrf_token: activeProject, project_key: activeProject });
    if (activeProject !== 'first-library')
      return Response.json({ error: { code: 'session' } }, { status: 403 });
    assert.notEqual(init.method, 'POST');
    return Response.json({ event_id: 0 });
  });
  const { api, post } = await load('api.ts');
  assert.deepEqual(await api(state), { event_id: 0 });
  activeProject = 'another-library';
  await assert.rejects(api(state), { code: 'project_changed' });
  await assert.rejects(post('/api/settings', {}), { code: 'project_changed' });
  assert.deepEqual(calls, ['/api/session', state, state, '/api/session', '/api/session']);
});

test('worker notifications sync a visible workspace and closed feeds resume from its cursor', async (t) => {
  const streams = [];
  class Stream extends EventTarget {
    static CONNECTING = 0;
    static OPEN = 1;
    static CLOSED = 2;
    constructor(url) {
      super();
      this.url = url;
      this.readyState = Stream.CONNECTING;
      streams.push(this);
    }
    close() {
      this.readyState = Stream.CLOSED;
    }
  }
  const keys = ['EventSource', 'window', 'document'];
  const originals = keys.map((k) => Object.getOwnPropertyDescriptor(globalThis, k));
  t.after(() =>
    keys.forEach((k, i) => {
      if (originals[i]) Object.defineProperty(globalThis, k, originals[i]);
      else delete globalThis[k];
    }),
  );
  let poll, tick, ready;
  globalThis.EventSource = Stream;
  globalThis.window = {
    setInterval(run) {
      poll = run;
      return 1;
    },
    setTimeout(run) {
      tick = run;
      return 2;
    },
    clearInterval() {},
    clearTimeout() {},
  };
  globalThis.document = {
    visibilityState: 'visible',
    addEventListener() {},
    removeEventListener() {},
  };
  const { watchWorkspace } = await load('api.ts');
  const stop = watchWorkspace(
    12,
    () =>
      new Promise((resolve) => {
        ready = resolve;
      }),
    () => false,
  );
  assert.equal(streams[0].url, '/api/events?after=12');
  streams[0].readyState = Stream.OPEN;
  poll();
  assert.equal(tick, undefined);
  document.visibilityState = 'hidden';
  streams[0].dispatchEvent(new Event('worker'));
  assert.equal(tick, undefined);
  document.visibilityState = 'visible';
  streams[0].dispatchEvent(new Event('worker'));
  let pending = tick();
  ready(13);
  await pending;
  assert.equal(streams.length, 1);

  streams[0].readyState = Stream.CONNECTING;
  poll();
  pending = tick();
  ready(15);
  await pending;
  assert.equal(streams.length, 1); // CONNECTING has its own native retry.
  streams[0].close();
  poll();
  pending = tick();
  ready(undefined);
  await pending;
  assert.equal(streams.length, 1);
  poll();
  pending = tick();
  ready(19);
  await pending;
  assert.equal(streams[1].url, '/api/events?after=19');
  streams[1].close();
  poll();
  pending = tick();
  stop();
  ready(21);
  await pending;
  assert.equal(streams.length, 2);
  tick = undefined;
  streams[1].dispatchEvent(new Event('worker'));
  assert.equal(tick, undefined);
});
