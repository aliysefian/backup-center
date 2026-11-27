import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import type { NotificationPolicy } from "@/api/types";
import { NotificationsForm, buildNotificationBody, initialValues } from "./NotificationsTab";

const policy: NotificationPolicy = {
  events: { backup_failed: true, backup_success: false },
  dedup_window_minutes: 360,
  providers: {
    email: { enabled: true, host: "smtp.example", port: 587, starttls: true, username: "u", password_file: "/data/secrets/_notify/email_password", from: "a@x", to: ["b@x"] },
    telegram: { enabled: false, bot_token_file: "", chat_id: "" },
    webhook: { enabled: false, url: "", secret_file: "/data/secrets/_notify/webhook_secret" },
  },
  events_catalog: { backup_failed: "error", backup_success: "info" },
};

describe("NotificationsForm", () => {
  it("never renders stored secrets or secret file paths, but shows stored chips", () => {
    const { container } = render(<NotificationsForm policy={policy} onSave={() => undefined} />);
    expect(container.innerHTML).not.toContain("/data/secrets");
    expect(screen.getAllByText(/stored/i).length).toBe(2);
    expect(screen.getByLabelText("Password")).toHaveValue("");
    expect(screen.getByLabelText("Password")).toHaveAttribute("type", "password");
  });

  it("sends secrets only when typed", async () => {
    const onSave = vi.fn();
    render(<NotificationsForm policy={policy} onSave={onSave} />);
    await userEvent.click(screen.getByRole("button", { name: /save notifications/i }));
    expect(onSave.mock.calls[0][0]).not.toHaveProperty("secrets");
    await userEvent.type(screen.getByLabelText("Password"), "s3cret-pass");
    await userEvent.click(screen.getByRole("button", { name: /save notifications/i }));
    expect(onSave.mock.calls[1][0].secrets).toEqual({ email_password: "s3cret-pass" });
  });

  it("body never contains *_file paths", () => {
    const body = buildNotificationBody(initialValues(policy));
    expect(JSON.stringify(body)).not.toMatch(/_file/);
    expect((body.providers as { email: { to: string[] } }).email.to).toEqual(["b@x"]);
  });
});
