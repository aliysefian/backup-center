import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { CreateUserForm, userCreateSchema } from "./UsersTab";

describe("user creation", () => {
  it("schema requires a 12 character password", () => {
    expect(userCreateSchema.safeParse({ username: "alice", password: "short", role: "viewer" }).success).toBe(false);
    expect(userCreateSchema.safeParse({ username: "alice", password: "long-enough-pw", role: "viewer" }).success).toBe(true);
    expect(userCreateSchema.safeParse({ username: "a!", password: "long-enough-pw", role: "viewer" }).success).toBe(false);
  });

  it("form blocks submit and shows the min-length error", async () => {
    const onSubmit = vi.fn();
    render(<CreateUserForm onSubmit={onSubmit} />);
    await userEvent.type(screen.getByLabelText(/username/i), "alice");
    await userEvent.type(screen.getByLabelText(/initial password/i), "short");
    await userEvent.click(screen.getByRole("button", { name: /create user/i }));
    expect(await screen.findByText(/at least 12 characters/i)).toBeInTheDocument();
    expect(onSubmit).not.toHaveBeenCalled();
    await userEvent.clear(screen.getByLabelText(/initial password/i));
    await userEvent.type(screen.getByLabelText(/initial password/i), "a-long-enough-password");
    await userEvent.click(screen.getByRole("button", { name: /create user/i }));
    await vi.waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ username: "alice", role: "viewer" });
  });
});
