import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError } from "@/api/client";
import {
  signIn,
  signUp,
  signOut,
  useCurrentUser,
  useCreateOrganization,
  useCreateProject,
  useMarkNotificationRead,
  useAuthorizationRecords,
  useCreateAuthorization,
  useCreateTarget,
  useLaunchScan,
  useNotifications,
  useOrganizations,
  usePlugins,
  useProjects,
  useScans,
  useTargets,
  useTransitionProject,
  type AuthorizationRecord,
  type Project,
  type Target,
} from "@/features/workspace/api";

export function WorkspacePage() {
  const queryClient = useQueryClient();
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
  const project = projects.data?.find((item) => item.id === selectedProject);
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
              queryClient.clear();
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
            <SetupCard
              title="Create your organization"
              detail="Organizations contain projects, members, and authorized assessments."
            >
              <OrganizationForm onCreated={(id) => setOrganizationId(id)} />
            </SetupCard>
          )}
          {!projects.isLoading && orgId && projects.data?.length === 0 && (
            <SetupCard
              title="Create your first project"
              detail="A project keeps targets, authorization records, scan activity, and reports together."
            >
              <ProjectForm organizationId={orgId} onCreated={(id) => setProjectId(id)} />
            </SetupCard>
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
          {project && <ProjectOperations project={project} projectId={selectedProject} />}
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
                        {scan.status.toLowerCase() === "failed" && scan.error_message && (
                          <small className="scan-error">{scan.error_message}</small>
                        )}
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

function ProjectOperations({ project, projectId }: { project: Project; projectId: string }) {
  const targets = useTargets(projectId, true);
  const authorizations = useAuthorizationRecords(projectId, true);
  const plugins = usePlugins(true);
  const createTarget = useCreateTarget(projectId);
  const createAuthorization = useCreateAuthorization(projectId);
  const transition = useTransitionProject(projectId);
  const launch = useLaunchScan(projectId);
  const [targetValue, setTargetValue] = useState("");
  const [targetType, setTargetType] = useState<Target["target_type"]>("domain");
  const [clientName, setClientName] = useState("");
  const [documentReference, setDocumentReference] = useState("");
  const [authorizedFrom, setAuthorizedFrom] = useState(new Date().toISOString().slice(0, 10));
  const [authorizedTo, setAuthorizedTo] = useState(() => {
    const date = new Date();
    date.setFullYear(date.getFullYear() + 1);
    return date.toISOString().slice(0, 10);
  });
  const [allowedTargets, setAllowedTargets] = useState("");
  const [plugin, setPlugin] = useState("");
  const [pluginConfig, setPluginConfig] = useState("{}");
  const [selectedTargets, setSelectedTargets] = useState<string[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [message, setMessage] = useState("");
  const activeAuthorization = authorizations.data?.some(isCurrentAuthorization);

  async function activateProject() {
    setMessage("");
    try {
      if (project.state === "draft") await transition.mutateAsync("authorized");
      await transition.mutateAsync("active");
      setMessage(
        "Project activated. Scope Guard still validates each scan at launch and execution.",
      );
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not change project state.");
    }
  }

  async function submitTarget(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setMessage("");
    try {
      await createTarget.mutateAsync({ value: targetValue.trim(), target_type: targetType });
      setTargetValue("");
      setMessage(
        "Target added. It will only be scannable when covered by an active authorization record.",
      );
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not add target.");
    }
  }

  async function submitAuthorization(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setMessage("");
    try {
      await createAuthorization.mutateAsync({
        client_name: clientName.trim(),
        document_reference: documentReference.trim(),
        authorized_from: authorizedFrom,
        authorized_to: authorizedTo,
        allowed_targets: allowedTargets
          .split(",")
          .map((value) => value.trim())
          .filter(Boolean),
      });
      setClientName("");
      setDocumentReference("");
      setAllowedTargets("");
      setMessage(
        "Authorization record saved. Confirm the document reference and dates before activating the project.",
      );
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not save authorization.");
    }
  }

  async function submitScan(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setMessage("");
    if (!confirmed) {
      setMessage(
        "Confirm that the selected targets are covered by your authorization before launching.",
      );
      return;
    }
    let config: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(pluginConfig);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error();
      config = parsed as Record<string, unknown>;
    } catch {
      setMessage("Plugin configuration must be a valid JSON object.");
      return;
    }
    try {
      await launch.mutateAsync({ plugin, plugin_config: config, target_ids: selectedTargets });
      setSelectedTargets([]);
      setConfirmed(false);
      setMessage(
        "Scan queued. Scope Guard validated the targets; the worker will validate scope again before execution.",
      );
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Scan was not launched.");
    }
  }

  return (
    <>
      {message && (
        <Notice
          tone={
            message.includes("could not") ||
            message.includes("not launched") ||
            message.includes("valid JSON")
              ? "error"
              : "info"
          }
        >
          {message}
        </Notice>
      )}
      <div className="section-grid project-setup">
        <section className="panel">
          <div className="panel-heading">
            <div>
              <span className="eyebrow">SCOPE & PERMISSION</span>
              <h2>Authorization</h2>
            </div>
            <Status value={project.state} />
          </div>
          <div className="compact-list">
            {authorizations.data?.map((record) => (
              <div className="compact-row" key={record.id}>
                <div>
                  <strong>{record.client_name}</strong>
                  <span>
                    {record.authorized_from} to {record.authorized_to}
                  </span>
                </div>
                <Status value={authorizationDisplayStatus(record)} />
              </div>
            ))}
          </div>
          {!authorizations.data?.length && (
            <p className="helper-text">
              Add the signed authorization reference and the exact targets approved for this
              engagement.
            </p>
          )}
          <form className="inline-form" onSubmit={submitAuthorization}>
            <div className="form-two">
              <label>
                Client / authority
                <input
                  value={clientName}
                  onChange={(e) => setClientName(e.target.value)}
                  required
                  maxLength={255}
                />
              </label>
              <label>
                Document reference
                <input
                  value={documentReference}
                  onChange={(e) => setDocumentReference(e.target.value)}
                  required
                  placeholder="approved document URL or ID"
                />
              </label>
            </div>
            <div className="form-two">
              <label>
                Valid from
                <input
                  type="date"
                  value={authorizedFrom}
                  onChange={(e) => setAuthorizedFrom(e.target.value)}
                  required
                />
              </label>
              <label>
                Valid to
                <input
                  type="date"
                  value={authorizedTo}
                  onChange={(e) => setAuthorizedTo(e.target.value)}
                  required
                />
              </label>
            </div>
            <label>
              Allowed targets (comma separated)
              <input
                value={allowedTargets}
                onChange={(e) => setAllowedTargets(e.target.value)}
                placeholder="exact target values; blank covers all project targets"
              />
            </label>
            {!allowedTargets.trim() && (
              <span className="warning-text">
                Blank allowed targets means the record covers every target in this project.
              </span>
            )}
            <div className="form-actions">
              <button className="secondary-button" disabled={createAuthorization.isPending}>
                {createAuthorization.isPending ? "Saving…" : "Add authorization"}
              </button>
              {project.state !== "active" && (
                <button
                  type="button"
                  className="primary-button compact-button"
                  disabled={!activeAuthorization || transition.isPending}
                  onClick={() => void activateProject()}
                >
                  {transition.isPending ? "Updating…" : "Activate project"}
                  <span>→</span>
                </button>
              )}
            </div>
          </form>
        </section>
        <section className="panel">
          <div className="panel-heading">
            <div>
              <span className="eyebrow">ASSET SCOPE</span>
              <h2>Targets</h2>
            </div>
            <span className="count-pill">{targets.data?.length ?? 0}</span>
          </div>
          <div className="compact-list">
            {targets.data?.map((target) => (
              <div className="compact-row" key={target.id}>
                <div>
                  <strong>{target.value}</strong>
                  <span>{target.target_type}</span>
                </div>
                <Status value={target.in_scope ? "in_scope" : "out_of_scope"} />
              </div>
            ))}
          </div>
          {!targets.data?.length && (
            <p className="helper-text">
              Add IPs, CIDRs, domains, or URLs to this project. A target is not permission to scan
              it; authorization is checked separately.
            </p>
          )}
          <form className="inline-form" onSubmit={submitTarget}>
            <div className="form-two">
              <label>
                Target value
                <input
                  value={targetValue}
                  onChange={(e) => setTargetValue(e.target.value)}
                  required
                  placeholder="host.example.com"
                />
              </label>
              <label>
                Type
                <select
                  value={targetType}
                  onChange={(e) => setTargetType(e.target.value as Target["target_type"])}
                >
                  <option value="domain">Domain</option>
                  <option value="ip">IP address</option>
                  <option value="cidr">CIDR</option>
                  <option value="url">URL</option>
                </select>
              </label>
            </div>
            <button className="secondary-button" disabled={createTarget.isPending}>
              {createTarget.isPending ? "Adding…" : "Add target"}
            </button>
          </form>
        </section>
      </div>
      <section className="panel launch-panel">
        <div className="panel-heading">
          <div>
            <span className="eyebrow">CONTROLLED EXECUTION</span>
            <h2>Launch a scoped scan</h2>
          </div>
          <span className="count-pill">{project.state.toUpperCase()}</span>
        </div>
        {project.state !== "active" && (
          <p className="helper-text">
            Activate the project before launching scans. This requires a currently valid
            authorization record.
          </p>
        )}
        {!activeAuthorization && (
          <p className="helper-text">
            There is no currently active authorization record. Add valid authorization before scan
            launch.
          </p>
        )}
        <form className="launch-form" onSubmit={(event) => void submitScan(event)}>
          <div className="form-two">
            <label>
              Plugin
              <select value={plugin} onChange={(e) => setPlugin(e.target.value)} required>
                <option value="">Select plugin</option>
                {plugins.data?.map((item) => (
                  <option key={item.name} value={item.name}>
                    {item.name} · {item.category}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Plugin configuration (JSON)
              <textarea
                rows={3}
                value={pluginConfig}
                onChange={(e) => setPluginConfig(e.target.value)}
                spellCheck={false}
              />
            </label>
          </div>
          <fieldset className="target-picker">
            <legend>Choose in-scope targets</legend>
            {targets.data
              ?.filter((target) => target.in_scope)
              .map((target) => (
                <label className="check-row" key={target.id}>
                  <input
                    type="checkbox"
                    checked={selectedTargets.includes(target.id)}
                    onChange={(e) =>
                      setSelectedTargets(
                        e.target.checked
                          ? [...selectedTargets, target.id]
                          : selectedTargets.filter((id) => id !== target.id),
                      )
                    }
                  />
                  <span>{target.value}</span>
                  <small>{target.target_type}</small>
                </label>
              ))}
            {!targets.data?.some((target) => target.in_scope) && (
              <span className="helper-text">No in-scope targets available.</span>
            )}
          </fieldset>
          <div className="launch-footer">
            <label className="confirm-row">
              <input
                type="checkbox"
                checked={confirmed}
                onChange={(e) => setConfirmed(e.target.checked)}
              />
              I confirm these targets are covered by the supplied authorization.
            </label>
            <button
              className="primary-button compact-button"
              disabled={
                launch.isPending ||
                project.state !== "active" ||
                !activeAuthorization ||
                !selectedTargets.length ||
                !plugin
              }
            >
              {launch.isPending ? "Validating scope…" : "Validate scope & launch"}
              <span>→</span>
            </button>
          </div>
        </form>
      </section>
    </>
  );
}

function OrganizationForm({ onCreated }: { onCreated: (id: string) => void }) {
  const create = useCreateOrganization();
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  return (
    <form
      className="setup-form"
      onSubmit={async (event) => {
        event.preventDefault();
        setError("");
        try {
          const organization = await create.mutateAsync(name.trim());
          onCreated(organization.id);
        } catch (caught) {
          setError(caught instanceof Error ? caught.message : "Could not create organization.");
        }
      }}
    >
      <label>
        Organization name
        <input
          value={name}
          onChange={(event) => setName(event.target.value)}
          required
          maxLength={255}
        />
      </label>
      {error && <Notice tone="error">{error}</Notice>}
      <button className="primary-button compact-button" disabled={create.isPending}>
        {create.isPending ? "Creating…" : "Create organization"}
        <span>→</span>
      </button>
    </form>
  );
}

function ProjectForm({
  organizationId,
  onCreated,
}: {
  organizationId: string;
  onCreated: (id: string) => void;
}) {
  const create = useCreateProject(organizationId);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState("");
  return (
    <form
      className="setup-form"
      onSubmit={async (event) => {
        event.preventDefault();
        setError("");
        try {
          const project = await create.mutateAsync({
            name: name.trim(),
            description: description.trim(),
          });
          onCreated(project.id);
        } catch (caught) {
          setError(caught instanceof Error ? caught.message : "Could not create project.");
        }
      }}
    >
      <label>
        Project name
        <input
          value={name}
          onChange={(event) => setName(event.target.value)}
          required
          maxLength={255}
        />
      </label>
      <label>
        Description
        <input
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          placeholder="Optional engagement context"
        />
      </label>
      {error && <Notice tone="error">{error}</Notice>}
      <button className="primary-button compact-button" disabled={create.isPending}>
        {create.isPending ? "Creating…" : "Create project"}
        <span>→</span>
      </button>
    </form>
  );
}

function SetupCard({
  children,
  title,
  detail,
}: {
  children: React.ReactNode;
  title: string;
  detail: string;
}) {
  return (
    <section className="setup-card">
      <div>
        <span className="eyebrow">WORKSPACE SETUP</span>
        <h2>{title}</h2>
        <p>{detail}</p>
      </div>
      {children}
    </section>
  );
}

function isCurrentAuthorization(record: AuthorizationRecord) {
  const today = new Date().toISOString().slice(0, 10);
  return (
    record.status === "active" && record.authorized_from <= today && record.authorized_to >= today
  );
}

function authorizationDisplayStatus(record: AuthorizationRecord) {
  if (record.status !== "active") return record.status;
  const today = new Date().toISOString().slice(0, 10);
  if (record.authorized_from > today) return "scheduled";
  if (record.authorized_to < today) return "expired";
  return "active";
}

function Login({ onSignedIn }: { onSignedIn: (email: string) => void }) {
  const [register, setRegister] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fullName, setFullName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      if (register) await signUp(fullName, email, password);
      else await signIn(email, password);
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
          <span className="eyebrow">{register ? "GET STARTED" : "WELCOME BACK"}</span>
          <h2>{register ? "Create your account" : "Sign in to SPECTER"}</h2>
          <p className="muted">
            {register
              ? "Create an account to start your security workspace."
              : "Use your project account to access your workspace."}
          </p>
          {register && (
            <label>
              Full name
              <input
                autoComplete="name"
                value={fullName}
                onChange={(event) => setFullName(event.target.value)}
                required
                maxLength={255}
              />
            </label>
          )}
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
              minLength={register ? 8 : undefined}
              required
            />
          </label>
          {error && <Notice tone="error">{error}</Notice>}
          <button className="primary-button" disabled={busy}>
            {busy
              ? register
                ? "Creating account…"
                : "Signing in…"
              : register
                ? "Create account"
                : "Sign in"}
            <span>→</span>
          </button>
          <button
            type="button"
            className="auth-toggle"
            onClick={() => {
              setRegister(!register);
              setError("");
            }}
          >
            {register ? "Already have an account? Sign in" : "New to SPECTER? Create an account"}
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
