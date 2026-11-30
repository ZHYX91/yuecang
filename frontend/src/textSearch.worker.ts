import { findTextPage, type SearchBlock, type SearchOptions } from './textSearch';

self.onmessage = (
  event: MessageEvent<{ blocks: SearchBlock[]; options: SearchOptions; page: number }>,
) => {
  const { blocks, options, page } = event.data;
  try {
    self.postMessage({ result: findTextPage(blocks, options, page) });
  } catch (error) {
    self.postMessage({ error: error instanceof Error ? error.message : '查找未完成。' });
  }
};
