<script lang="ts">
  import { enhance } from '$app/forms';
  import { resolve } from '$app/paths';
  import PageHeader from '#lib/v2/components/PageHeader.svelte';
  import Pagination from '#lib/v2/components/Pagination.svelte';
  import StatCard from '#lib/v2/components/StatCard.svelte';
  import { money, shortDate } from '#lib/v2/format.js';
  import type { PageProps } from './$types';

  let { data, form }: PageProps = $props();
  let busy = $state(false);

  const KIND_LABELS: Record<string, string> = {
    cost: 'Cost',
    income: 'Money in',
    moved: 'Moved',
    other: 'Other'
  };

  let currency = $derived(
    (data.forbidden ? '' : data.summary.accounts[0]?.currency) || data.org.currency || 'USD'
  );
  const amount = (cents: number | null | undefined) =>
    cents === null || cents === undefined ? 'No balance' : money(cents / 100, currency);

  function monthName(month: string) {
    const [year, number] = month.split('-').map(Number);
    return new Date(year, number - 1, 1).toLocaleDateString('en-US', {
      month: 'long',
      year: 'numeric'
    });
  }

  const when = (iso: string) =>
    new Date(iso).toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' });
</script>

<svelte:head><title>Bills</title></svelte:head>
<PageHeader title="Bills">
  {#snippet sub()}
    {#if !data.forbidden}
      From your books in LineLedger.
      {data.summary.last_success_at
        ? `Last refreshed ${when(data.summary.last_success_at)}.`
        : 'Not refreshed yet.'}
    {/if}
  {/snippet}
  {#snippet actions()}
    {#if !data.forbidden && data.summary.connected}
      <form
        method="POST"
        action="?/refresh"
        use:enhance={() => {
          busy = true;
          return async ({ update }) => {
            await update();
            busy = false;
          };
        }}
      >
        <button class="v2-btn v2-btn-primary" type="submit" disabled={busy}>
          {busy ? 'Refreshing…' : 'Refresh'}
        </button>
      </form>
    {/if}
  {/snippet}
</PageHeader>

<div class="v2-scroll v2-pad">
  {#if data.forbidden}
    <p>Only an admin can see Bills.</p>
  {:else}
    {@const summary = data.summary}
    {#if form?.error || summary.last_error}
      <p class="problem" role="alert">
        The last refresh failed: {form?.error || summary.last_error} The figures below are from the last
        good refresh.
      </p>
    {/if}
    {#if !summary.connected}
      <p>LineLedger is not connected for this organization.</p>
    {/if}
    {#if summary.hidden_entries}
      <p class="problem" role="alert">
        Costs are incomplete: LineLedger hid the details of {summary.hidden_entries} payroll
        {summary.hidden_entries === 1 ? 'entry' : 'entries'} from this key.
      </p>
    {/if}

    {#if summary.unfollowed_payments}
      <p class="problem" role="alert">
        Costs may be incomplete: {summary.unfollowed_payments}
        {summary.unfollowed_payments === 1 ? 'payment' : 'payments'} of something owed had no bill or
        pay run behind {summary.unfollowed_payments === 1 ? 'it' : 'them'}. See Type: Other.
      </p>
    {/if}

    {#if summary.accounts.length}
      <h2>Balances</h2>
      <div class="v2-stats">
        {#each summary.accounts as account (account.id)}
          <StatCard
            label={account.name}
            value={amount(account.balance_cents)}
            detail={account.subtype === 'credit_card' ? 'Owed on card' : 'In the account'}
          />
        {/each}
      </div>
    {/if}

    <form method="GET" class="filters">
      <label for="month">Month</label>
      <select class="v2-input" id="month" name="month" value={summary.month}>
        {#each summary.months.includes(summary.month) ? summary.months : [summary.month, ...summary.months] as month (month)}
          <option value={month}>{monthName(month)}</option>
        {/each}
      </select>
      <label for="kind">Type</label>
      <select class="v2-input" id="kind" name="kind" value={data.filters.kind}>
        <option value="">All types</option>
        {#each Object.entries(KIND_LABELS) as [value, label] (value)}
          <option {value}>{label}</option>
        {/each}
      </select>
      <label for="category">Category</label>
      <select class="v2-input" id="category" name="category" value={data.filters.category}>
        <option value="">All categories</option>
        {#each summary.categories as category (category.id)}
          <option value={category.id}>{category.name}</option>
        {/each}
      </select>
      {#if data.vendors.results.length}
        <label for="vendor">Vendor</label>
        <select class="v2-input" id="vendor" name="vendor" value={data.filters.vendor}>
          <option value="">All vendors</option>
          {#each data.vendors.results as vendor (vendor.id)}
            <option value={vendor.id}>{vendor.name}</option>
          {/each}
        </select>
      {/if}
      <label for="search">Search</label>
      <input class="v2-input" id="search" name="search" value={data.filters.search} />
      <button class="v2-btn" type="submit">Show</button>
    </form>

    <div class="v2-stats">
      <StatCard label="Money in" value={amount(summary.in_cents)} detail="Sales and interest" />
      <StatCard label="Costs" value={amount(summary.cost_cents)} detail="Paid out" />
      <StatCard label="Left over" value={amount(summary.left_cents)} detail="Money in less costs" />
      <StatCard
        label="Moved"
        value={amount(summary.moved_cents)}
        detail="Between accounts, not a cost"
      />
    </div>

    <div class="splits">
      {#each [{ title: 'Costs by vendor', rows: summary.by_vendor }, { title: 'Costs by category', rows: summary.by_category }] as split (split.title)}
        <section>
          <h2>{split.title}</h2>
          {#if split.rows.length}
            <ul class="v2-card">
              {#each split.rows as row (row.id ?? row.name)}
                <li>
                  <span>{row.name}</span><span class="v2-num">{amount(row.amount_cents)}</span>
                </li>
              {/each}
            </ul>
          {:else}
            <p>No costs this month.</p>
          {/if}
        </section>
      {/each}
    </div>

    <h2>Transactions, {monthName(summary.month)}</h2>
    {#if data.transactions.results.length}
      <table class="v2-table">
        <thead>
          <tr>
            <th>Date</th><th>Description</th><th>Vendor</th><th>Category</th><th>Account</th><th
              >Type</th
            ><th>Amount</th>
          </tr>
        </thead>
        <tbody>
          {#each data.transactions.results as row (row.id)}
            <tr>
              <td data-m="meta">{shortDate(row.date)}</td>
              <td data-m="title">{row.description || 'No description'}</td>
              <td data-m={row.vendor_name ? 'meta' : 'hide'}>{row.vendor_name ?? '—'}</td>
              <td data-m="meta">{row.category_name}</td>
              <td data-m="meta">{row.account_name ?? '—'}</td>
              <td data-m="tag">{KIND_LABELS[row.kind]}</td>
              <td data-m="lead" class="v2-num">{amount(row.amount_cents)}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    {:else}
      <p>No transactions match.</p>
    {/if}
    <Pagination
      {...data.paging}
      count={data.transactions.count}
      shown={data.transactions.results.length}
      label="Transaction pages"
    />

    <h2>Vendors</h2>
    {#if data.vendors.results.length}
      <table class="v2-table">
        <thead><tr><th>Name</th><th>Email</th><th>Phone</th><th>Paid, all time</th></tr></thead>
        <tbody>
          {#each data.vendors.results as vendor (vendor.id)}
            <tr>
              <td data-m="title">{vendor.name}</td>
              <td data-m="meta">{vendor.email || '—'}</td>
              <td data-m="meta">{vendor.phone || '—'}</td>
              <td data-m="lead" class="v2-num">{amount(vendor.paid_cents)}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    {:else}
      <p>No vendors in the books yet. Add them in LineLedger, then press Refresh.</p>
    {/if}
    <p class="v2-sub">
      To add or correct anything, change it in LineLedger, then press Refresh.
      <a href={resolve('/(app)/invoices')}>Invoices</a> hold what customers owe you.
    </p>
  {/if}
</div>

<style>
  h2 {
    font-size: 15px;
    font-weight: 600;
    margin: 20px 0 8px;
  }
  .filters {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
    margin: 16px 0;
  }
  .filters select,
  .filters input {
    width: auto;
    max-width: 100%;
    min-width: 0;
  }
  .filters select,
  .filters input,
  button {
    min-height: 44px;
  }
  .splits {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
    gap: 16px;
    margin-bottom: 8px;
  }
  ul {
    list-style: none;
    margin: 0;
    padding: 4px 14px;
  }
  li {
    display: flex;
    justify-content: space-between;
    gap: 12px;
    padding: 8px 0;
    overflow-wrap: anywhere;
  }
  .problem {
    color: var(--v2-danger, #b42318);
  }
  td {
    overflow-wrap: anywhere;
  }
</style>
