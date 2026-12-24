import { fail } from '@sveltejs/kit';
import {
  billFilters,
  getBillsSummary,
  listLedgerVendors,
  listTransactions,
  refreshBooks
} from '#lib/server/v2/bills.js';
import { readPaging, withPaging } from '#lib/server/v2/paging.js';
import { readableError } from '#lib/server/v2/form-errors.js';
import { apiStatus } from '#lib/api-errors.js';
import type { Actions, PageServerLoad } from './$types';

/** The books, read-only. Every route behind this page is admin only. */
export const load: PageServerLoad = async (event) => {
  const filters = billFilters(event.url);
  try {
    const summary = await getBillsSummary(event, filters.month);
    const query = withPaging(new URLSearchParams(), event.url);
    query.set('month', summary.month);
    for (const name of ['kind', 'category', 'vendor', 'search'] as const) {
      if (filters[name]) query.set(name, filters[name]);
    }
    const [transactions, vendors] = await Promise.all([
      listTransactions(event, query),
      listLedgerVendors(event)
    ]);
    return {
      forbidden: false as const,
      summary,
      transactions,
      vendors,
      filters,
      paging: readPaging(event.url)
    };
  } catch (err) {
    if (apiStatus(err) === 403) return { forbidden: true as const };
    throw err;
  }
};

export const actions: Actions = {
  async refresh(event) {
    try {
      await refreshBooks(event);
    } catch (err) {
      return fail(400, { error: readableError(err, 'Could not refresh.') });
    }
    return { refreshed: true };
  }
};
