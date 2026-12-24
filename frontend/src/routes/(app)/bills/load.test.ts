import { beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  getBillsSummary: vi.fn(),
  listTransactions: vi.fn(),
  listLedgerVendors: vi.fn(),
  refreshBooks: vi.fn()
}));
vi.mock('#lib/server/v2/bills.js', async (original) => ({
  ...(await original<typeof import('#lib/server/v2/bills.js')>()),
  ...api
}));

import { actions, load } from './+page.server.js';

const event = (query = '') => ({ url: new URL(`http://app.test/bills${query}`) }) as never;

describe('bills page', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.getBillsSummary.mockResolvedValue({ month: '2026-11' });
    api.listTransactions.mockResolvedValue({ count: 0, results: [] });
    api.listLedgerVendors.mockResolvedValue({ results: [] });
  });

  it('passes the filters and the shown month to the transaction list', async () => {
    const data = await load(event('?kind=cost&search=host'));
    expect(data).toMatchObject({ forbidden: false });
    const query: URLSearchParams = api.listTransactions.mock.calls[0][1];
    expect(query.get('month')).toBe('2026-11');
    expect(query.get('kind')).toBe('cost');
    expect(query.get('search')).toBe('host');
  });

  it('says only an admin may look instead of failing', async () => {
    api.getBillsSummary.mockRejectedValue({ status: 403 });
    expect(await load(event())).toEqual({ forbidden: true });
  });

  it('reports a failed refresh', async () => {
    api.refreshBooks.mockRejectedValue(new Error('made up'));
    expect(await actions.refresh(event())).toMatchObject({ status: 400 });
  });
});
