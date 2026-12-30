import { emptyEnv, toPayload, validateEnv, validateProject } from "./validation";
import type { EnvInput, ProjectInput } from "./types";

const SUF = [".oraclecloud.com"];
const live = (o: Partial<EnvInput> = {}): EnvInput => ({ ...emptyEnv(""), connector: "live", url: "https://acme.epm.us-phoenix-1.ocs.oraclecloud.com",
  user: "svc.migration", password_file_env: "EPM_SOURCE_PWF", secret_env: "EPM_SOURCE_SECRET", ...o });

test("a valid live environment has no errors", () => expect(validateEnv(live(), SUF)).toEqual({}));
test("simulated environments only need a profile", () => {
  expect(validateEnv(emptyEnv("clean"), SUF)).toEqual({}); expect(validateEnv({ ...emptyEnv(""), connector: "mock" }, SUF)).toHaveProperty("profile");
});

test.each([
  ["http://acme.oraclecloud.com", "https"], ["https://10.0.0.5", "IP"], ["https://169.254.169.254", "IP"], ["https://localhost", "IP"],
  ["https://evil.example.com", "must end with"], ["https://u:p@acme.oraclecloud.com", "credentials"], ["https://acme.oraclecloud.com:8443", "port"],
  ["not a url", "full environment URL"], ["", "full environment URL"], ["https://acme.oraclecloud.com.evil.com", "must end with"],
])("rejects URL %s", (url, msg) => expect(validateEnv(live({ url }), SUF).url).toContain(msg));

test.each(["DATABASE_URL", "JWT_SECRET", "epm_lower", "EPM_", "EPM_A B", ""])("rejects credential variable name %j", (n) =>
  expect(validateEnv(live({ password_file_env: n }), SUF)).toHaveProperty("password_file_env"));

test("rejects bad service account names", () => {
  expect(validateEnv(live({ user: "" }), SUF)).toHaveProperty("user"); expect(validateEnv(live({ user: "a b;rm" }), SUF)).toHaveProperty("user");
});

const proj = (o: Partial<ProjectInput> = {}): ProjectInput => ({ name: "P", client: "", owner: "", planned_date: "", pattern: "cloud_to_cloud",
  source: emptyEnv("clean"), target: emptyEnv("empty_target"), settings: {}, ...o });

test("project errors are keyed by side.field", () => {
  const e = validateProject(proj({ name: " ", source: live({ url: "http://x" }) }), SUF);
  expect(Object.keys(e).sort()).toEqual(["name", "source.url"]);
});

test("payload drops fields irrelevant to the chosen connector", () => {
  const out = toPayload(proj({ source: live({ profile: "clean", url: "  https://a.oraclecloud.com " }), target: { ...emptyEnv("empty_target"), url: "https://leftover", user: "x" } }));
  expect(out.source.profile).toBe(""); expect(out.source.url).toBe("https://a.oraclecloud.com");
  expect(out.target).toMatchObject({ connector: "mock", profile: "empty_target", url: "", user: "", password_file_env: "" });
});

import { fromProject, sameEnv } from "./validation";
import type { Project } from "./types";

const stored = (o: Record<string, unknown>, t: Record<string, unknown> = { connector: "mock", profile: "empty_target" }): Project => ({
  id: 1, name: "N", client: "C", pattern: "cloud_to_cloud", owner: "o", planned_date: "2027-01-01", status: "DRAFT", paused: false, created_by: "x",
  created_at: "", source: o, target: t, settings: {} });

test("fromProject rebuilds the form from sparse stored env dicts", () => {
  const f = fromProject(stored({ connector: "live", url: "https://a.oraclecloud.com", user: "svc", password_file_env: "EPM_X" }));
  expect(f.source).toMatchObject({ connector: "live", url: "https://a.oraclecloud.com", user: "svc", identity_domain: "", version: "" });
  expect(f.target).toMatchObject({ connector: "mock", profile: "empty_target" });
});

test("sameEnv ignores fields that do not apply, so a rename never looks like an environment change", () => {
  const demo = fromProject(stored({ connector: "mock", profile: "clean", version: "25.09", url: "https://source-test.example.oraclecloud.com" }));
  const untouched = { ...demo.source };
  expect(sameEnv(demo.source, untouched)).toBe(true);
  expect(sameEnv(demo.source, { ...demo.source, url: "" })).toBe(true);                    // url is irrelevant for simulated
  expect(sameEnv(demo.source, { ...demo.source, profile: "issues" })).toBe(false);
  expect(sameEnv(demo.source, { ...demo.source, version: "25.10" })).toBe(false);
  expect(sameEnv(demo.source, { ...demo.source, connector: "live" })).toBe(false);
});

import { describe as d2, it as i2, expect as e2 } from "vitest";
d2("REST credential fields", () => {
  i2("secret variable is required, EPM_-prefixed and different from the password file", () => {
    e2(validateEnv(live({ secret_env: "" }), SUF)).toHaveProperty("secret_env");
    e2(validateEnv(live({ secret_env: "DATABASE_URL" }), SUF)).toHaveProperty("secret_env");
    e2(validateEnv(live({ secret_env: "EPM_SOURCE_PWF" }), SUF)).toHaveProperty("secret_env");
    e2(validateEnv(live(), SUF)).toEqual({});
  });
  i2("optional names are validated and trimmed into the payload", () => {
    e2(validateEnv(live({ application: "../x" }), SUF)).toHaveProperty("application");
    e2(validateEnv(live({ plan_type: "a/b" }), SUF)).toHaveProperty("plan_type");
    const out = toPayload({ name: "n", client: "", owner: "", planned_date: "", pattern: "cloud_to_cloud", settings: {},
      source: live({ application: " Vision ", auth_scheme: "bearer" }), target: emptyEnv("empty_target") });
    e2(out.source).toMatchObject({ application: "Vision", auth_scheme: "bearer", secret_env: "EPM_SOURCE_SECRET" });
  });
});
