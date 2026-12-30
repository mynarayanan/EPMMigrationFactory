import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import { useNotify } from "../notify";
import type { EnvInput, ProjectInput } from "../types";
import { emptyEnv, fromProject, sameEnv, toPayload, validateProject } from "../validation";

type FieldProps = { id: string; label: string; value: string; error?: string; hint?: string; onValue: (v: string) => void } &
  Omit<React.InputHTMLAttributes<HTMLInputElement>, "id" | "value" | "onChange">;

// Defined at module level on purpose: a component declared inside another component is a new type on every render,
// which remounts the <input> and drops focus after each keystroke.
function Field({ id, label, value, error, hint, onValue, ...rest }: FieldProps) {
  return (
    <div><label htmlFor={id}>{label}</label>
      <input id={id} value={value} aria-invalid={!!error} aria-describedby={error ? `${id}-e` : undefined} onChange={(e) => onValue(e.target.value)} {...rest} />
      {hint && !error && <small className="muted">{hint}</small>}
      {error && <small id={`${id}-e`} className="field-error" role="alert">{error}</small>}</div>
  );
}

function EnvFields({ side, env, onChange, errors, hostHint, disabled }: {
  side: "source" | "target"; env: EnvInput; onChange: (e: EnvInput) => void; errors: Record<string, string>; hostHint: string; disabled?: boolean;
}) {
  const set = (k: keyof EnvInput, v: string) => onChange({ ...env, [k]: v });
  const f = (k: keyof EnvInput, label: string, extra: Partial<FieldProps> = {}) => (
    <Field id={`${side}-${k}`} label={label} value={env[k]} error={errors[`${side}.${k}`]} onValue={(v) => set(k, v)} {...extra} />);
  const id = (k: string) => `${side}-${k}`;
  return (
    <fieldset className="panel stack" disabled={disabled}>
      <legend><b>{side === "source" ? "Source environment" : "Target environment"}</b></legend>
      <div><label htmlFor={id("connector")}>Connection type</label>
        <select id={id("connector")} value={env.connector} onChange={(e) => onChange({ ...env, connector: e.target.value as EnvInput["connector"] })}>
          <option value="mock">Simulated environment (demo / testing)</option><option value="live">Oracle Cloud EPM (live)</option></select></div>
      {env.connector === "mock" ? (
        <div><label htmlFor={id("profile")}>Simulated profile</label>
          <select id={id("profile")} value={env.profile} onChange={(e) => set("profile", e.target.value)}>
            {side === "source" ? <><option value="clean">Clean Planning application</option><option value="issues">Planning application with compatibility issues</option></>
                               : <option value="empty_target">Empty target environment</option>}</select></div>
      ) : (
        <>
          {f("url", "Environment URL", { placeholder: "https://<name>.epm.<region>.ocs.oraclecloud.com", hint: hostHint, inputMode: "url" })}
          <div className="fields">
            {f("user", "Service account", { autoComplete: "off" })}
            {f("identity_domain", "Identity domain (optional)", { autoComplete: "off" })}
          </div>
          {f("secret_env", "REST secret variable name", { placeholder: `EPM_${side.toUpperCase()}_SECRET`, autoComplete: "off", spellCheck: false,
            hint: "Not a password. The name of a server-side environment variable holding the service-account password or an OAuth 2 access token, used for REST inventory." })}
          <div><label htmlFor={id("auth_scheme")}>REST authentication</label>
            <select id={id("auth_scheme")} value={env.auth_scheme} onChange={(e) => set("auth_scheme", e.target.value)}>
              <option value="basic">Basic (service account + password)</option><option value="bearer">OAuth 2 bearer token</option></select></div>
          <div className="fields">
            {f("application", "Application (if more than one)", { autoComplete: "off" })}
            {f("plan_type", "Plan type (to count dimensions)", { autoComplete: "off" })}
          </div>
          {side === "source" && f("base_snapshot", "Snapshot to repeat-export (optional)", { placeholder: "Artifact Snapshot", autoComplete: "off",
            hint: "Oracle's repeat export re-runs an existing snapshot's export settings. Default: the daily 'Artifact Snapshot'." })}
          {f("password_file_env", "Password-file variable name", { placeholder: `EPM_${side.toUpperCase()}_PWF`, autoComplete: "off", spellCheck: false,
            hint: "Not a password. The name of a server-side environment variable that holds the path to an EPM Automate encrypted password file." })}
        </>)}
      {f("version", "Version (optional)", { placeholder: "e.g. 25.09" })}
    </fieldset>
  );
}

export function ProjectForm({ mode, initial, lockReason, busy, serverErr, onSubmit }: {
  mode: "create" | "edit"; initial: ProjectInput; lockReason?: string | null; busy: boolean; serverErr: string;
  onSubmit: (p: ProjectInput, envChanged: { source: boolean; target: boolean }) => void;
}) {
  const cfg = useQuery({ queryKey: ["config"], queryFn: api.config });
  const [p, setP] = useState<ProjectInput>(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const suffixes = cfg.data?.epm_host_suffixes ?? [];
  const live = p.source.connector === "live" || p.target.connector === "live";
  const hint = suffixes.length ? `Must end with ${suffixes.join(" or ")}` : "";
  const changed = { source: !sameEnv(p.source, initial.source), target: !sameEnv(p.target, initial.target) };
  const anyEnvChange = mode === "edit" && (changed.source || changed.target);

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const errs = validateProject(p, suffixes); setErrors(errs);
    if (!Object.keys(errs).length) onSubmit(p, changed);
  }
  return (
    <form className="stack" onSubmit={submit} noValidate aria-label={mode === "create" ? "Create migration project" : "Edit migration project"}>
      <div className="panel stack">
        <div className="fields">
          <div><label htmlFor="name">Project name</label><input id="name" value={p.name} aria-invalid={!!errors.name} onChange={(e) => setP({ ...p, name: e.target.value })} />
            {errors.name && <small className="field-error" role="alert">{errors.name}</small>}</div>
          <div><label htmlFor="client">Client / business unit</label><input id="client" value={p.client} onChange={(e) => setP({ ...p, client: e.target.value })} /></div>
          <div><label htmlFor="owner">Migration owner</label><input id="owner" value={p.owner} onChange={(e) => setP({ ...p, owner: e.target.value })} /></div>
          <div><label htmlFor="date">Planned migration date</label><input id="date" type="date" value={p.planned_date} onChange={(e) => setP({ ...p, planned_date: e.target.value })} /></div>
          <div><label htmlFor="pattern">Migration pattern</label><select id="pattern" value={p.pattern} disabled={mode === "edit"} onChange={(e) => setP({ ...p, pattern: e.target.value })}>
            <option value="cloud_to_cloud">Cloud EPM → Cloud EPM (snapshot)</option></select></div>
        </div>
      </div>
      {mode === "edit" && lockReason && <div className="alert warn" role="status"><b>Environments are locked.</b> {lockReason}. Name, client, owner and date can still be edited.</div>}
      <div className="row" style={{ alignItems: "flex-start", gap: 20 }}>
        <div className="grow"><EnvFields side="source" env={p.source} errors={errors} hostHint={hint} disabled={!!lockReason && mode === "edit"} onChange={(source) => setP({ ...p, source })} /></div>
        <div className="grow"><EnvFields side="target" env={p.target} errors={errors} hostHint={hint} disabled={!!lockReason && mode === "edit"} onChange={(target) => setP({ ...p, target })} /></div>
      </div>
      {anyEnvChange && <div className="alert warn" role="status"><b>Changing an environment resets the assessment.</b> The readiness score, plan and step approvals
        are discarded, and connectivity and inventory must be collected again before it can be re-assessed.</div>}
      {live && <div className="alert warn"><b>Live connections are not proven yet.</b> They need EPM Automate installed on the API server and the password file mounted there.
        Live inventory is not implemented, so discovery and assessment cannot complete for a live environment until it is.</div>}
      {serverErr && <div className="alert" role="alert">{serverErr}</div>}
      <div className="row"><button className="btn" disabled={busy}>{mode === "create" ? "Create project" : "Save changes"}</button>
        <Link className="btn ghost" to={mode === "create" ? "/" : `/projects/${(initial as ProjectInput & { id?: number }).id ?? ""}`} style={{ textDecoration: "none" }}>Cancel</Link></div>
    </form>
  );
}

export default function NewProject() {
  const { me } = useAuth(); const nav = useNavigate(); const notify = useNotify(); const qc = useQueryClient();
  const [busy, setBusy] = useState(false); const [serverErr, setServerErr] = useState("");
  if (me && !me.can.create_project) return <div className="alert warn">Your role cannot create projects.</div>;
  const initial: ProjectInput = { name: "", client: "", owner: me?.username ?? "", planned_date: "", pattern: "cloud_to_cloud",
    source: emptyEnv("clean"), target: emptyEnv("empty_target"), settings: {} };
  async function submit(p: ProjectInput) {
    setServerErr(""); setBusy(true);
    try {
      const created = await api.createProject(toPayload(p));
      await qc.invalidateQueries({ queryKey: ["projects"] });
      notify("ok", "Project created. Run discovery on the Readiness tab.");
      nav(`/projects/${created.id}`);
    } catch (x) { setServerErr(x instanceof ApiError ? x.message : "Could not create the project"); } finally { setBusy(false); }
  }
  return (<div className="stack"><p><Link to="/">← Portfolio</Link></p><h2>New migration project</h2>
    <ProjectForm mode="create" initial={initial} busy={busy} serverErr={serverErr} onSubmit={submit} /></div>);
}

export function EditProject() {
  const pid = Number(useParams().id); const { me } = useAuth(); const nav = useNavigate(); const notify = useNotify(); const qc = useQueryClient();
  const { data, error } = useQuery({ queryKey: ["p", pid, "detail"], queryFn: () => api.project(pid) });
  const [busy, setBusy] = useState(false); const [serverErr, setServerErr] = useState("");
  if (me && !me.can.configure) return <div className="alert warn">Your role cannot edit projects.</div>;
  if (error) return <div className="alert">{(error as Error).message}</div>;
  if (!data) return <p className="muted">Loading…</p>;
  const initial = { ...fromProject(data.project), id: pid };
  async function submit(p: ProjectInput, ch: { source: boolean; target: boolean }) {
    setServerErr(""); setBusy(true);
    const body = toPayload(p);
    try {
      await api.updateProject(pid, { name: body.name, client: body.client, owner: body.owner, planned_date: body.planned_date,
        ...(ch.source ? { source: body.source } : {}), ...(ch.target ? { target: body.target } : {}) });
      await qc.invalidateQueries({ queryKey: ["p", pid] }); await qc.invalidateQueries({ queryKey: ["projects"] });
      notify("ok", ch.source || ch.target ? "Saved. Re-run discovery and assessment." : "Saved");
      nav(`/projects/${pid}`);
    } catch (x) { setServerErr(x instanceof ApiError ? x.message : "Could not save"); } finally { setBusy(false); }
  }
  return (<div className="stack"><p><Link to={`/projects/${pid}`}>← Back to project</Link></p><h2>Edit project #{pid}</h2>
    <ProjectForm mode="edit" initial={initial} lockReason={data.env_lock_reason} busy={busy} serverErr={serverErr} onSubmit={submit} /></div>);
}
