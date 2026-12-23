import { useCallback, useEffect, useState } from "react";
import { Building2, ChevronDown, History, KeyRound, LayoutDashboard, LogOut, Menu, RefreshCw, Wallet, X } from "lucide-react";
import {
  createOwnerMajorAccount,
  fundMajorAccount,
  getOwnerMajorAccounts,
  getOwnerTransactions,
  resetOwnedMajorPassword,
  setMajorAccountStatus,
  transferBetweenMajorAccounts,
  type OwnerMajorAccountsResponse,
  type PlatformMajorAccount,
  type PlatformTransaction,
} from "./api";
import { getSubscriptions } from "./api";
import SubscriptionModal from "./SubscriptionModal";

const validAmount = (value: string) =>
  /^\d+(\.\d{1,2})?$/.test(value) && Number(value) > 0;

export default function OwnerDashboard({
  accessToken,
  onLogout,
}: {
  accessToken: string;
  onLogout: () => void;
}) {
  const [data, setData] = useState<OwnerMajorAccountsResponse | null>(null);
  const [transactions, setTransactions] = useState<PlatformTransaction[]>([]);
  const [subscribing, setSubscribing] = useState(false);
  const [activeSection, setActiveSection] = useState<"dashboard" | "accounts" | "funds" | "history">("dashboard");
  const [menuOpen, setMenuOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [failed, setFailed] = useState(false);
  const [secret, setSecret] = useState<{ user: string; password: string } | null>(null);
  const [editing, setEditing] = useState<PlatformMajorAccount | null>(null);
  const [newPassword, setNewPassword] = useState("");
  const [form, setForm] = useState({
    name: "", username: "", email: "",
    fundId: "", fundAmount: "",
    from: "", to: "", moveAmount: "",
  });

  const set = (key: keyof typeof form) =>
    (event: { target: { value: string } }) =>
      setForm((current) => ({ ...current, [key]: event.target.value }));

  const load = useCallback(async () => {
    // Settles any payment confirmed while the popup was closed.
    await getSubscriptions(accessToken).catch(() => undefined);
    const [accounts, history] = await Promise.all([
      getOwnerMajorAccounts(accessToken),
      getOwnerTransactions(accessToken),
    ]);
    setData(accounts);
    setTransactions(history.transactions);
  }, [accessToken]);

  useEffect(() => {
    // Settle pending payments first so balances are current.
    getSubscriptions(accessToken)
      .catch(() => undefined)
      .then(() => Promise.all([
        getOwnerMajorAccounts(accessToken),
        getOwnerTransactions(accessToken),
      ]))
      .then(
      ([accounts, history]) => {
        setData(accounts);
        setTransactions(history.transactions);
      },
      (error: Error) => {
        setFailed(true);
        setMessage(error.message);
      },
    );
  }, [accessToken]);

  async function run(action: () => Promise<string>) {
    setBusy(true);
    setMessage("");
    setFailed(false);
    try {
      const done = await action();
      setMessage(done);
      await load().catch(() => setMessage(`${done} Refresh to update balances.`));
    } catch (error) {
      setFailed(true);
      setMessage(error instanceof Error ? error.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  }

  const accounts = data?.accounts ?? [];
  const active = accounts.filter((account) => account.status === "ACTIVE");
  const options = active.map((account) => (
    <option key={account.id} value={account.id}>
      {account.name} ({account.wallet_balance})
    </option>
  ));

  function create(event: React.FormEvent) {
    event.preventDefault();
    void run(async () => {
      const result = await createOwnerMajorAccount(
        accessToken, form.name.trim(), form.username.trim(), form.email.trim(),
      );
      setSecret({ user: result.account.owner_username, password: result.temporary_password });
      setForm((current) => ({ ...current, name: "", username: "", email: "" }));
      return "Major account created.";
    });
  }

  function fund(event: React.FormEvent) {
    event.preventDefault();
    void run(async () => {
      const result = await fundMajorAccount(
        accessToken, form.fundId, form.fundAmount, crypto.randomUUID(),
      );
      setForm((current) => ({ ...current, fundAmount: "" }));
      return `Account funded. Reference: ${result.reference}`;
    });
  }

  function move(event: React.FormEvent) {
    event.preventDefault();
    void run(async () => {
      const result = await transferBetweenMajorAccounts(
        accessToken, form.from, form.to, form.moveAmount, crypto.randomUUID(),
      );
      setForm((current) => ({ ...current, moveAmount: "" }));
      return `Transfer complete. Reference: ${result.reference}`;
    });
  }

  function changePassword(event: React.FormEvent) {
    event.preventDefault();
    if (!editing) return;
    void run(async () => {
      const result = await resetOwnedMajorPassword(accessToken, editing.id, newPassword);
      setSecret(
        result.temporary_password
          ? { user: result.owner_username, password: result.temporary_password }
          : null,
      );
      setEditing(null);
      setNewPassword("");
      return result.detail;
    });
  }

  function toggleStatus(account: PlatformMajorAccount) {
    const activate = account.status !== "ACTIVE";
    if (!activate && !window.confirm(
      `Deactivate ${account.name}? Its game PCs will stop working until you reactivate it.`,
    )) return;
    void run(async () => {
      await setMajorAccountStatus(accessToken, account.id, activate ? "ACTIVE" : "SUSPENDED");
      return `${account.name} ${activate ? "activated" : "deactivated"}.`;
    });
  }

  return (
    <main className="app-shell major-owner-shell owner-dashboard-shell">
      <header className="topbar dashboard-topbar owner-dashboard-topbar">
        <div className="owner-brand-group">
          <button className="owner-menu-toggle" type="button" aria-expanded={menuOpen} aria-label={menuOpen ? "Close navigation" : "Open navigation"} onClick={() => setMenuOpen((open) => !open)}>
            {menuOpen ? <X size={19} /> : <Menu size={19} />}
            <span>Menu</span><ChevronDown size={15} />
          </button>
          <div className="brand">
          <div className="brand-mark">A</div>
          <div>
            <strong>{data?.owner_account.name ?? "ARCADE"}</strong>
            <span>Owner account</span>
          </div>
          </div>
        </div>
        <div className="header-actions">
          <button className="primary-button" type="button" onClick={() => setSubscribing(true)}>
            Subscription
          </button>
          <button className="icon-button" type="button" disabled={busy}
            aria-label="Refresh" title="Refresh"
            onClick={() => void run(async () => "Refreshed.")}>
            <RefreshCw size={18} />
          </button>
          <button className="logout-button" type="button" onClick={onLogout}>
            <LogOut size={17} /> Sign out
          </button>
        </div>
      </header>

      {menuOpen && (
        <nav className="owner-dropdown-sidebar" aria-label="Owner navigation">
          <button type="button" className={activeSection === "dashboard" ? "owner-nav-link active" : "owner-nav-link"} onClick={() => { setActiveSection("dashboard"); setMenuOpen(false); }}><LayoutDashboard size={18} />Dashboard</button>
          <button type="button" className={activeSection === "accounts" ? "owner-nav-link active" : "owner-nav-link"} onClick={() => { setActiveSection("accounts"); setMenuOpen(false); }}><Building2 size={18} />Accounts</button>
          <button type="button" className={activeSection === "funds" ? "owner-nav-link active" : "owner-nav-link"} onClick={() => { setActiveSection("funds"); setMenuOpen(false); }}><Wallet size={18} />Funds <span>Funding & transfers</span></button>
          <button type="button" className={activeSection === "history" ? "owner-nav-link active" : "owner-nav-link"} onClick={() => { setActiveSection("history"); setMenuOpen(false); }}><History size={18} />History</button>
        </nav>
      )}

      {activeSection === "dashboard" && <section className="summary-grid">
        <article className="summary-card">
          <span>Available to fund</span>
          <strong>{data?.owner_account.wallet_balance ?? "…"}</strong>
        </article>
        <article className="summary-card">
          <span>Major accounts</span>
          <strong>{accounts.length}</strong>
        </article>
      </section>}

      {message && (
        <p role="status" className={`connection-message ${failed ? "error-message" : ""}`}>
          {message}
        </p>
      )}

      {secret && (
        <section className="management-panel">
          <p>
            Temporary password for <strong>{secret.user}</strong>. It is shown only
            now: <code>{secret.password}</code>
          </p>
          <button className="logout-button" type="button" onClick={() => setSecret(null)}>
            Hide password
          </button>
        </section>
      )}

      {activeSection === "accounts" && <section className="management-layout owner-section-grid">
        <div className="management-panel">
          <div className="panel-heading"><h2>Major accounts</h2></div>
          {accounts.length === 0 && <p>No major accounts yet. Create the first one.</p>}
          <div className="account-list">
            {accounts.map((account) => (
              <article className="account-row" key={account.id}>
                <span className="account-details">
                  <strong>{account.name}</strong>
                  <small>Login: {account.owner_username}</small>
                  <small>Status: {account.status === "ACTIVE" ? "Active" : "Deactivated"}</small>
                </span>
                <span className="account-balance">{account.wallet_balance}</span>
                <button className="icon-button" type="button" disabled={busy}
                  aria-label={`Change password for ${account.owner_username}`}
                  title={`Change password for ${account.owner_username}`}
                  onClick={() => { setEditing(account); setNewPassword(""); }}>
                  <KeyRound size={17} />
                </button>
                <button className="logout-button" type="button" disabled={busy}
                  onClick={() => toggleStatus(account)}>
                  {account.status === "ACTIVE" ? "Deactivate" : "Activate"}
                </button>
              </article>
            ))}
          </div>
          {editing && (
            <form className="management-form" onSubmit={changePassword}>
              <label className="credential-field">
                New password for {editing.owner_username}
                <input type="password" value={newPassword} autoComplete="new-password"
                  placeholder="Leave blank to generate one"
                  onChange={(event) => setNewPassword(event.target.value)} />
              </label>
              <button className="primary-button" type="submit" disabled={busy}>
                {newPassword ? "Change password" : "Generate password"}
              </button>
              <button className="logout-button" type="button" onClick={() => setEditing(null)}>
                Cancel
              </button>
            </form>
          )}
        </div>

        <aside className="management-panel transfer-panel">
          <div className="panel-heading"><h2>Create major account</h2></div>
          <form className="management-form" onSubmit={create}>
            <label className="credential-field">Account name
              <input value={form.name} onChange={set("name")} maxLength={150} required />
            </label>
            <label className="credential-field">Login username
              <input value={form.username} onChange={set("username")} maxLength={150}
                autoComplete="off" required />
            </label>
            <label className="credential-field">Email (optional)
              <input type="email" value={form.email} onChange={set("email")} maxLength={254} />
            </label>
            <button className="primary-button" type="submit" disabled={busy}>
              Create major account
            </button>
          </form>
        </aside>
      </section>}

      {activeSection === "funds" && <section className="management-layout">
        <div className="management-panel">
          <div className="panel-heading"><h2>Fund a major account</h2></div>
          <form className="management-form" onSubmit={fund}>
            <label className="credential-field">Account
              <select value={form.fundId} onChange={set("fundId")} required>
                <option value="">Select an account</option>
                {options}
              </select>
            </label>
            <label className="credential-field">Amount
              <input inputMode="decimal" value={form.fundAmount} onChange={set("fundAmount")} />
            </label>
            <button className="primary-button" type="submit"
              disabled={busy || !form.fundId || !validAmount(form.fundAmount)}>
              Fund account
            </button>
          </form>
        </div>

        <div className="management-panel transfer-panel">
          <div className="panel-heading"><h2>Transfer between major accounts</h2></div>
          <form className="management-form" onSubmit={move}>
            <label className="credential-field">From
              <select value={form.from} onChange={set("from")} required>
                <option value="">Select an account</option>
                {options}
              </select>
            </label>
            <label className="credential-field">To
              <select value={form.to} onChange={set("to")} required>
                <option value="">Select an account</option>
                {options}
              </select>
            </label>
            <label className="credential-field">Amount
              <input inputMode="decimal" value={form.moveAmount} onChange={set("moveAmount")} />
            </label>
            <button className="primary-button" type="submit"
              disabled={busy || !form.from || !form.to || form.from === form.to
                || !validAmount(form.moveAmount)}>
              Transfer credits
            </button>
          </form>
        </div>
      </section>}

      {(activeSection === "history" || activeSection === "dashboard") && <section className="management-panel">
        <div className="panel-heading"><h2>{activeSection === "history" ? "Transaction history" : "Recent activity"}</h2></div>
        {transactions.length === 0 ? <p>No transactions yet.</p> : (
          <div className="transaction-table-wrap">
            <table className="transaction-table">
              <thead>
                <tr><th>Date</th><th>Type</th><th>Description</th><th>Entries</th></tr>
              </thead>
              <tbody>
                {transactions.map((item) => (
                  <tr key={item.id}>
                    <td>{new Date(item.created_at).toLocaleString()}</td>
                    <td>{item.transaction_type}</td>
                    <td>{item.description}</td>
                    <td>
                      {item.entries.map((entry) => (
                        <div key={`${entry.wallet_id}-${entry.direction}`}>
                          {entry.direction} {entry.wallet_name}: {entry.amount}
                        </div>
                      ))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>}
      {subscribing && (
        <SubscriptionModal
          accessToken={accessToken}
          onClose={() => setSubscribing(false)}
          onFunded={() => void load().catch(() => undefined)}
        />
      )}
    </main>
  );
}
