// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { docs } from "./content";
import { DocArticle } from "./DocView";
import { CodeBlock, parseMeta, prepare, stripMarkers } from "./markdown";
import { SetupGuide } from "./SetupGuide";
import { resetForTests, setInput, set, get } from "./guideState";
import { defaultsFor } from "./guideModel";

vi.mock("./Mermaid", () => ({ Mermaid: () => null }));
const doc = (slug: string) => docs.find((d) => d.slug === slug)!;

beforeEach(() => { localStorage.clear(); resetForTests(); });
afterEach(() => cleanup());

describe("placeholders", () => {
  const vars = { values: { source_id: "my-lab", unit_timer: "backup-export-my-lab.timer" }, touched: ["source_id"] };
  it("are plain text in prose, marked in code and inline code, and leave Docker's own templates alone", () => {
    const out = prepare("Use {{source_id}} here.\n\n`{{unit_timer}}`\n\n```bash [PRODUCTION SERVER]\nsystemctl enable {{unit_timer}}\ndocker ps --format '{{.Names}} {{end}}'\n```\n", vars);
    expect(out).toContain("Use my-lab here.");
    expect(out).toMatch(/eunit_timerbackup-export-my-lab\.timer/);
    expect(out).toMatch(/usource_id|enable e/);
    expect(out).toContain("{{.Names}} {{end}}");
    expect(stripMarkers(out)).toContain("systemctl enable backup-export-my-lab.timer");
  });
  it("an unknown key is left visible rather than silently dropped", () => expect(prepare("{{nope}}", vars)).toBe("{{nope}}"));
});

describe("code blocks", () => {
  it("parse the execution context, the file and the output marker from the fence", () => {
    expect(parseMeta("[PRODUCTION SERVER: /etc/backup-export/config.yaml]")).toEqual({ ctx: "PRODUCTION SERVER", file: "/etc/backup-export/config.yaml", output: false });
    expect(parseMeta("output")).toMatchObject({ output: true });
    expect(parseMeta(undefined)).toEqual({ ctx: undefined, file: undefined, output: false });
  });
  it("show where the command runs, copy it without the placeholder markers, and label output as output", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    render(<><CodeBlock lang="bash" meta="[BACKUP CENTER UI]" code={"echo esource_idgitlab-prod"} /><CodeBlock lang="text" meta="output" code="ok" /></>);
    expect(screen.getByText("BACKUP CENTER UI")).toBeTruthy();
    expect(screen.getByText("Expected output")).toBeTruthy();
    expect(document.querySelector("mark.ph-e")?.textContent).toBe("gitlab-prod");
    await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: /copy/i })[0]); });
    expect(writeText).toHaveBeenCalledWith("echo gitlab-prod");
    expect(screen.getAllByRole("button", { name: /copy/i })).toHaveLength(1); // output blocks have no copy button
  });
});

describe("documentation pages use the one state", () => {
  it("the GitLab tutorial shows the example units until the reader sets their own, then every occurrence follows", () => {
    render(<DocArticle doc={doc("tutorial-gitlab-read-only")} />);
    expect(screen.getAllByText(/backup-export-gitlab-prod/).length).toBeGreaterThan(2);
    act(() => setInput({ source_id: "my-lab", compose_project: "lab" }));
    expect(screen.queryAllByText(/backup-export-gitlab-prod/)).toHaveLength(0);
    expect(screen.getAllByText(/backup-export-my-lab/).length).toBeGreaterThan(2);
    expect(document.querySelectorAll("mark.ph-u").length).toBeGreaterThan(0);
    expect(document.body.textContent).not.toContain("gitlab-main");
  });
  it("a PostgreSQL document keeps its own examples when the reader's setup is for GitLab, but shares the server values", () => {
    act(() => setInput({ source_id: "my-gitlab", prod_host: "h.example.com" }));
    render(<DocArticle doc={doc("tutorial-postgresql-read-only")} />);
    expect(document.body.textContent).toContain("backup-export-shop-db.timer");
    expect(document.body.textContent).not.toContain("my-gitlab");
    expect(document.body.textContent).toContain("h.example.com");
  });
  it("tutorials get a step list with progress, the deployment context and the related error codes", () => {
    render(<DocArticle doc={doc("tutorial-gitlab-read-only")} />);
    const steps = within(screen.getByLabelText("Steps"));
    expect(steps.getAllByRole("listitem")).toHaveLength(12);
    fireEvent.click(steps.getByRole("button", { name: /Mark done: Step 1\./ }));
    expect(screen.getByText(/1 done/)).toBeTruthy();
    expect(screen.getByLabelText("Your deployment")).toBeTruthy();
    expect(within(screen.getByLabelText("Related troubleshooting")).getByText("publish_cross_mount")).toBeTruthy();
  });
  it("the troubleshooting center is searchable by an error message", () => {
    render(<DocArticle doc={doc("troubleshooting-export")} />);
    fireEvent.change(screen.getByPlaceholderText(/paste an error message/), { target: { value: "Invalid cross-device link" } });
    expect(screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual(["publish_cross_mount"]);
    fireEvent.change(screen.getByPlaceholderText(/paste an error message/), { target: { value: "zzzz no such error" } });
    expect(screen.getByText(/No entry matches/)).toBeTruthy();
  });
  it("the storage page embeds the capacity calculator and its numbers react", () => {
    render(<DocArticle doc={doc("ops-storage-retention")} />);
    const peak = () => screen.getByTestId("peak").textContent;
    const before = peak();
    fireEvent.change(screen.getAllByRole("spinbutton")[0], { target: { value: "100" } });
    expect(peak()).not.toBe(before);
    expect(screen.getAllByText(/Assumptions/).length).toBeGreaterThan(0);
  });
});

describe("interactive guide", () => {
  const sec = () => within(screen.getByTestId("guide-step"));
  const type = (label: RegExp | string, v: string) => fireEvent.change(screen.getByLabelText(label), { target: { value: v } });

  it("has eleven stages, asks only provider-relevant questions, and has no password field anywhere", () => {
    render(<SetupGuide />);
    expect(screen.getByRole("navigation", { name: "Setup stages" }).querySelectorAll("li")).toHaveLength(11);
    expect(document.querySelectorAll("input[type=password]")).toHaveLength(0);
    fireEvent.click(screen.getByLabelText(/Application files/));
    fireEvent.click(screen.getByRole("button", { name: /Describe the two servers/ }));
    fireEvent.click(screen.getByRole("button", { name: /Identify the application deployment/ }));
    expect(screen.getByLabelText(/Path to back up/)).toBeTruthy();
    expect(screen.queryByLabelText(/Backup role/)).toBeNull();
  });
  it("GitLab never shows a PostgreSQL role, databases or credential", () => {
    render(<SetupGuide />);
    fireEvent.click(screen.getByRole("button", { name: /Identify the application deployment/ }));
    expect(screen.queryByLabelText(/Backup role/)).toBeNull();
    expect(screen.queryByLabelText(/Databases/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/credential_ref|CREATE ROLE/);
  });
  it("changing the source id updates the generated configuration, the units and the scheduling commands", () => {
    render(<SetupGuide />);
    fireEvent.click(screen.getByRole("button", { name: /Identify the application deployment/ }));
    type(/Source id/, "my-gitlab");
    expect(screen.getAllByText(/backup-export-my-gitlab\.timer/).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: /Generate and review the configuration/ }));
    expect(document.querySelector(".guide-card pre")?.textContent).toContain("id: my-gitlab");
    expect(document.querySelector(".codeblock-file")?.textContent).toBe("/etc/backup-export/config.yaml");
    fireEvent.click(screen.getByRole("button", { name: /Configure scheduling/ }));
    expect([...document.querySelectorAll(".guide-card pre")].map((p) => p.textContent).join("\n")).toMatch(/systemctl enable --now backup-export-my-gitlab\.timer backup-export-retention\.timer/);
    expect(screen.queryByText(/backup-export-gitlab-prod/)).toBeNull();
  });
  it("blocks Next on an invalid value and on an unconfirmed stage, and shows why", () => {
    render(<SetupGuide />);
    const next = () => screen.getByRole("button", { name: /Next/ }) as HTMLButtonElement;
    expect(next().disabled).toBe(true);
    fireEvent.click(screen.getByLabelText(/I chose the provider/));
    expect(next().disabled).toBe(false);
    fireEvent.click(next());
    type(/BACKUP CENTER SERVER address/, "not an ip");
    expect(screen.getAllByRole("alert").map((a) => a.textContent).join(" ")).toMatch(/IP address/);
    fireEvent.click(screen.getByLabelText(/the server is registered/));
    expect(next().disabled).toBe(true);
  });
  it("generates a config.yaml with enabled stated and offers to download it", () => {
    render(<SetupGuide />);
    fireEvent.click(screen.getByRole("button", { name: /Generate and review the configuration/ }));
    expect(document.querySelector(".guide-card pre")?.textContent).toContain("enabled: true");
    expect(sec().getByRole("button", { name: /Download config.yaml/ })).toBeTruthy();
    fireEvent.click(sec().getByLabelText(/Enabled/));
    expect(document.querySelector(".guide-card pre")?.textContent).toContain("enabled: false");
  });
  it("keeps names and progress, but never secrets, in this browser, and can start over", () => {
    const { unmount } = render(<SetupGuide />);
    fireEvent.click(screen.getByLabelText(/I chose the provider/));
    fireEvent.click(screen.getByRole("button", { name: /Describe the two servers/ }));
    type(/Server id in Backup Center/, "prod9");
    unmount();
    resetForTests();
    render(<SetupGuide />);
    expect((screen.getByLabelText(/Server id in Backup Center/) as HTMLInputElement).value).toBe("prod9");
    expect(screen.getByText(/1 of 11 stages done/)).toBeTruthy();
    const stored = localStorage.getItem("bc-setup-guide-v2") ?? "";
    expect(stored).not.toMatch(/password|PRIVATE KEY|token|BEGIN OPENSSH/i); // include_secrets is a yes/no choice, not a secret
    expect(Object.keys(JSON.parse(stored).inputs)).not.toEqual(expect.arrayContaining(["password"]));
    vi.spyOn(window, "confirm").mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: /Start over/ }));
    expect(screen.getByText(/0 of 11 stages done/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Describe the two servers/ }));
    expect((screen.getByLabelText(/Server id in Backup Center/) as HTMLInputElement).value).toBe("prod-gitlab");
  });
  it("parses pasted docker output locally and fills the names", () => {
    render(<SetupGuide />);
    fireEvent.click(screen.getByRole("button", { name: /Identify the application deployment/ }));
    fireEvent.change(screen.getByLabelText("docker ps output"), { target: { value: "web-1\tmysite\tweb\tnginx\nglab\tgl\tgitlab\tgitlab/gitlab-ee:17" } });
    fireEvent.click(screen.getByRole("button", { name: "Use glab" }));
    expect((screen.getByLabelText(/Compose project/) as HTMLInputElement).value).toBe("gl");
    expect((screen.getByLabelText(/Compose service/) as HTMLInputElement).value).toBe("gitlab");
    expect(document.querySelector(".parser")?.textContent).toMatch(/not\s+a check of your server/);
  });
  it("labels every command block with the machine it runs on", () => {
    render(<SetupGuide />);
    for (const n of [3, 4, 5, 7, 8]) {
      fireEvent.click(screen.getAllByRole("navigation", { name: "Setup stages" })[0].querySelectorAll("button")[n]);
      const blocks = document.querySelectorAll(".codeblock:not(.output)");
      blocks.forEach((b) => expect(["PRODUCTION SERVER", "BACKUP CENTER SERVER", "BACKUP CENTER UI", "ADMIN WORKSTATION", "INSIDE CONTAINER"]).toContain((b as HTMLElement).dataset.context));
    }
    expect(get().inputs).toEqual(defaultsFor("gitlab"));
    set((s) => s);
  });
});
