export type PaymentStatus = "unconfirmed" | "partially_paid" | "paid" | "no_payment_due";

export interface ElectricityDetails {
  units_consumed: string | null;
  units_charge: string | null;
  payments_received: string | null;
  current_month_charge: string | null;
}

export const electricityUnits = new Intl.NumberFormat("en-LK", { maximumFractionDigits: 2 });

export interface Bill {
  id: number;
  provider: string;
  source_id: string;
  account_ref: string;
  period_start: string | null;
  period_end: string;
  statement_date: string | null;
  due_date: string | null;
  amount_due: string;
  minimum_payment: string | null;
  recorded_paid: string;
  recorded_remaining: string;
  payment_status: PaymentStatus;
  currency: string;
  electricity_details: ElectricityDetails | null;
  electricity_issue: string | null;
}

export interface Transaction {
  id: number;
  posted_date: string;
  transaction_date: string;
  description: string;
  amount: string;
  currency: string;
  original_currency: string | null;
  original_amount: string | null;
  installment: {
    kind: "charges" | "fees" | "credits";
    progress: { current: number; total: number } | null;
  } | null;
}

export interface Payment {
  id: number;
  amount: string;
  payment_date: string | null;
}

export interface BillDetail extends Bill {
  transactions: Transaction[];
  transactions_status: "complete" | "needs_review" | null;
  payments: Payment[];
}

export interface SyncStatus {
  connection: "connected" | "disconnected" | "reconnect_required";
  last_successful_scan: { finished_at: string | null } | null;
}

export const statusLabels: Record<PaymentStatus, string> = {
  unconfirmed: "Unconfirmed",
  partially_paid: "Partially paid",
  paid: "Paid",
  no_payment_due: "No payment due",
};

export async function readApi<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(`/api/${path}`, { signal });
  if (!response.ok) throw new Error(response.status === 404 ? "Statement not found." : "Could not reach the Bill Tracker API.");
  return response.json();
}

export async function allBills(signal: AbortSignal): Promise<Bill[]> {
  const bills: Bill[] = [];
  let offset: number | null = 0;
  while (offset !== null) {
    const page: { items: Bill[]; next_offset: number | null } = await readApi(
      `bills?view=history&limit=100&offset=${offset}`, signal,
    );
    bills.push(...page.items);
    offset = page.next_offset;
  }
  return bills;
}

export function todayInColombo(): string {
  const formatter = new Intl.DateTimeFormat("en-CA", {
    year: "numeric", month: "2-digit", day: "2-digit", timeZone: "Asia/Colombo",
  });
  const parts = new Map(formatter.formatToParts(new Date()).map(({ type, value }) => [type, value]));
  return `${parts.get("year")}-${parts.get("month")}-${parts.get("day")}`;
}

export const localMonth = todayInColombo().slice(0, 7);

export async function savePayment(
  billId: number, input: { amount: string; payment_date: string }, requestKey: string, paymentId?: number,
): Promise<void> {
  const path = paymentId === undefined ? "" : `/${paymentId}`;
  const response = await fetch(`/api/bills/${billId}/payments${path}`, {
    method: paymentId === undefined ? "POST" : "PATCH",
    headers: { "Content-Type": "application/json", "Idempotency-Key": requestKey },
    body: JSON.stringify(input),
  });
  if (!response.ok) {
    if (response.status === 422) throw new Error("Enter a valid payment amount and date.");
    if (response.status === 404) throw new Error("This statement or payment could not be found.");
    throw new Error("Could not save the payment. Try again.");
  }
}

export function offsetMonth(month: string, offset: number): string {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number - 1 + offset)).toISOString().slice(0, 7);
}

export function monthLabel(month: string): string {
  return new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone: "UTC" })
    .format(new Date(`${month}-01T00:00:00Z`));
}

export function dateLabel(value: string | null): string {
  if (!value) return "—";
  return new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" })
    .format(new Date(`${value}T00:00:00Z`));
}

export function category(bill: Bill): "Cards" | "Utilities" {
  return /electricity|ceb|utility|water|gas|internet/.test(bill.source_id.toLowerCase()) ? "Utilities" : "Cards";
}

export function accountKey(bill: Bill): string {
  return JSON.stringify([bill.source_id, bill.account_ref, bill.currency]);
}

function newestFirst(bills: Bill[]): Bill[] {
  return [...bills].sort((a, b) => b.period_end.localeCompare(a.period_end) ||
    (b.statement_date ?? "").localeCompare(a.statement_date ?? "") || b.id - a.id);
}

export function monthlyBills(bills: Bill[], month: string): Bill[] {
  return newestFirst(bills.filter((bill) => bill.period_end.startsWith(month)));
}

export function latestPerAccount(bills: Bill[]): Bill[] {
  const accounts = new Map<string, Bill>();
  for (const bill of newestFirst(bills)) {
    if (!accounts.has(accountKey(bill))) accounts.set(accountKey(bill), bill);
  }
  return [...accounts.values()];
}

export type Totals = Map<string, number>;

export function totals(bills: Bill[], field: "recorded_remaining" | "recorded_paid" | "amount_due"): Totals {
  const sums: Totals = new Map();
  for (const bill of bills) {
    sums.set(bill.currency, (sums.get(bill.currency) ?? 0) + Math.round(Math.max(0, Number(bill[field])) * 100));
  }
  return sums;
}

export function formatMoney(amount: string | number, currency: string): string {
  return new Intl.NumberFormat("en-LK", {
    style: "currency", currency, currencyDisplay: "code", minimumFractionDigits: 2, maximumFractionDigits: 2,
  }).format(Number(amount));
}
