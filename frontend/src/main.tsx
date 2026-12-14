import { StrictMode, useEffect, useRef, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowDownRight, ArrowLeft, ArrowRight, BarChart3, CalendarDays, Check, ChevronDown,
  ChevronLeft, ChevronRight, CircleAlert, Clock3, CreditCard, FileText, LayoutGrid, ReceiptText,
  Pencil, Plus, RefreshCw, Search, Zap,
} from "lucide-react";
import "@fontsource-variable/inter";
import "@fontsource-variable/manrope";
import {
  allBills, category, dateLabel, formatMoney, latestPerAccount, localMonth, monthLabel,
  monthlyBills, offsetMonth, readApi, savePayment, statusLabels, todayInColombo, totals,
  type Bill, type BillDetail, type Payment, type PaymentStatus, type SyncStatus, type Totals,
} from "./data";
import { GmailSyncButton } from "./dashboard-actions";
import { InstallmentAmounts } from "./installment-amounts";
import { installmentTotals } from "./installments";
import { Statistics } from "./statistics";
import "./styles.css";

type Route = { view: "monthly" | "statistics" } | { view: "statement"; id: number; showInstallments: boolean };
type Filter = "All" | "Cards" | "Utilities";
const electricityUnits = new Intl.NumberFormat("en-LK", { maximumFractionDigits: 2 });

function currentRoute(): Route {
  const statement = /^#statement\/(\d+)(\/installments)?$/.exec(location.hash);
  if (statement) return { view: "statement", id: Number(statement[1]), showInstallments: Boolean(statement[2]) };
  return { view: location.hash === "#statistics" ? "statistics" : "monthly" };
}

function Status({ status }: { status: PaymentStatus }) {
  const Icon = status === "paid" || status === "no_payment_due" ? Check : Clock3;
  return <span className={`status status-${status}`}><Icon size={13} />{statusLabels[status]}</span>;
}

function CurrencyTotal({ values }: { values: Totals }) {
  if (!values.size) return <span>—</span>;
  return <>{[...values].map(([currency, cents]) => <span key={currency}>{formatMoney(cents / 100, currency)}</span>)}</>;
}

function ProviderIcon({ bill }: { bill: Bill }) {
  const utility = category(bill) === "Utilities";
  return <span className={`provider-icon ${utility ? "utility-icon" : ""}`}>{utility ? <Zap size={18} /> : <CreditCard size={18} />}</span>;
}

function Blank({ icon, title, children }: { icon: ReactNode; title: string; children?: ReactNode }) {
  return <div className="blank"><span className="blank-icon">{icon}</span><strong>{title}</strong>{children && <p>{children}</p>}</div>;
}

function MonthPicker({ month, months, onChange }: {
  month: string; months: string[]; onChange: (month: string) => void;
}) {
  const index = months.indexOf(month);
  return <div className="month-picker">
    <button type="button" aria-label="Previous month" disabled={index >= months.length - 1} onClick={() => onChange(months[index + 1])}><ChevronLeft size={17} /></button>
    <label className="month-select"><CalendarDays size={16} /><select aria-label="Billing month" value={month} onChange={(event) => onChange(event.target.value)}>
      {months.map((value) => <option value={value} key={value}>{monthLabel(value)}</option>)}
    </select><ChevronDown size={14} /></label>
    <button type="button" aria-label="Next month" disabled={index <= 0} onClick={() => onChange(months[index - 1])}><ChevronRight size={17} /></button>
  </div>;
}

function Dashboard({ bills, month, months, onMonth }: { bills: Bill[]; month: string; months: string[]; onMonth: (value: string) => void }) {
  const [filter, setFilter] = useState<Filter>("All");
  const statements = monthlyBills(bills, month);
  const current = latestPerAccount(statements);
  const isCurrentMonth = month === localMonth;
  const paymentBills = latestPerAccount(bills);
  const latestIds = new Set(paymentBills.map(({ id }) => id));
  const currentIds = new Set(current.map(({ id }) => id));
  const filtered = statements.filter((bill) => filter === "All" || category(bill) === filter);
  const showPaymentStatus = filtered.some((bill) => latestIds.has(bill.id));
  const openCount = current.filter((bill) => Number(bill.recorded_remaining) > 0).length;
  const recordedCount = current.filter((bill) => Number(bill.recorded_paid) > 0).length;
  const cards = current.filter((bill) => category(bill) === "Cards");
  const utilities = current.filter((bill) => category(bill) === "Utilities");

  return <>
    <div className="page-heading">
      <div><h1>Monthly overview</h1><p>Your statements and recorded payments, month by month.</p></div>
      <MonthPicker month={month} months={months} onChange={onMonth} />
    </div>

    <section className="overview-grid" aria-label="Monthly totals">
      <div className="card balance-card">
        <div className="balance-content">
          <span className="balance-label"><ReceiptText size={17} /> Total still to pay</span>
          <strong className="balance-amount"><CurrencyTotal values={totals(current, "recorded_remaining")} /></strong>
          <span className="balance-footer">{openCount} {openCount === 1 ? "bill" : "bills"} with a remaining balance</span>
        </div>
        <div className="balance-art" aria-hidden="true"><span /><span /><span /><span /><span /></div>
      </div>
      <div className="card metric">
        <span className="metric-icon"><FileText size={19} /></span>
        <span className="muted">Total billed</span>
        <strong><CurrencyTotal values={totals(current, "amount_due")} /></strong>
        <small>{current.length} {current.length === 1 ? "account" : "accounts"} this month</small>
      </div>
      <div className="card metric">
        <span className="metric-icon paid-icon"><ArrowDownRight size={20} /></span>
        <span className="muted">{isCurrentMonth ? "Payments recorded" : "Amount settled"}</span>
        <strong><CurrencyTotal values={totals(current, "recorded_paid")} /></strong>
        <small>{recordedCount} {recordedCount === 1 ? "bill has" : "bills have"} {isCurrentMonth ? "payments" : "a recorded settlement"}</small>
      </div>
    </section>

    <div className="middle-grid">
      <section className="card panel" aria-labelledby="provider-heading">
        <div className="section-heading"><div><h2 id="provider-heading">Payable by provider</h2><p>Latest bill for each account in {monthLabel(month)}.</p></div></div>
        {current.length ? <div className="provider-groups">
          {([["Cards", cards], ["Utilities", utilities]] as const).filter(([, group]) => group.length > 0).map(([title, group]) =>
            <div key={title}><div className="group-title"><span>{title}</span><strong><CurrencyTotal values={totals(group, "recorded_remaining")} /></strong></div>
              {group.map((bill) => <a className="provider-row" href={`#statement/${bill.id}`} key={bill.id}>
                <ProviderIcon bill={bill} /><div className="provider-name"><strong>{bill.provider}</strong><small>{bill.account_ref}
                  {bill.electricity_details?.units_consumed != null && ` · ${electricityUnits.format(Number(bill.electricity_details.units_consumed))} kWh`}
                </small></div>
                <span className="provider-total">{formatMoney(bill.recorded_remaining, bill.currency)}
                  {bill.recorded_remaining !== bill.amount_due && <small>Billed {formatMoney(bill.amount_due, bill.currency)}</small>}
                </span><ChevronRight size={16} />
              </a>)}
            </div>,
          )}
        </div> : <Blank icon={<ReceiptText size={21} />} title="No bills for this month">Choose another month to see its balances.</Blank>}
      </section>

      <section className="card panel" aria-labelledby="payment-heading">
        <div className="section-heading"><div><h2 id="payment-heading">Latest statement payments</h2><p>Most recent statement for each account</p></div><Clock3 size={19} className="section-icon" /></div>
        {paymentBills.length > 0 ? <div className="payment-status-rows">
          {paymentBills.map((bill) => <a className="payment-status-row" key={bill.id} href={`#statement/${bill.id}`}>
            <ProviderIcon bill={bill} /><div className="provider-name"><strong>{bill.provider}</strong><small>{monthLabel(bill.period_end.slice(0, 7))} · {bill.account_ref}</small></div><Status status={bill.payment_status} />
          </a>)}
          <p className="status-note"><CircleAlert size={14} /> Open a statement to record a payment.</p>
        </div> : <Blank icon={<Clock3 size={21} />} title="No statements yet">Payment status will appear after your first statement import.</Blank>}
      </section>
    </div>

    <section className="card panel statements-panel" aria-labelledby="statement-heading">
      <div className="section-heading statement-heading">
        <div><h2 id="statement-heading">Statements</h2><p>{monthLabel(month)} · {statements.length} {statements.length === 1 ? "statement" : "statements"}</p></div>
        <div className="filters" aria-label="Filter statements">{(["All", "Cards", "Utilities"] as const).map((value) =>
          <button type="button" key={value} aria-pressed={value === filter} onClick={() => setFilter(value)}>{value}</button>,
        )}</div>
      </div>
      {filtered.length > 0 ? <div className="table-scroll"><table className="bills-table">
        <thead><tr><th scope="col">Provider</th><th scope="col">Period end</th><th scope="col">Due date</th><th scope="col">Billed</th>{showPaymentStatus && <th scope="col">Status</th>}<th scope="col"><span className="sr-only">Open</span></th></tr></thead>
        <tbody>{filtered.map((bill) => <tr key={bill.id}>
          <td><a className="statement-link" href={`#statement/${bill.id}`}><ProviderIcon bill={bill} /><span><strong>{bill.provider}</strong><small>{bill.account_ref}{!currentIds.has(bill.id) ? " · Earlier statement" : ""}</small></span></a></td>
          <td>{dateLabel(bill.period_end)}</td><td>{dateLabel(bill.due_date)}</td>
          <td className="table-money">{formatMoney(bill.amount_due, bill.currency)}</td>{showPaymentStatus && <td>{latestIds.has(bill.id) ? <Status status={bill.payment_status} /> : "—"}</td>}
          <td><a className="row-arrow" href={`#statement/${bill.id}`} aria-label={`View ${bill.provider} statement for ${dateLabel(bill.period_end)}`}><ArrowRight size={17} /></a></td>
        </tr>)}</tbody>
      </table></div> : <Blank icon={<FileText size={22} />} title={statements.length ? "No statements match this filter" : "No statements for this month"} />}
    </section>
  </>;
}

function PaymentPanel({ bill, onUpdated }: { bill: BillDetail; onUpdated: (value: BillDetail) => void }) {
  const [entry, setEntry] = useState<"new" | Payment | null>(null);
  const [amount, setAmount] = useState("");
  const [date, setDate] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const attempt = useRef<{ input: string; key: string } | null>(null);

  function open(payment: "new" | Payment) {
    setError("");
    setNotice("");
    attempt.current = null;
    setEntry(payment);
    setAmount(payment === "new" ? Number(bill.recorded_remaining) > 0 ? bill.recorded_remaining : "" : payment.amount);
    setDate(payment === "new" ? todayInColombo() : payment.payment_date ?? todayInColombo());
  }

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || entry === null) return;
    const normalized = amount.trim();
    if (!/^\d{1,12}(?:\.\d{1,2})?$/.test(normalized) || Number(normalized) <= 0 || !date) {
      setError("Enter a positive amount with up to two decimal places and a payment date.");
      return;
    }
    const input = { amount: normalized, payment_date: date };
    const signature = JSON.stringify(input);
    if (attempt.current?.input !== signature) {
      attempt.current = { input: signature, key: crypto.randomUUID() };
    }
    setSaving(true);
    setError("");
    try {
      await savePayment(bill.id, input, attempt.current.key, entry === "new" ? undefined : entry.id);
      const updated = await readApi<BillDetail>(`bills/${bill.id}`, new AbortController().signal);
      onUpdated(updated);
      setEntry(null);
      setNotice(entry === "new" ? "Payment recorded." : "Payment updated.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not save the payment.");
    } finally {
      setSaving(false);
    }
  }

  return <section className="card panel payments-panel" aria-labelledby="recorded-payments-heading">
    <div className="section-heading statement-heading"><div><h2 id="recorded-payments-heading">Recorded payments</h2>
      {!bill.payments.length && <p>No payments have been recorded for this statement.</p>}
    </div><button className="primary-button" type="button" onClick={() => open("new")} disabled={saving} aria-expanded={entry === "new"}><Plus size={16} /> Record payment</button></div>
    {bill.payments.map((payment) => <div className="payment-row" key={payment.id}>
      <span>{payment.payment_date ? dateLabel(payment.payment_date) : "Historical settlement confirmed"}</span>
      <strong>{formatMoney(payment.amount, bill.currency)}</strong>
      {payment.payment_date && <button className="text-button edit-payment" type="button" onClick={() => open(payment)} disabled={saving} aria-label={`Edit payment from ${dateLabel(payment.payment_date)}`}><Pencil size={14} /> Edit</button>}
    </div>)}
    {entry !== null && <form className="payment-form" onSubmit={submit}>
      <h3>{entry === "new" ? "Record a payment" : "Edit payment"}</h3>
      <label>Amount ({bill.currency})<input autoFocus type="text" inputMode="decimal" value={amount} onChange={(event) => setAmount(event.target.value)} disabled={saving} required /></label>
      <label>Payment date<input type="date" value={date} max={todayInColombo()} onChange={(event) => setDate(event.target.value)} disabled={saving} required /></label>
      {error && <p className="payment-message error" role="alert">{error}</p>}
      <div className="payment-actions"><button className="text-button" type="button" onClick={() => setEntry(null)} disabled={saving}>Cancel</button>
        <button className="primary-button" type="submit" disabled={saving}>{saving ? "Saving…" : "Save payment"}</button></div>
    </form>}
    {notice && <p className="payment-message" role="status"><Check size={15} /> {notice}</p>}
  </section>;
}

const transactionFilters = ["All", "Installments", "Other"] as const;

function StatementTransactions({ bill, showInstallments }: { bill: BillDetail; showInstallments: boolean }) {
  const [filter, setFilter] = useState<typeof transactionFilters[number]>(showInstallments ? "Installments" : "All");
  const [query, setQuery] = useState("");
  const section = useRef<HTMLElement>(null);
  useEffect(() => {
    if (showInstallments) section.current?.focus();
  }, [showInstallments]);
  const transactions = bill.transactions;
  const installmentCount = transactions.filter(({ installment }) => installment).length;
  const search = query.trim().toLocaleLowerCase();
  const matches = transactions.filter(({ description, installment }) => {
    const matchesFilter = filter === "All" || (filter === "Installments" ? installment : !installment);
    return matchesFilter && description.toLocaleLowerCase().includes(search);
  });
  const installmentAmounts = installmentTotals(matches);
  const emptyTitle = search ? "No matching transactions"
    : bill.transactions_status === "needs_review" ? "Transaction import needs review"
    : !transactions.length ? "No itemized transactions"
    : filter === "Installments" ? "No installment entries detected"
    : "No other transactions";

  return <section className="card panel statements-panel transaction-panel" aria-labelledby="transaction-heading" ref={section} tabIndex={-1}>
    <div className="section-heading statement-heading">
      <div><h2 id="transaction-heading">Transactions</h2><p>{matches.length} {matches.length === 1 ? "entry" : "entries"}{filter !== "All" || search ? ` of ${transactions.length}` : ""}</p></div>
      <label className="search"><Search size={17} /><input type="search" aria-label="Search transactions" placeholder="Search transactions" value={query} onChange={(event) => setQuery(event.target.value)} /></label>
    </div>
    {transactions.length > 0 && <div className="transaction-filters">
      <div className="filters" role="group" aria-label="Filter transactions">
        {transactionFilters.map((value) => <button type="button" key={value} aria-pressed={filter === value} onClick={() => setFilter(value)}>
          {value}{value === "Installments" ? ` (${installmentCount})` : ""}
        </button>)}
      </div>
      {filter === "Installments" && installmentAmounts.count > 0 &&
        <InstallmentAmounts totals={installmentAmounts} currency={bill.currency} />}
    </div>}
    {matches.length ? <div className="table-scroll"><table className="transactions-table">
      <thead><tr><th scope="col">Transaction date</th><th scope="col">Posted</th><th scope="col">Description</th><th scope="col">Amount</th></tr></thead>
      <tbody>{matches.map((item) => <tr key={item.id}>
        <td>{dateLabel(item.transaction_date)}<small className="transaction-posted-mobile">Posted {dateLabel(item.posted_date)}</small></td>
        <td>{dateLabel(item.posted_date)}</td>
        <td className="transaction-description">{item.description}
          {item.installment && <small className="installment-tag">
            {item.installment.kind === "fees" ? "Installment fee or interest" : item.installment.kind === "credits" ? "Installment credit" : "Installment"}
            {item.installment.progress && ` · ${item.installment.progress.current} of ${item.installment.progress.total}`}
          </small>}
        </td>
        <td className={`table-money ${Number(item.amount) < 0 ? "credit" : ""}`}>{formatMoney(item.amount, item.currency)}
          {item.original_amount !== null && item.original_currency && <small>{formatMoney(item.original_amount, item.original_currency)}</small>}
        </td>
      </tr>)}</tbody>
    </table></div> : <Blank icon={<ReceiptText size={22} />} title={emptyTitle} />}
  </section>;
}

function ElectricityBreakdown({ bill }: { bill: BillDetail }) {
  const details = bill.electricity_details;
  const money = (value: string | null) => value === null ? "Unavailable" : formatMoney(value, bill.currency);
  return <section className="card panel electricity-breakdown" aria-labelledby="electricity-heading">
    <div className="section-heading">
      <div><h2 id="electricity-heading">Electricity bill breakdown</h2><p>Amounts reported by CEB for this billing period</p></div>
      <Zap size={19} />
    </div>
    {details ? <dl>
      <div><dt>Units consumed</dt><dd>{details.units_consumed === null ? "Unavailable" : `${electricityUnits.format(Number(details.units_consumed))} kWh`}</dd></div>
      <div><dt>Charge for units consumed</dt><dd>{money(details.units_charge)}</dd></div>
      <div><dt>This month's charge</dt><dd>{money(details.current_month_charge)}</dd></div>
      <div><dt>Payments reported by CEB</dt><dd>{money(details.payments_received)}</dd></div>
      <div className="electricity-total"><dt>Total due on the bill</dt><dd>{formatMoney(bill.amount_due, bill.currency)}</dd></div>
    </dl> : <p className="electricity-notice">The original CEB PDF could not be used to fill in the bill breakdown.</p>}
  </section>;
}

function Statement({ id, showInstallments, onPaymentSaved }: {
  id: number; showInstallments: boolean; onPaymentSaved: (bill: Bill) => void;
}) {
  const [bill, setBill] = useState<BillDetail | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    readApi<BillDetail>(`bills/${id}`, controller.signal).then(setBill)
      .catch((reason: Error) => { if (!controller.signal.aborted) setError(reason.message); });
    return () => controller.abort();
  }, [id, attempt]);
  return <>
    <a className="back-link" href="#monthly"><ArrowLeft size={16} /> Monthly overview</a>
    {!bill && (error ? <section className="card panel"><Blank icon={<CircleAlert size={22} />} title={error}>
      <button className="text-button" onClick={() => { setError(""); setAttempt(attempt + 1); }}>Try again</button>
    </Blank></section> : <div className="card panel loading" role="status">Loading statement…</div>)}
    {bill && <>
      <div className="page-heading detail-heading"><div className="detail-title"><ProviderIcon bill={bill} /><div><h1>{bill.provider}</h1><p>{bill.account_ref} · {monthLabel(bill.period_end.slice(0, 7))} statement</p></div></div><Status status={bill.payment_status} /></div>
      <section className="overview-grid statement-metrics" aria-label="Statement amounts">
        <div className="card balance-card"><div className="balance-content"><span className="balance-label"><ReceiptText size={17} /> Remaining to pay</span><strong className="balance-amount">{formatMoney(bill.recorded_remaining, bill.currency)}</strong><span className="balance-footer">Due {bill.due_date ? dateLabel(bill.due_date) : "date unavailable"}</span></div><div className="balance-art" aria-hidden="true"><span /><span /><span /><span /></div></div>
        <div className="card metric"><span className="metric-icon"><FileText size={19} /></span><span className="muted">Statement total</span><strong>{formatMoney(bill.amount_due, bill.currency)}</strong><small>{bill.minimum_payment !== null ? `Minimum due ${formatMoney(bill.minimum_payment, bill.currency)}` : "Amount shown on statement"}</small></div>
        <div className="card metric"><span className="metric-icon paid-icon"><ArrowDownRight size={20} /></span><span className="muted">Payments recorded</span><strong>{formatMoney(bill.recorded_paid, bill.currency)}</strong><small>{bill.payments.length} {bill.payments.length === 1 ? "payment" : "payments"}</small></div>
      </section>
      <section className="card panel detail-facts" aria-label="Statement dates">
        <div><span>Statement date</span><strong>{dateLabel(bill.statement_date)}</strong></div>
        <div><span>Billing period</span><strong>{bill.period_start ? `${dateLabel(bill.period_start)} – ` : "Ending "}{dateLabel(bill.period_end)}</strong></div>
        <div><span>Due date</span><strong>{bill.due_date ? dateLabel(bill.due_date) : "Unavailable on statement"}</strong></div>
      </section>
      {(bill.electricity_details || bill.electricity_issue) && <ElectricityBreakdown bill={bill} />}
      <PaymentPanel bill={bill} onUpdated={(updated) => { setBill(updated); onPaymentSaved(updated); }} />
      {category(bill) === "Cards" && <StatementTransactions bill={bill} showInstallments={showInstallments} />}
    </>}
  </>;
}

function App() {
  const [route, setRoute] = useState(currentRoute);
  const [bills, setBills] = useState<Bill[]>([]);
  const [sync, setSync] = useState<SyncStatus | null>(null);
  const [month, setMonth] = useState(new URLSearchParams(location.search).get("month") ?? "");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [syncNotice, setSyncNotice] = useState("");
  const main = useRef<HTMLElement>(null);
  useEffect(() => {
    const change = () => { setRoute(currentRoute()); window.scrollTo(0, 0); main.current?.focus(); };
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    allBills(signal).then((items) => {
      setBills(items);
      setLoading(false);
    }).catch((reason: Error) => {
      if (!signal.aborted) { setError(reason.message); setLoading(false); }
    });
    readApi<SyncStatus>("sync/status", signal).then(setSync).catch(() => { /* Bills can load independently. */ });
    return () => controller.abort();
  }, [refresh]);

  const available = bills.map((bill) => bill.period_end.slice(0, 7)).sort();
  const newest = available.at(-1) ?? localMonth;
  const first = available[0] && available[0] < localMonth ? available[0] : localMonth;
  const months = [];
  for (let value = newest > localMonth ? newest : localMonth; value >= first; value = offsetMonth(value, -1)) months.push(value);
  const selected = months.includes(month) ? month : newest;
  const onMonth = (value: string) => {
    setMonth(value);
    const url = new URL(location.href);
    url.searchParams.set("month", value);
    history.replaceState(null, "", url);
  };
  const onRefresh = () => { setError(""); setLoading(true); setRefresh((value) => value + 1); };
  const lastScan = sync?.last_successful_scan?.finished_at;
  const syncDescription = lastScan ? `Last synced ${new Intl.DateTimeFormat("en-GB", {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Colombo",
  }).format(new Date(lastScan))}` : "";

  return <div className="app-shell">
    <a className="skip-link" href="#content" onClick={(event) => { event.preventDefault(); main.current?.focus(); }}>Skip to content</a>
    <aside className="sidebar">
      <a className="brand" href="#monthly"><span className="brand-icon"><ReceiptText size={22} /></span><span>Bill Tracker</span></a>
      <nav aria-label="Dashboard">
        <a href="#monthly" className={route.view !== "statistics" ? "active" : ""} aria-current={route.view === "monthly" ? "page" : undefined}><LayoutGrid size={19} /> <span>Overview</span></a>
        <a href="#statistics" className={route.view === "statistics" ? "active" : ""} aria-current={route.view === "statistics" ? "page" : undefined}><BarChart3 size={19} /> <span>Expense statistics</span></a>
      </nav>
      <div className="sidebar-foot"><div className={`source-dot ${sync?.connection === "connected" ? "online" : ""}`} />
        <div><strong>{sync?.connection === "connected" ? "Gmail connected" : sync?.connection === "reconnect_required" ? "Reconnect Gmail" : "Gmail sync"}</strong>{syncDescription && <small>{syncDescription}</small>}</div>
      </div>
    </aside>
    <div className="workspace">
      <header className="topbar"><div className="breadcrumb"><span>Dashboard</span><ChevronRight size={14} /><strong>{route.view === "statistics" ? "Expense statistics" : route.view === "statement" ? "Statement details" : "Overview"}</strong></div>
        <div className="dashboard-actions">
          <button className="refresh-button" type="button" onClick={onRefresh} disabled={loading} aria-label="Refresh dashboard data"><RefreshCw size={15} className={loading ? "spin" : ""} /><span>Refresh</span></button>
          <GmailSyncButton onComplete={onRefresh} onNotice={setSyncNotice} />
        </div>
      </header>
      <main id="content" ref={main} tabIndex={-1}>
        {syncNotice && <p className="dashboard-notice" role="status">{syncNotice}</p>}
        {route.view !== "statement" && (error ? <div className="card panel"><Blank icon={<CircleAlert size={24} />} title={error}><button className="text-button" onClick={onRefresh}>Try again</button></Blank></div>
          : loading ? <div className="card panel loading" role="status">Loading your bills…</div>
          : route.view === "monthly" ? <Dashboard bills={bills} month={selected} months={months} onMonth={onMonth} />
          : <Statistics bills={bills} month={selected} monthPicker={<MonthPicker month={selected} months={months} onChange={onMonth} />} />)}
        {route.view === "statement" && <Statement key={`${route.id}-${route.showInstallments}-${refresh}`} id={route.id} showInstallments={route.showInstallments}
          onPaymentSaved={(updated) => setBills((previous) => previous.map((bill) => bill.id === updated.id ? updated : bill))} />}
      </main>
    </div>
  </div>;
}

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
