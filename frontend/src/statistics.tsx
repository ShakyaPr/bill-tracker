import { useEffect, useState, type ReactNode } from "react";
import { BarChart3, ChevronRight, CreditCard, FileText, ReceiptText, Wallet, Zap } from "lucide-react";
import { CsvExport } from "./dashboard-actions";
import {
  category, electricityUnits, formatMoney, latestPerAccount, monthLabel, monthlyBills, offsetMonth,
  readApi, totals, type Bill, type BillDetail, type Transaction,
} from "./data";
import { InstallmentAmounts } from "./installment-amounts";
import { installmentTotals } from "./installments";

const categories = ["Cards", "Utilities"] as const;
const percent = new Intl.NumberFormat("en-LK", { style: "percent", maximumFractionDigits: 1 });
const changePercent = new Intl.NumberFormat("en-LK", {
  style: "percent", maximumFractionDigits: 1, signDisplay: "exceptZero",
});
const tableAmount = new Intl.NumberFormat("en-LK", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const shortMonth = new Intl.DateTimeFormat("en-GB", { month: "short", year: "2-digit", timeZone: "UTC" });

function amounts(bills: Bill[], currency: string) {
  return {
    billed: totals(bills, "amount_due").get(currency) ?? 0,
    paid: totals(bills, "recorded_paid").get(currency) ?? 0,
    remaining: totals(bills, "recorded_remaining").get(currency) ?? 0,
  };
}

function ElectricityUsage({ bills, months }: { bills: Bill[]; months: string[] }) {
  const trend = months.map((month) => {
    const readings = latestPerAccount(monthlyBills(bills, month)).flatMap((bill) => {
      const units = bill.electricity_details?.units_consumed;
      return units == null ? [] : [Number(units)];
    });
    return { month, units: readings.length ? readings.reduce((sum, units) => sum + units, 0) : null };
  });
  const maxUnits = Math.max(1, ...trend.map(({ units }) => units ?? 0));
  const selectedMonth = months.at(-1);

  return <section className="card panel stats-electricity" aria-labelledby="electricity-usage-heading">
    <div className="section-heading">
      <div><h2 id="electricity-usage-heading">Electricity usage</h2><p>Monthly CEB consumption in kWh</p></div>
      <Zap className="section-icon" size={20} />
    </div>
    <div className="stats-panel-body">
      {trend.some(({ units }) => units !== null) ? <>
        <ul className="usage-chart" aria-label="Monthly electricity consumption">
          {trend.map(({ month, units }) => <li key={month} aria-current={month === selectedMonth ? "date" : undefined}>
            <time dateTime={month}>
              <span aria-hidden="true">{shortMonth.format(new Date(`${month}-01T00:00:00Z`))}</span>
              <span className="sr-only">{monthLabel(month)}</span>
            </time>
            <span className="usage-value stats-number">
              {units === null ? <><span aria-hidden="true">—</span><span className="sr-only">No reading</span></>
                : <>{electricityUnits.format(units)}<span className="sr-only"> kWh</span></>}
            </span>
            <span className="usage-track" aria-hidden="true">
              {units !== null && <span className="usage-bar" style={{ height: `${units / maxUnits * 100}%` }} />}
            </span>
          </li>)}
        </ul>
        {trend.some(({ units }) => units === null) && <p className="stats-note usage-note">A dash means no reading was imported for that month.</p>}
      </> : <p className="stats-empty">No electricity readings for this six-month period.</p>}
    </div>
  </section>;
}

function CardActivity({ statementIds, currency }: { statementIds: string; currency: string }) {
  const [results, setResults] = useState<PromiseSettledResult<BillDetail>[] | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!statementIds) return;
    const controller = new AbortController();
    const requests = statementIds.split(",").map((id) =>
      readApi<BillDetail>(`bills/${id}`, controller.signal),
    );
    Promise.allSettled(requests).then((items) => {
      if (!controller.signal.aborted) setResults(items);
    });
    return () => controller.abort();
  }, [statementIds, attempt]);

  const complete = results?.flatMap((item) =>
    item.status === "fulfilled" && item.value.transactions_status === "complete" ? [item.value] : [],
  ) ?? [];
  const failed = results?.some((item) => item.status === "rejected") ?? false;
  let debits = 0;
  let credits = 0;
  let count = 0;
  const installmentEntries: Transaction[] = [];
  const installmentStatements = [];
  for (const bill of complete) {
    const entries: Transaction[] = [];
    for (const transaction of bill.transactions) {
      const cents = Math.round(Number(transaction.amount) * 100);
      debits += Math.max(cents, 0);
      credits += Math.max(-cents, 0);
      count += 1;
      if (transaction.installment) {
        entries.push(transaction);
        installmentEntries.push(transaction);
      }
    }
    if (entries.length) installmentStatements.push({ bill, amounts: installmentTotals(entries) });
  }
  const installments = installmentTotals(installmentEntries);

  return <section className="card panel" aria-labelledby="card-activity-heading">
    <div className="section-heading">
      <div><h2 id="card-activity-heading">Card statement activity</h2><p>Itemized entries on this billing month's statements</p></div>
      <CreditCard className="section-icon" size={20} />
    </div>
    <div className="stats-panel-body">
      {!statementIds ? <p className="stats-empty">No card statements for this month and currency.</p>
        : !results ? <p className="stats-empty" role="status">Loading card transactions…</p>
        : <>
          {complete.length ? <dl className="stats-activity">
            <div><dt>Debits</dt><dd>{formatMoney(debits / 100, currency)}</dd></div>
            <div><dt>Credits</dt><dd>{formatMoney(credits / 100, currency)}</dd></div>
          </dl> : <p className="stats-empty">No complete itemized statements are available.</p>}
          <p className="stats-note">
            {count} {count === 1 ? "entry" : "entries"} from {complete.length} of {results.length} card {results.length === 1 ? "statement" : "statements"}.
            {complete.length > 0 && " Credits can include both refunds and card payments."}
          </p>
          {complete.length > 0 && <section className="stats-installments" aria-labelledby="installments-heading">
            <div className="stats-installments-heading">
              <h3 id="installments-heading">Installments</h3>
              {installments.count > 0 && <span>{installments.count} {installments.count === 1 ? "entry" : "entries"}</span>}
            </div>
            {installments.count > 0 ? <>
              <InstallmentAmounts totals={installments} currency={currency} otherDebits={debits - installments.charges - installments.fees} />
              <div className="installment-statements">
                {installmentStatements.map(({ bill, amounts }) => <a key={bill.id} className="provider-row" href={`#statement/${bill.id}/installments`}>
                  <span className="provider-name"><strong>{bill.provider}</strong><small>{bill.account_ref} · {amounts.count} {amounts.count === 1 ? "entry" : "entries"}</small></span>
                  <span className="provider-total">
                    {amounts.charges + amounts.fees > 0 && formatMoney((amounts.charges + amounts.fees) / 100, currency)}
                    {amounts.credits > 0 && <small>{formatMoney(amounts.credits / 100, currency)} in credits</small>}
                  </span>
                  <ChevronRight size={16} />
                </a>)}
              </div>
            </> : <p className="stats-empty">No installments detected in the available statements.</p>}
          </section>}
          {failed && <div className="stats-retry">
            <p>Some statements could not load.</p>
            <button type="button" className="text-button" onClick={() => {
              setResults(null);
              setAttempt((value) => value + 1);
            }}>Retry card activity</button>
          </div>}
        </>}
    </div>
  </section>;
}

export function Statistics({ bills, month, monthPicker }: { bills: Bill[]; month: string; monthPicker: ReactNode }) {
  const currencies = [...new Set(bills.map((bill) => bill.currency))].sort();
  const [selectedCurrency, setSelectedCurrency] = useState("");
  const currency = currencies.includes(selectedCurrency) ? selectedCurrency
    : currencies.includes("LKR") ? "LKR" : currencies[0];
  const history = bills.filter((bill) => bill.currency === currency);
  // Use the same statement per account that contributes to the monthly overview.
  const months = Array.from({ length: 6 }, (_, index) => offsetMonth(month, index - 5));
  const trend = months.map((billingMonth) => {
    const statements = latestPerAccount(monthlyBills(history, billingMonth));
    return { month: billingMonth, statements, ...amounts(statements, currency) };
  });
  const current = trend[5];
  const prior = trend[4];
  const maxBilled = Math.max(1, ...trend.map((entry) => entry.billed));
  const comparison = current.statements.length && prior.billed > 0
    ? `${changePercent.format((current.billed - prior.billed) / prior.billed)} vs ${monthLabel(prior.month)}`
    : "No prior month comparison";
  const groups = categories.map((name) => {
    const statements = current.statements.filter((bill) => category(bill) === name);
    return { name, statements, ...amounts(statements, currency) };
  });
  const providers = groups.flatMap(({ name, statements }) => {
    const byProvider = new Map<string, Bill[]>();
    for (const bill of statements) {
      const group = byProvider.get(bill.provider) ?? [];
      group.push(bill);
      byProvider.set(bill.provider, group);
    }
    return [...byProvider].map(([provider, bills]) => ({
      category: name, provider, bills, ...amounts(bills, currency),
    })).sort((a, b) => b.billed - a.billed || a.provider.localeCompare(b.provider));
  });
  const cardIds = groups[0].statements.map(({ id }) => id).join(",");
  const money = (cents: number) => formatMoney(cents / 100, currency);
  const outstanding = current.statements.filter((bill) => Number(bill.recorded_remaining) > 0).length;
  const settled = current.statements.filter((bill) => bill.payment_status === "paid").length;

  return <div className="statistics">
    <div className="page-heading">
      <div><h1>Expense statistics</h1><p>Compare statement balances, recorded payments, card activity, and electricity usage.</p></div>
      {currency && <div className="stats-controls">
        {currencies.length > 1 && <label className="stats-currency">
          <span>Currency</span>
          <select value={currency} onChange={(event) => setSelectedCurrency(event.target.value)}>
            {currencies.map((value) => <option key={value}>{value}</option>)}
          </select>
        </label>}
        {monthPicker}
        <CsvExport month={month} />
      </div>}
    </div>
    {!currency ? <div className="card panel stats-empty-page">
      <BarChart3 size={27} /><h2>No statements yet</h2><p>Statistics will appear after your first import.</p>
    </div> : <>
      <section className="overview-grid stats-summary" aria-label={`Statement totals for ${monthLabel(month)}`}>
        <div className="card balance-card">
          <div className="balance-content">
            <span className="balance-label"><FileText size={17} /> Total billed</span>
            <strong className="balance-amount">{current.statements.length ? money(current.billed) : "—"}</strong>
            <span className="balance-footer">{current.statements.length ? comparison : "No statements for this month and currency"}</span>
          </div>
          <div className="balance-art" aria-hidden="true"><span /><span /><span /><span /><span /></div>
        </div>
        <div className="card metric"><span className="metric-icon"><Wallet size={18} /></span>
          <span className="muted">Recorded payments</span>
          <strong>{current.statements.length ? money(current.paid) : "—"}</strong>
          <small>{settled} {settled === 1 ? "statement" : "statements"} marked paid</small>
        </div>
        <div className="card metric"><span className="metric-icon stats-open-icon"><ReceiptText size={18} /></span>
          <span className="muted">Still to pay</span>
          <strong>{current.statements.length ? money(current.remaining) : "—"}</strong>
          <small>{outstanding} {outstanding === 1 ? "statement" : "statements"} with a balance</small>
        </div>
      </section>

      <div className="stats-grid">
        <section className="card panel" aria-labelledby="billing-trend-heading">
          <div className="section-heading">
            <div><h2 id="billing-trend-heading">Billing trend</h2><p>{monthLabel(trend[0].month)} to {monthLabel(month)} · {currency}</p></div>
            <BarChart3 className="section-icon" size={20} />
          </div>
          <ul className="stats-trend">
            {trend.map((entry) => <li key={entry.month} className={entry.month === month ? "stats-trend-selected" : undefined}>
              <time dateTime={entry.month}>{shortMonth.format(new Date(`${entry.month}-01T00:00:00Z`))}</time>
              <meter aria-hidden="true" min={0} max={maxBilled} value={entry.billed} />
              <span className={entry.statements.length ? "stats-number" : "stats-missing"}>
                {entry.statements.length ? money(entry.billed) : "No statements"}
              </span>
            </li>)}
          </ul>
          <p className="stats-chart-note">Statement balances may include amounts carried forward from earlier months.</p>
        </section>
        <section className="card panel" aria-labelledby="category-breakdown-heading">
          <div className="section-heading">
            <div><h2 id="category-breakdown-heading">Billed by category</h2><p>{monthLabel(month)} · {currency}</p></div>
          </div>
          <div className="stats-panel-body">
            {current.statements.length ? <ul className="stats-categories">
              {groups.map(({ name, billed, statements }) => {
                const Icon = name === "Cards" ? CreditCard : Zap;
                return <li key={name}>
                  <div className="stats-category-title">
                    <span className={name === "Cards" ? "provider-icon" : "provider-icon utility-icon"}><Icon size={17} /></span>
                    <div><strong>{name}</strong><small>{statements.length} {statements.length === 1 ? "account" : "accounts"}</small></div>
                    <strong className="stats-number">{money(billed)}</strong>
                  </div>
                  <div className="stats-category-bar">
                    <meter aria-hidden="true" min={0} max={Math.max(1, current.billed)} value={billed} />
                    <small>{current.billed ? percent.format(billed / current.billed) : "0%"}</small>
                  </div>
                </li>;
              })}
            </ul> : <p className="stats-empty">No category totals for this month and currency.</p>}
          </div>
        </section>
      </div>

      <ElectricityUsage bills={bills} months={months} />

      <section className="card panel stats-providers" aria-labelledby="provider-breakdown-heading">
        <div className="section-heading">
          <div><h2 id="provider-breakdown-heading">Provider breakdown</h2><p>Latest statement per account · {monthLabel(month)} · {currency}</p></div>
          <a className="text-button" href="#monthly">View statements</a>
        </div>
        {providers.length ? <div className="table-scroll" role="region" aria-label="Provider breakdown table" tabIndex={0}><table>
          <thead><tr><th scope="col">Provider</th><th scope="col">Billed</th><th scope="col">Recorded</th><th scope="col">Still to pay</th></tr></thead>
          <tbody>{providers.map((row) => <tr key={JSON.stringify([row.category, row.provider])}>
            <th scope="row"><span>{row.provider}</span><small>{row.category} · {row.bills.length} {row.bills.length === 1 ? "account" : "accounts"}</small></th>
            <td className="table-money">{tableAmount.format(row.billed / 100)}</td>
            <td>{tableAmount.format(row.paid / 100)}</td>
            <td className="table-money">{tableAmount.format(row.remaining / 100)}</td>
          </tr>)}</tbody>
        </table></div> : <p className="stats-empty stats-panel-body">No providers billed in this month and currency.</p>}
      </section>

      <CardActivity key={`${currency}:${cardIds}`} statementIds={cardIds} currency={currency} />
    </>}
  </div>;
}
