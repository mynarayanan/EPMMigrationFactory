import { render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { setToken } from "../api";

const PW = "int-test-pw"; const T = { timeout: 30_000 };
beforeEach(() => { setToken(null); sessionStorage.clear(); window.history.pushState({}, "", "/"); });

async function signIn(user: string) {
  const ux = userEvent.setup();
  await ux.type(await screen.findByLabelText("Username"), user);
  await ux.type(screen.getByLabelText("Password"), PW);
  await ux.click(screen.getByRole("button", { name: "Sign in" }));
  await screen.findByRole("button", { name: "Sign out" }, T);
  return ux;
}
type UX = ReturnType<typeof userEvent.setup>;
/** Create the project via the API (deterministic id) and open it the way a bookmark/deep link would. */
async function newDemoAndOpen(_ux: UX) {
  const { api } = await import("../api");
  const project = await api.demo("clean");
  window.history.pushState({}, "", `/projects/${project.id}`);
  window.dispatchEvent(new PopStateEvent("popstate"));
  await screen.findByRole("tab", { name: /readiness/i }, T);
}
const scoreShown = () => screen.findByText((_, el) => el?.className === "score", {}, T);

test("renaming a project keeps its assessment; changing an environment discards it until discovery is re-run", async () => {
  render(<App />); const ux = await signIn("olivia");
  await newDemoAndOpen(ux);
  await scoreShown();

  // 1) descriptive edit: nothing is invalidated
  await ux.click(screen.getByRole("link", { name: "Edit project" }));
  const name = await screen.findByLabelText("Project name");
  await ux.clear(name); await ux.type(name, "Renamed by operator");
  expect(screen.queryByText(/Changing an environment resets the assessment/)).toBeNull();
  await ux.click(screen.getByRole("button", { name: "Save changes" }));
  await screen.findByRole("heading", { name: "Renamed by operator" }, T);
  await scoreShown();                                              // still assessed

  // 2) environment edit: warning shown, assessment discarded, rediscovery produces the NEW result
  await ux.click(screen.getByRole("link", { name: "Edit project" }));
  await ux.selectOptions(await screen.findByLabelText("Simulated profile", { selector: "#source-profile" }), "issues");
  expect(await screen.findByText(/Changing an environment resets the assessment/, {}, T)).toBeInTheDocument();
  await ux.click(screen.getByRole("button", { name: "Save changes" }));
  await screen.findByRole("heading", { name: "Renamed by operator" }, T);
  expect(await screen.findByText(/This assessment is out of date/, {}, T)).toBeInTheDocument();
  expect(document.querySelector(".score")).toBeNull();
  await ux.click(screen.getByRole("button", { name: /Run discovery/ }));
  expect((await screen.findAllByText(/Critical gate failed/, {}, T)).length).toBeGreaterThanOrEqual(2);
  expect(screen.queryByText(/out of date/)).toBeNull();
});

test("once execution has started, environments are locked but descriptive fields stay editable", async () => {
  render(<App />); const ux = await signIn("olivia");
  await newDemoAndOpen(ux);
  await ux.click(screen.getByRole("tab", { name: /plan & execution/i }));
  await ux.click(await screen.findByRole("button", { name: "Generate migration plan" }));
  await ux.click(await screen.findByRole("button", { name: "Run next step" }, T));
  await waitFor(() => expect(screen.getAllByText("COMPLETE").length).toBeGreaterThan(0), T);

  await ux.click(screen.getByRole("link", { name: "Edit project" }));
  expect(await screen.findByText(/Environments are locked/, {}, T)).toBeInTheDocument();
  expect(screen.getByLabelText("Simulated profile", { selector: "#source-profile" })).toBeDisabled();
  expect(screen.getByLabelText("Connection type", { selector: "#target-connector" })).toBeDisabled();
  const owner = screen.getByLabelText("Migration owner");
  await ux.clear(owner); await ux.type(owner, "amy");
  await ux.click(screen.getByRole("button", { name: "Save changes" }));
  await screen.findByRole("tab", { name: /readiness/i }, T);        // saved and returned to the project
});

test("approvers have no Edit button and the route refuses them", async () => {
  render(<App />); let ux = await signIn("olivia");
  await newDemoAndOpen(ux);
  const pid = window.location.pathname.split("/").pop();
  await ux.click(screen.getByRole("button", { name: "Sign out" }));
  ux = await signIn("alan");
  await screen.findByRole("tab", { name: /readiness/i }, T);
  expect(screen.queryByRole("link", { name: "Edit project" })).toBeNull();
  // deep-link to the edit route the way a browser navigation would (pushState alone does not notify the router)
  window.history.pushState({}, "", `/projects/${pid}/edit`);
  window.dispatchEvent(new PopStateEvent("popstate"));
  expect(await screen.findByText("Your role cannot edit projects.", {}, T)).toBeInTheDocument();
  expect(within(document.body).queryByRole("form", { name: "Edit migration project" })).toBeNull();
  void ux;
});
