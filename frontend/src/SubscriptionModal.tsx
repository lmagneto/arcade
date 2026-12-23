import { useEffect, useRef, useState } from "react";
import { getSubscription, startSubscription, type SubscriptionPayment } from "./api";

// Same rule as the server: 15%, rounded up to whole shillings.
function feeFor(amount: string) {
  if (!/^\d+(\.\d{1,2})?$/.test(amount)) return 0;
  return Math.ceil((Math.round(Number(amount) * 100) * 15) / 10000);
}

export default function SubscriptionModal({
  accessToken,
  onClose,
  onFunded,
}: {
  accessToken: string;
  onClose: () => void;
  onFunded: () => void;
}) {
  const [amount, setAmount] = useState("");
  const [phone, setPhone] = useState("");
  const [payment, setPayment] = useState<SubscriptionPayment | null>(null);
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const funded = useRef(onFunded);
  useEffect(() => {
    funded.current = onFunded;
  });

  const fee = feeFor(amount);
  const waiting = payment?.status === "PENDING" || payment?.status === "PAID";

  useEffect(() => {
    if (!payment || !waiting) return;
    const timer = window.setTimeout(async () => {
      try {
        const latest = await getSubscription(accessToken, payment.id);
        setPayment(latest);
        if (latest.status === "COMPLETED") funded.current();
      } catch {
        setPayment({ ...payment }); // try again
      }
    }, 5000);
    return () => window.clearTimeout(timer);
  }, [accessToken, payment, waiting]);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setSending(true);
    setError("");
    setPayment(null);
    try {
      setPayment(await startSubscription(accessToken, amount, phone, crypto.randomUUID()));
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "Payment failed to start.");
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="modal-overlay" role="dialog" aria-modal="true" aria-label="Subscription">
      <div className="management-panel">
        <div className="panel-heading"><h2>Subscription</h2></div>
        <form className="management-form" onSubmit={submit}>
          <label className="credential-field">Amount to fund
            <input inputMode="decimal" value={amount} disabled={waiting}
              onChange={(event) => setAmount(event.target.value)} required />
          </label>
          <p>Amount to pay (15%): <strong>KES {fee.toLocaleString()}</strong></p>
          <label className="credential-field">M-PESA phone number
            <input type="tel" value={phone} placeholder="0712345678" disabled={waiting}
              onChange={(event) => setPhone(event.target.value)} required />
          </label>
          <button className="primary-button" type="submit"
            disabled={sending || waiting || fee < 1 || !phone.trim()}>
            {sending ? "Sending prompt…" : "Pay"}
          </button>
        </form>
        <div role="status">
          {error && <p className="error-message">{error}</p>}
          {payment?.status === "PENDING" && (
            <p>Enter your M-PESA PIN on {payment.phone}. Waiting for confirmation…</p>
          )}
          {payment?.status === "PAID" && <p>{payment.detail || "Payment received. Funding…"}</p>}
          {payment?.status === "COMPLETED" && (
            <p>Paid. {payment.fund_amount} credits added to your account.</p>
          )}
          {payment?.status === "FAILED" && (
            <p className="error-message">{payment.detail || "Payment was not completed."}</p>
          )}
        </div>
        <button className="logout-button" type="button" onClick={onClose}>Close</button>
      </div>
    </div>
  );
}
