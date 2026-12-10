import { formatMoney } from "./data";
import type { installmentTotals } from "./installments";

export function InstallmentAmounts({ totals, currency, otherDebits }: {
  totals: ReturnType<typeof installmentTotals>;
  currency: string;
  otherDebits?: number;
}) {
  const items = [
    ["Installment charges", totals.charges],
    ...(totals.fees ? [["Installment fees and interest", totals.fees] as const] : []),
    ...(totals.credits ? [["Installment credits", totals.credits] as const] : []),
    ...(otherDebits !== undefined ? [["Other card debits", otherDebits] as const] : []),
  ] as const;
  return <dl className="installment-amounts">
    {items.map(([label, cents]) => <div key={label}><dt>{label}</dt><dd>{formatMoney(cents / 100, currency)}</dd></div>)}
  </dl>;
}
