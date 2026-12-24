import type { Cookies } from '@sveltejs/kit';
import { apiRequest } from '#lib/api-helpers.js';
import type { components } from '#lib/api-schema.js';

type Schemas = components['schemas'];
type Context = { cookies: Cookies };

export const KINDS = ['cost', 'income', 'moved', 'other'] as const;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MONTH = /^20\d\d-(0[1-9]|1[0-2])$/;

/** The page's filters from its URL; anything else is dropped. */
export function billFilters(url: URL) {
  const get = (name: string) => (url.searchParams.get(name) ?? '').trim();
  const month = get('month');
  const kind = get('kind');
  const category = get('category');
  const vendor = get('vendor');
  return {
    month: MONTH.test(month) ? month : '',
    kind: (KINDS as readonly string[]).includes(kind) ? kind : '',
    category: UUID.test(category) ? category : '',
    vendor: UUID.test(vendor) ? vendor : '',
    search: get('search').slice(0, 200)
  };
}

export async function getBillsSummary(context: Context, month: string) {
  const query = month ? `?month=${month}` : '';
  const response: Schemas['BillsSummary'] = await apiRequest(
    `/bills/summary/${query}`,
    {},
    context
  );
  return response;
}

export async function listTransactions(context: Context, query: URLSearchParams) {
  const response: Schemas['LedgerTransactionPage'] = await apiRequest(
    `/bills/transactions/?${query}`,
    {},
    context
  );
  return response;
}

export async function listLedgerVendors(context: Context) {
  const response: Schemas['LedgerVendorPage'] = await apiRequest(
    '/bills/vendors/?limit=1000',
    {},
    context
  );
  return response;
}

export async function refreshBooks(context: Context) {
  await apiRequest('/bills/refresh/', { method: 'POST' }, context);
}
