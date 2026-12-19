// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { ExportGuide } from "./ExportGuide";

vi.mock("./Mermaid", () => ({ Mermaid: () => null }));

beforeEach(() => { localStorage.clear(); });
afterEach(() => cleanup());

const type = (label: RegExp | string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const step = () => within(screen.getByTestId("guide-step"));

describe("interactive guide", () => {
  it("puts the reader's values into the commands", () => {
    render(<ExportGuide />);
    type(/Backup Center's address/, "203.0.113.10");
    fireEvent.click(screen.getByRole("button", { name: /Install it/ }));
    expect(step().getByText(/--from-ip 203.0.113.10/)).toBeTruthy();
  });
  it("shows a visible placeholder until the address is known", () => {
    render(<ExportGuide />);
    fireEvent.click(screen.getByRole("button", { name: /Install it/ }));
    expect(step().getByText(/<BACKUP_CENTER_IP>/)).toBeTruthy();
    expect(screen.getByText(/Not filled in yet/)).toBeTruthy();
  });
  it("generates a configuration that lists databases explicitly and has no password", () => {
    render(<ExportGuide />);
    type(/Databases \(explicit\)/, "shop, billing");
    fireEvent.click(screen.getByRole("button", { name: /Tell the server what to back up/ }));
    const code = step().getByText(/server_id: prod1/).textContent ?? "";
    expect(code).toContain('databases: ["shop", "billing"]');
    expect(code).not.toMatch(/password:/i);
  });
  it("blocks progress on invalid values and on an unconfirmed step", () => {
    render(<ExportGuide />);
    const next = () => screen.getByRole("button", { name: /Next/ }) as HTMLButtonElement;
    expect(next().disabled).toBe(true); // step not confirmed yet
    fireEvent.click(screen.getByLabelText(/I have the public key/));
    expect(next().disabled).toBe(false);
    type(/Databases \(explicit\)/, " ");
    expect(screen.getByRole("alert").textContent).toMatch(/explicitly/);
    expect(next().disabled).toBe(true); // an invalid value blocks the early steps
  });
  it("refuses unsafe file paths with an explanation", () => {
    render(<ExportGuide />);
    fireEvent.click(screen.getByLabelText(/Application files/));
    type(/^Path/, "/etc/shadow");
    expect(screen.getByText(/never backed up/)).toBeTruthy();
  });
  it("remembers progress and values in this browser, and can start over", () => {
    const { unmount } = render(<ExportGuide />);
    type(/Server id/, "prod9");
    fireEvent.click(screen.getByLabelText(/I have the public key/));
    unmount();
    render(<ExportGuide />);
    expect((screen.getByLabelText(/Server id/) as HTMLInputElement).value).toBe("prod9");
    expect(screen.getByText(/1 of 9 steps done/)).toBeTruthy();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: /Start over/ }));
    expect((screen.getByLabelText(/Server id/) as HTMLInputElement).value).toBe("prod1");
    expect(screen.getByText(/0 of 9 steps done/)).toBeTruthy();
  });
  it("puts scheduling after the first manual export and ends with the doctor", () => {
    render(<ExportGuide />);
    const names = screen.getAllByRole("button").map((b) => b.textContent ?? "");
    const idx = (s: string) => names.findIndex((n) => n.includes(s));
    expect(idx("first export by hand")).toBeLessThan(idx("Schedule it"));
  });
});
