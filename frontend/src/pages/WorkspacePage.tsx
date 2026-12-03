import { useState } from "react";
import { ApiError } from "@/api/client";
import {
  signIn,
  signOut,
  useCurrentUser,
  useMarkNotificationRead,
  useNotifications,
  useOrganizations,
  useProjects,
  useScans,
} from "@/features/workspace/api";

export function WorkspacePage() {
  const [authenticated, setAuthenticated] = useState(
    Boolean(sessionStorage.getItem("specter_access_token")),
  );
  const [userEmail, setUserEmail] = useState("");
  const [organizationId, setOrganizationId] = useState("");
  const [projectId, setProjectId] = useState("");
  const currentUser = useCurrentUser(authenticated);
  const organizations = useOrganizations(authenticated);
  const orgId = organizationId || organizations.data?.[0]?.id || "";
  const projects = useProjects(orgId, authenticated);
  const selectedProject = projectId || projects.data?.[0]?.id || "";
  const scans = useScans(selectedProject, authenticated);
  const notices = useNotifications(selectedProject, authenticated);
  const markRead = useMarkNotificationRead(selectedProject);

  if (!authenticated)
    return (
      <Login
        onSignedIn={(email) => {
          setUserEmail(email);
          setAuthenticated(true);
        }}
      />
    );

  const failed = [currentUser, organizations, projects].find((query) => query.isError);
  return (
    <main className="app-shell">
      <header className="topbar">
        <a className="brand" href="/" aria-label="Specter home">
          <span className="brand-mark">S</span>
          <span>
            SPECTER<span className="brand-light">_AI</span>
          </span>
        </a>
        <div className="topbar-right">
          <span className="live-indicator">WORKSPACE</span>
          <span className="user-email">{userEmail || currentUser.data?.email}</span>
          <button
            className="quiet-button"
            onClick={() => {
              signOut();
              setAuthenticated(false);
            }}
          >
            Sign out
          </button>
        </div>
      </header>
      <div className="layout">
        <aside className="sidebar">
          <span className="eyebrow">OPERATIONS</span>
          <a className="nav-item active" href="#overview">
            ◈ <span>Overview</span>
          </a>
          <a className="nav-item" href="#scans">
            ⌁ <span>Scan activity</span>
          </a>
          <a className="nav-item" href="#notifications">
            ◉ <span>Notifications</span>
          </a>
          <div className="sidebar-foot">
            <span className="eyebrow">SYSTEM</span>
            <a className="nav-item" href="/health">
              ✳ <span>API health</span>
            </a>
          </div>
        </aside>
        <section className="content" id="overview">
          <div className="page-heading">
            <div>
              <div className="eyebrow">SECURITY OPERATIONS / OVERVIEW</div>
              <h1>Your workspace</h1>
              <p>Review authorized projects and recent security activity.</p>
            </div>
            <div className="selectors">
              <label>
                Organization
                <select
                  value={orgId}
                  onChange={(event) => {
                    setOrganizationId(event.target.value);
                    setProjectId("");
                  }}
                >
                  <option value="">Select organization</option>
                  {organizations.data?.map((org) => (
                    <option key={org.id} value={org.id}>
                      {org.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Project
                <select
                  value={selectedProject}
                  onChange={(event) => setProjectId(event.target.value)}
                >
                  <option value="">Select project</option>
                  {projects.data?.map((project) => (
                    <option key={project.id} value={project.id}>
                      {project.name}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          </div>
          {failed && (
            <Notice tone="error">
              {failed.error instanceof Error
                ? failed.error.message
                : "Could not load workspace. Please sign in again."}
            </Notice>
          )}
          {!organizations.isLoading && organizations.data?.length === 0 && (
            <Notice tone="info">No organizations are linked to this account yet.</Notice>
          )}
          {!projects.isLoading && orgId && projects.data?.length === 0 && (
            <Notice tone="info">No projects are available in this organization.</Notice>
          )}
          <div className="stat-grid">
            <Metric
              label="Projects"
              value={projects.data?.length ?? "—"}
              detail="In selected organization"
            />
            <Metric
              label="Recent scans"
              value={scans.data?.items.length ?? "—"}
              detail="Latest activity"
            />
            <Metric
              label="Unread notices"
              value={notices.data?.items.filter((item) => !item.read_at).length ?? "—"}
              detail="For selected project"
            />
          </div>
          <div className="section-grid">
            <section className="panel" id="scans">
              <div className="panel-heading">
                <div>
                  <span className="eyebrow">EXECUTION</span>
                  <h2>Recent scans</h2>
                </div>
                <span className="count-pill">{scans.data?.items.length ?? 0}</span>
              </div>
              {scans.isLoading ? (
                <Loading />
              ) : scans.isError ? (
                <Notice tone="error">Could not load scans.</Notice>
              ) : !scans.data?.items.length ? (
                <Empty
                  title="No scans yet"
                  detail="Scans will appear here after an authorized run is launched."
                />
              ) : (
                <div className="row-list">
                  {scans.data.items.map((scan) => (
                    <div className="data-row" key={scan.id}>
                      <div className="row-icon">⌁</div>
                      <div className="row-main">
                        <strong>{scan.plugin}</strong>
                        <span>{new Date(scan.created_at).toLocaleString()}</span>
                      </div>
                      <Status value={scan.status} />
                    </div>
                  ))}
                </div>
              )}
            </section>
            <section className="panel" id="notifications">
              <div className="panel-heading">
                <div>
                  <span className="eyebrow">PROJECT FEED</span>
                  <h2>Notifications</h2>
                </div>
                <span className="count-pill">
                  {notices.data?.items.filter((item) => !item.read_at).length ?? 0} unread
                </span>
              </div>
              {notices.isLoading ? (
                <Loading />
              ) : notices.isError ? (
                <Notice tone="error">Could not load notifications.</Notice>
              ) : !notices.data?.items.length ? (
                <Empty
                  title="All caught up"
                  detail="Project events and scan updates will show up here."
                />
              ) : (
                <div className="row-list">
                  {notices.data.items.map((notice) => (
                    <div
                      className={`notice-row ${notice.read_at ? "read" : "unread"}`}
                      key={notice.id}
                    >
                      <span className="notice-dot" />
                      <div className="row-main">
                        <strong>{notice.title}</strong>
                        <span>{notice.message}</span>
                        <small>{new Date(notice.created_at).toLocaleString()}</small>
                      </div>
                      {!notice.read_at && (
                        <button
                          className="mark-button"
                          onClick={() => markRead.mutate(notice.id)}
                          aria-label={`Mark ${notice.title} as read`}
                        >
                          Mark read
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>
          <footer className="footer-note">
            SPECTER_AI <span>•</span> Scan execution is limited to project authorization and scope
            controls.
          </footer>
        </section>
      </div>
    </main>
  );
}

function Login({ onSignedIn }: { onSignedIn: (email: string) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      await signIn(email, password);
      onSignedIn(email);
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : "Unable to sign in. Check the API connection.",
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="login-page">
      <div className="login-art">
        <div className="brand">
          <span className="brand-mark">S</span>
          <span>
            SPECTER<span className="brand-light">_AI</span>
          </span>
        </div>
        <div className="art-copy">
          <span className="eyebrow">SECURITY OPERATIONS PLATFORM</span>
          <h1>
            See the exposure.
            <br />
            Understand the path.
          </h1>
          <p>One workspace for authorized assessments, findings, and security intelligence.</p>
        </div>
        <div className="orbit orbit-one" />
        <div className="orbit orbit-two" />
        <div className="art-caption">
          CONTROLLED EXECUTION <span>•</span> EVIDENCE LED
        </div>
      </div>
      <section className="login-side">
        <form className="login-card" onSubmit={submit}>
          <span className="eyebrow">WELCOME BACK</span>
          <h2>Sign in to SPECTER</h2>
          <p className="muted">Use your project account to access your workspace.</p>
          <label>
            Email address
            <input
              type="email"
              autoComplete="username"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              required
            />
          </label>
          <label>
            Password
            <input
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              required
            />
          </label>
          {error && <Notice tone="error">{error}</Notice>}
          <button className="primary-button" disabled={busy}>
            {busy ? "Signing in…" : "Sign in"}
            <span>→</span>
          </button>
          <span className="login-foot">Access is authenticated and project scoped.</span>
        </form>
      </section>
    </main>
  );
}
function Metric({
  label,
  value,
  detail,
}: {
  label: string;
  value: string | number;
  detail: string;
}) {
  return (
    <div className="metric">
      <span className="eyebrow">{label}</span>
      <strong>{value}</strong>
      <span>{detail}</span>
    </div>
  );
}
function Status({ value }: { value: string }) {
  const status = value.toLowerCase();
  return <span className={`status status-${status}`}>{value.replaceAll("_", " ")}</span>;
}
function Notice({ children, tone }: { children: React.ReactNode; tone: "error" | "info" }) {
  return <div className={`notice-box ${tone}`}>{children}</div>;
}
function Loading() {
  return (
    <div className="loading">
      <span className="spinner" /> Loading project data…
    </div>
  );
}
function Empty({ title, detail }: { title: string; detail: string }) {
  return (
    <div className="empty">
      <span className="empty-mark">⌁</span>
      <strong>{title}</strong>
      <span>{detail}</span>
    </div>
  );
}
