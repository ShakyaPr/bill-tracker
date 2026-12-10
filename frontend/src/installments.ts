import type { Transaction } from "./data";

const installmentLabel = /\binstall?ments?\b/i;
// NDB can concatenate the installment label and merchant name.
const ndbInstallment = /^transaction\s+install?ment(?=[a-z])/i;
const easyPaymentPlan = /\bEPP\b/i;
const feeLabel = /^\s*(?:plan\s+)?(?:fees?|processing|handling|administration|administrative|interest)\b(?![\s-]+free\b)/i;
const planCounter = /(?:^|[\s:(#])(\d{1,3})\s*(?:\/|of)\s*(\d{1,3})[\s).]*$/i;

export interface Installment {
  kind: "charges" | "fees" | "credits";
  cents: number;
  progress: { current: number; total: number } | null;
}

export function classifyInstallment(transaction: Pick<Transaction, "description" | "amount">): Installment | null {
  const description = transaction.description.trim();
  const marker = installmentLabel.exec(description) ?? ndbInstallment.exec(description);
  const plan = marker ?? easyPaymentPlan.exec(description);
  if (!plan) return null;

  const detail = description.slice(plan.index + plan[0].length);
  const counter = planCounter.exec(detail);
  const current = Number(counter?.[1]);
  const total = Number(counter?.[2]);
  const progress = current >= 1 && current <= total ? { current, total } : null;
  // Commercial Bank's EPP rows include a plan counter. Ignore bare abbreviations in merchant names.
  if (!marker && !progress) return null;

  const amount = Number(transaction.amount);
  if (!Number.isFinite(amount) || amount === 0) return null;
  const kind = amount < 0 ? "credits" : feeLabel.test(detail) ? "fees" : "charges";
  return { kind, cents: Math.round(Math.abs(amount) * 100), progress };
}

export function installmentTotals(entries: (Installment | null)[]) {
  const totals = { count: 0, charges: 0, fees: 0, credits: 0 };
  for (const entry of entries) {
    if (!entry) continue;
    totals[entry.kind] += entry.cents;
    totals.count += 1;
  }
  return totals;
}
