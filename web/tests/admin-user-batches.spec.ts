// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, describe, expect, it, vi } from "vitest";
import { deleteUsers, importUsers } from "@/lib/admin-api";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("admin batch user API", () => {
  it("uploads a CSV file via FormData to /api/auth/users/import", async () => {
    let capturedUrl = "";
    let capturedInit: RequestInit | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        capturedUrl = typeof input === "string" ? input : input.toString();
        capturedInit = init;
        return Response.json({
          ok: true,
          created_count: 2,
          failed_count: 0,
          results: [
            { row: 1, username: "alice", ok: true },
            { row: 2, username: "bob", ok: true },
          ],
        });
      }),
    );

    const file = new File(["username,password\nalice,secret\n"], "users.csv", {
      type: "text/csv",
    });
    const result = await importUsers(file);

    expect(capturedUrl).toContain("/api/auth/users/import");
    expect(capturedInit?.method).toBe("POST");
    expect(capturedInit?.body).toBeInstanceOf(FormData);
    expect((capturedInit?.body as FormData).get("file")).toBe(file);
    expect(result.created_count).toBe(2);
    expect(result.failed_count).toBe(0);
  });

  it("surfaces backend detail when batch import fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        Response.json(
          { detail: "Only non-admin users can be provisioned" },
          { status: 400 },
        ),
      ),
    );

    const file = new File(["username,role\nroot,admin\n"], "bad.csv", {
      type: "text/csv",
    });
    await expect(importUsers(file)).rejects.toThrow(
      "Only non-admin users can be provisioned",
    );
  });

  it("posts selected usernames as JSON to /api/auth/users/batch-delete", async () => {
    let capturedUrl = "";
    let capturedBody = "";
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        capturedUrl = typeof input === "string" ? input : input.toString();
        capturedBody = String(init?.body ?? "");
        return Response.json({
          ok: true,
          deleted_count: 2,
          failed_count: 0,
          results: [
            { username: "alice", ok: true },
            { username: "bob", ok: true },
          ],
        });
      }),
    );

    const result = await deleteUsers(["alice", "bob"]);
    expect(capturedUrl).toContain("/api/auth/users/batch-delete");
    expect(JSON.parse(capturedBody)).toEqual({ usernames: ["alice", "bob"] });
    expect(result.deleted_count).toBe(2);
  });
});
