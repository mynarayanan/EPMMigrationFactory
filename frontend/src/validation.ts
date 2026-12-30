import type { EnvInput, Project, ProjectInput } from "./types";

export const emptyEnv = (profile: EnvInput["profile"]): EnvInput => ({
  connector: "mock", url: "", version: "", profile, user: "", identity_domain: "", password_file_env: "",
  secret_env: "", auth_scheme: "basic", application: "", plan_type: "", base_snapshot: "",
});

/** Mirrors the server rules so users get instant feedback; the server remains the authority. */
export function validateEnv(e: EnvInput, suffixes: string[]): Record<string, string> {
  const err: Record<string, string> = {};
  if (e.connector === "mock") { if (!e.profile) err.profile = "Choose a simulated profile"; return err; }
  let u: URL | null = null;
  try { u = new URL(e.url); } catch { /* handled below */ }
  if (!u) err.url = "Enter the full environment URL, e.g. https://<name>.epm.<region>.ocs.oraclecloud.com";
  else if (u.protocol !== "https:") err.url = "URL must use https";
  else if (u.username || u.password) err.url = "Do not put credentials in the URL";
  else if (u.port && u.port !== "443") err.url = "Only the default HTTPS port is allowed";
  else if (/^[\d.]+$/.test(u.hostname) || u.hostname.includes(":") || u.hostname === "localhost") err.url = "Use the environment host name, not an IP address";
  else if (suffixes.length && !suffixes.some((s) => u!.hostname.toLowerCase().endsWith(s))) err.url = `Host must end with ${suffixes.join(" or ")}`;
  if (!/^[A-Za-z0-9._@-]{1,100}$/.test(e.user)) err.user = "Service account name is required (letters, digits . _ @ -)";
  if (e.identity_domain && !/^[A-Za-z0-9._-]{1,100}$/.test(e.identity_domain)) err.identity_domain = "Unsupported characters";
  if (!/^EPM_[A-Z0-9_]{1,60}$/.test(e.password_file_env)) err.password_file_env = "Must be a variable name like EPM_SOURCE_PWF (EPM_ prefix, capitals, digits, _)";
  if (!/^EPM_[A-Z0-9_]{1,60}$/.test(e.secret_env)) err.secret_env = "Must be a variable name like EPM_SOURCE_SECRET (EPM_ prefix, capitals, digits, _)";
  else if (e.secret_env === e.password_file_env) err.secret_env = "Must differ from the password-file variable";
  for (const k of ["application", "plan_type", "base_snapshot"] as const)
    if (e[k] && !/^[A-Za-z0-9_][A-Za-z0-9_ .-]{0,79}$/.test(e[k])) err[k] = "Unsupported characters";
  return err;
}

export function validateProject(p: ProjectInput, suffixes: string[]) {
  const errors: Record<string, string> = {};
  if (!p.name.trim()) errors.name = "Project name is required";
  for (const side of ["source", "target"] as const)
    for (const [k, v] of Object.entries(validateEnv(p[side], suffixes))) errors[`${side}.${k}`] = v;
  return errors;
}

/** Strip fields that don't apply to the chosen connector so the request body is minimal and valid. */
export function toPayload(p: ProjectInput): ProjectInput {
  const clean = (e: EnvInput): EnvInput => e.connector === "mock"
    ? { ...emptyEnv(e.profile), connector: "mock", version: e.version.trim() }
    : { ...emptyEnv(""), connector: "live", url: e.url.trim(), user: e.user.trim(), identity_domain: e.identity_domain.trim(),
        password_file_env: e.password_file_env.trim(), secret_env: e.secret_env.trim(), auth_scheme: e.auth_scheme,
        application: e.application.trim(), plan_type: e.plan_type.trim(), base_snapshot: e.base_snapshot.trim(), version: e.version.trim() };
  return { ...p, name: p.name.trim(), source: clean(p.source), target: clean(p.target) };
}

/** Rebuild form state from a stored project (stored env dicts omit default fields). */
export function fromProject(p: Project): ProjectInput {
  const env = (e: Record<string, unknown>): EnvInput => ({
    connector: e.connector === "live" ? "live" : "mock", url: String(e.url ?? ""), version: String(e.version ?? ""),
    profile: (e.profile as EnvInput["profile"]) ?? "", user: String(e.user ?? ""), identity_domain: String(e.identity_domain ?? ""),
    password_file_env: String(e.password_file_env ?? ""), secret_env: String(e.secret_env ?? ""),
    auth_scheme: e.auth_scheme === "bearer" ? "bearer" : "basic", application: String(e.application ?? ""),
    plan_type: String(e.plan_type ?? ""), base_snapshot: String(e.base_snapshot ?? ""),
  });
  return { name: p.name, client: p.client, owner: p.owner, planned_date: p.planned_date, pattern: p.pattern, settings: {},
    source: env(p.source), target: env(p.target) };
}

/** Compare environments as the server will see them (irrelevant fields stripped). */
export const sameEnv = (a: EnvInput, b: EnvInput) => JSON.stringify(toPayload({ ...EMPTY, source: a, target: a }).source) ===
  JSON.stringify(toPayload({ ...EMPTY, source: b, target: b }).source);
const EMPTY: ProjectInput = { name: "", client: "", owner: "", planned_date: "", pattern: "cloud_to_cloud", settings: {},
  source: emptyEnv("clean"), target: emptyEnv("empty_target") };
