import { useEffect, useRef, useState } from "react";
import { Download, Mail } from "lucide-react";
import { monthLabel, readApi } from "./data";

interface SyncRun {
  status: string;
  finished_at: string | null;
  created_bills: number;
  review_items: number;
  missing_labels: string[];
  error_codes: string[];
}

function syncResult(run: SyncRun): string {
  if (run.error_codes.includes("reconnect_required")) return "Reconnect Gmail before syncing again.";
  if (run.error_codes.includes("gmail_not_connected")) return "Connect Gmail before syncing.";
  if (run.status === "interrupted") return "Gmail sync was interrupted. Try syncing again.";
  if (run.status === "failed") return "Gmail sync failed. Check the service logs and try again.";

  const imported = run.created_bills === 0 ? "No new bills found."
    : `${run.created_bills} new ${run.created_bills === 1 ? "bill" : "bills"} imported.`;
  if (run.missing_labels.length) return `${imported} Check the missing Gmail labels (${run.missing_labels.join(", ")}).`;
  if (run.status === "partial") return `${imported} Some emails could not be synced. Try again.`;
  if (run.review_items) return `${imported} ${run.review_items} ${run.review_items === 1 ? "item needs" : "items need"} review.`;
  return imported;
}

async function waitForRun(id: number, signal: AbortSignal): Promise<SyncRun> {
  const deadline = Date.now() + 30 * 60 * 1000;
  let failedChecks = 0;
  while (!signal.aborted && Date.now() < deadline) {
    try {
      const run = await readApi<SyncRun>(`sync/runs/${id}`, signal);
      if (run.finished_at) return run;
      failedChecks = 0;
    } catch (error) {
      failedChecks += 1;
      if (signal.aborted || failedChecks >= 3) throw error;
    }
    await new Promise((resolve) => window.setTimeout(resolve, 1500));
  }
  throw new Error("Gmail sync status is unavailable. Refresh the dashboard to check for new bills.");
}

export function GmailSyncButton({ onComplete, onNotice }: { onComplete: () => void; onNotice: (message: string) => void }) {
  const pending = useRef<AbortController | null>(null);
  const [syncing, setSyncing] = useState(false);

  useEffect(() => () => pending.current?.abort(), []);

  async function start() {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setSyncing(true);
    onNotice("Checking Gmail for new bills…");
    let accepted = false;

    try {
      const response = await fetch("/api/sync/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
        signal: controller.signal,
      });
      if (response.status === 409) {
        onNotice("A Gmail sync is already running.");
        return;
      }
      if (!response.ok) throw new Error("Sync could not start");
      accepted = true;
      const { id }: { id: number } = await response.json();
      const run = await waitForRun(id, controller.signal);
      onNotice(syncResult(run));
      onComplete();
    } catch {
      if (!controller.signal.aborted) {
        onNotice(accepted ? "Couldn't check sync progress. Refresh the dashboard to check for new bills."
          : "Couldn't start Gmail sync. Try again.");
      }
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setSyncing(false);
    }
  }

  return <button className="primary-button" type="button" onClick={start} disabled={syncing}>
    <Mail size={15} />{syncing ? "Syncing Gmail…" : "Sync Gmail"}
  </button>;
}

type ExportDataset = "transactions" | "bills";

export function CsvExport({ month }: { month: string }) {
  const [scope, setScope] = useState("all");
  const [downloading, setDownloading] = useState(false);
  const [notice, setNotice] = useState("");

  async function download(dataset: ExportDataset) {
    setDownloading(true);
    setNotice("");
    try {
      const query = scope === "month" ? `?month=${encodeURIComponent(month)}` : "";
      const response = await fetch(`/api/exports/${dataset}.csv${query}`);
      if (!response.ok || !response.headers.get("content-type")?.startsWith("text/csv")) {
        throw new Error("CSV export failed");
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `bill-tracker-${dataset}-${scope === "month" ? month : "all"}.csv`;
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice("CSV downloaded.");
    } catch {
      setNotice("Couldn't download the CSV. Try again.");
    } finally {
      setDownloading(false);
    }
  }

  return <details className="csv-export">
    <summary className="text-button"><Download size={15} /> Export CSV</summary>
    <div className="csv-options">
      <label>Billing period
        <select value={scope} onChange={(event) => setScope(event.target.value)} disabled={downloading}>
          <option value="all">All months</option>
          <option value="month">{monthLabel(month)}</option>
        </select>
      </label>
      <button className="text-button" type="button" disabled={downloading} onClick={() => download("transactions")}>Card transactions CSV</button>
      <button className="text-button" type="button" disabled={downloading} onClick={() => download("bills")}>Bills CSV</button>
      {notice && <p role="status">{notice}</p>}
    </div>
  </details>;
}
