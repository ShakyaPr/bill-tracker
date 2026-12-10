import { StrictMode, useEffect, useRef, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity, ArrowDownRight, ArrowLeft, ArrowRight, BarChart3, CalendarDays, Check, ChevronDown,
  ChevronLeft, ChevronRight, CircleAlert, Clock3, CreditCard, FileText, LayoutGrid, ReceiptText,
  RefreshCw, Search, Zap,
} from "lucide-react";
import "@fontsource-variable/inter";
import "@fontsource-variable/manrope";
import {
  accountKey, allBills, category, dateLabel, formatMoney, latestPerAccount, localMonth, monthLabel,
  monthlyBills, offsetMonth, readApi, statusLabels, totals,
  type Bill, type BillDetail, type PaymentStatus, type SyncStatus, type Totals,
} from "./data";
import "./styles.css";

type Route = { view: "monthly" | "statistics" } | { view: "statement"; id: number };
type Filter = "All" | "Cards" | "Utilities";

function currentRoute(): Route {
  const statement = /^#statement\/(\d+)$/.exec(location.hash);
  if (statement) return { view: "statement", id: Number(statement[1]) };
  return { view: location.hash === "#statistics" ? "statistics" : "monthly" };
}

function Status({ status }: { status?: PaymentStatus }) {
  const Icon = status === "paid" || status === "no_payment_due" ? Check : Clock3;
  return <span className={`status status-${status ?? "missing"}`}><Icon size={13} />{status ? statusLabels[status] : "No statement"}</span>;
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
  const previousMonth = offsetMonth(month, -1);
  const previous = latestPerAccount(monthlyBills(bills, previousMonth));
  const previousByAccount = new Map(previous.map((bill) => [accountKey(bill), bill]));
  const accounts = new Map([...previous, ...current].map((bill) => [accountKey(bill), bill]));
  const currentIds = new Set(current.map(({ id }) => id));
  const filtered = statements.filter((bill) => filter === "All" || category(bill) === filter);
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
        <span className="muted">Payments recorded</span>
        <strong><CurrencyTotal values={totals(current, "recorded_paid")} /></strong>
        <small>{recordedCount} {recordedCount === 1 ? "bill has" : "bills have"} payments</small>
      </div>
    </section>

    <div className="middle-grid">
      <section className="card panel" aria-labelledby="provider-heading">
        <div className="section-heading"><div><h2 id="provider-heading">Payable by provider</h2><p>Latest bill for each account in {monthLabel(month)}.</p></div></div>
        {current.length ? <div className="provider-groups">
          {([["Cards", cards], ["Utilities", utilities]] as const).filter(([, group]) => group.length > 0).map(([title, group]) =>
            <div key={title}><div className="group-title"><span>{title}</span><strong><CurrencyTotal values={totals(group, "recorded_remaining")} /></strong></div>
              {group.map((bill) => <a className="provider-row" href={`#statement/${bill.id}`} key={bill.id}>
                <ProviderIcon bill={bill} /><div className="provider-name"><strong>{bill.provider}</strong><small>{bill.account_ref}</small></div>
                <span className="provider-total">{formatMoney(bill.recorded_remaining, bill.currency)}
                  {bill.recorded_remaining !== bill.amount_due && <small>Billed {formatMoney(bill.amount_due, bill.currency)}</small>}
                </span><ChevronRight size={16} />
              </a>)}
            </div>,
          )}
        </div> : <Blank icon={<ReceiptText size={21} />} title="No bills for this month">Choose another month to see its balances.</Blank>}
      </section>

      <section className="card panel" aria-labelledby="previous-heading">
        <div className="section-heading"><div><h2 id="previous-heading">Last month’s payments</h2><p>{monthLabel(previousMonth)} · Recorded status</p></div><Clock3 size={19} className="section-icon" /></div>
        {accounts.size > 0 ? <div className="previous-rows">
          {[...accounts].map(([key, bill]) => {
            const prior = previousByAccount.get(key);
            const content = <><ProviderIcon bill={bill} /><div className="provider-name"><strong>{bill.provider}</strong><small>{bill.account_ref}</small></div><Status status={prior?.payment_status} /></>;
            return prior ? <a className="previous-row" key={key} href={`#statement/${prior.id}`}>{content}</a>
              : <div className="previous-row" key={key}>{content}</div>;
          })}
          <p className="status-note"><CircleAlert size={14} /> Payment status comes from recorded payments.</p>
        </div> : <Blank icon={<Clock3 size={21} />} title="No payment history" />}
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
        <thead><tr><th scope="col">Provider</th><th scope="col">Period end</th><th scope="col">Due date</th><th scope="col">Billed</th><th scope="col">Status</th><th scope="col"><span className="sr-only">Open</span></th></tr></thead>
        <tbody>{filtered.map((bill) => <tr key={bill.id}>
          <td><a className="statement-link" href={`#statement/${bill.id}`}><ProviderIcon bill={bill} /><span><strong>{bill.provider}</strong><small>{bill.account_ref}{!currentIds.has(bill.id) ? " · Earlier statement" : ""}</small></span></a></td>
          <td>{dateLabel(bill.period_end)}</td><td>{dateLabel(bill.due_date)}</td>
          <td className="table-money">{formatMoney(bill.amount_due, bill.currency)}</td><td><Status status={bill.payment_status} /></td>
          <td><a className="row-arrow" href={`#statement/${bill.id}`} aria-label={`View ${bill.provider} statement for ${dateLabel(bill.period_end)}`}><ArrowRight size={17} /></a></td>
        </tr>)}</tbody>
      </table></div> : <Blank icon={<FileText size={22} />} title={statements.length ? "No statements match this filter" : "No statements for this month"} />}
    </section>
  </>;
}

function Statement({ id }: { id: number }) {
  const [bill, setBill] = useState<BillDetail | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [query, setQuery] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    readApi<BillDetail>(`bills/${id}`, controller.signal).then(setBill)
      .catch((reason: Error) => { if (!controller.signal.aborted) setError(reason.message); });
    return () => controller.abort();
  }, [id, attempt]);
  const matches = bill?.transactions?.filter((item) => item.description.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())) ?? [];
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
      {bill.payments.length > 0 && <section className="card panel payments-panel"><div className="section-heading"><h2>Recorded payments</h2></div>
        {bill.payments.map((payment) => <div className="payment-row" key={payment.id}><span>{dateLabel(payment.payment_date)}</span><strong>{formatMoney(payment.amount, bill.currency)}</strong></div>)}
      </section>}
      {category(bill) === "Cards" && <section className="card panel statements-panel" aria-labelledby="transaction-heading">
        <div className="section-heading statement-heading"><div><h2 id="transaction-heading">Transactions</h2><p>{matches.length} {matches.length === 1 ? "entry" : "entries"}{query.trim() ? ` of ${bill.transactions?.length ?? 0}` : ""}</p></div>
          <label className="search"><Search size={17} /><input type="search" aria-label="Search transactions" placeholder="Search transactions" value={query} onChange={(event) => setQuery(event.target.value)} /></label>
        </div>
        {matches.length ? <div className="table-scroll"><table><thead><tr><th scope="col">Transaction date</th><th scope="col">Posted</th><th scope="col">Description</th><th scope="col">Amount</th></tr></thead>
          <tbody>{matches.map((item) => <tr key={item.id}><td>{dateLabel(item.transaction_date)}</td><td>{dateLabel(item.posted_date)}</td><td className="transaction-description">{item.description}</td>
            <td className={`table-money ${Number(item.amount) < 0 ? "credit" : ""}`}>{formatMoney(item.amount, item.currency)}{item.original_amount !== null && item.original_currency && <small>{formatMoney(item.original_amount, item.original_currency)}</small>}</td>
          </tr>)}</tbody></table></div> : <Blank icon={<ReceiptText size={22} />} title={query.trim() ? "No matching transactions" : bill.transactions_status === "needs_review" ? "Transaction import needs review" : "No itemized transactions"} />}
      </section>}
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
  const selected = months.includes(month) ? month : available.includes(localMonth) ? localMonth : newest;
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
        <button className="refresh-button" type="button" onClick={onRefresh} disabled={loading} aria-label="Refresh dashboard data"><RefreshCw size={15} className={loading ? "spin" : ""} /><span>Refresh</span></button>
      </header>
      <main id="content" ref={main} tabIndex={-1}>
        {route.view === "monthly" && (error ? <div className="card panel"><Blank icon={<CircleAlert size={24} />} title={error}><button className="text-button" onClick={onRefresh}>Try again</button></Blank></div>
          : loading ? <div className="card panel loading" role="status">Loading your bills…</div>
          : <Dashboard bills={bills} month={selected} months={months} onMonth={onMonth} />)}
        {route.view === "statement" && <Statement key={`${route.id}-${refresh}`} id={route.id} />}
        {route.view === "statistics" && <><div className="page-heading"><div><h1>Expense statistics</h1></div></div><div className="card panel statistics-panel"><Blank icon={<Activity size={26} />} title="Coming in a later release" /></div></>}
      </main>
    </div>
  </div>;
}

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
