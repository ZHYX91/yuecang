import {
  prepareTextSearch,
  type SearchBlock,
  type SearchOptions,
  type SearchPage,
} from './textSearch';

export type SearchInput = { blocks: SearchBlock[]; options: SearchOptions };
export type SearchRequest = { page: number; input?: SearchInput };
export type SearchResponse = { page: number; result?: SearchPage; error?: string };

let find: ((page: number) => SearchPage) | undefined;
self.onmessage = (event: MessageEvent<SearchRequest>) => {
  const { page, input } = event.data;
  try {
    if (input) find = prepareTextSearch(input.blocks, input.options);
    if (!find) throw new Error('请重新提交查找条件。');
    const response: SearchResponse = { page, result: find(page) };
    self.postMessage(response);
  } catch (error) {
    const response: SearchResponse = {
      page,
      error: error instanceof Error ? error.message : '查找未完成。',
    };
    self.postMessage(response);
  }
};
