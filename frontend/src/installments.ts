import type { Transaction } from "./data";

export function installmentTotals(transactions: Transaction[]) {
  const totals = { count: 0, charges: 0, fees: 0, credits: 0 };
  for (const { installment, amount } of transactions) {
    if (!installment) continue;
    totals[installment.kind] += Math.round(Math.abs(Number(amount)) * 100);
    totals.count += 1;
  }
  return totals;
}
