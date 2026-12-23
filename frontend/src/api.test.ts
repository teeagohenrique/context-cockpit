import { afterEach, describe, expect, it, vi } from "vitest";
import { api, fetchWithSession, SESSION_EXPIRED_MESSAGE, SessionAuthError } from "./api";

describe("api client credentials and 401 session handling", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("sends credentials: include on confirmItemEvidence, approveStage, authorizeSkillResource, and revokeSkillResource", async () => {
    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ status: "ok", message: "ok", data: null }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      )
    );
    vi.stubGlobal("fetch", fetchMock);

    await api.confirmItemEvidence("item_1");
    await api.approveStage("stg_1", "focus", 4000, "rat", {}, "fp_1", "idem_1");
    await api.authorizeSkillResource("proj_1", "skl_1", {
      resource_path: "scripts/check.py",
      state: "authorized",
      decided_by: "human",
      rationale: "ok",
    });
    await api.revokeSkillResource("proj_1", "skl_1", {
      decision_id: "dec_1",
      revoked_by: "human",
      rationale: "no longer needed",
    });

    expect(fetchMock).toHaveBeenCalledTimes(4);
    for (const call of fetchMock.mock.calls) {
      const init = call[1] as RequestInit;
      expect(init.credentials).toBe("include");
    }
  });

  it("throws SessionAuthError with bootstrap guidance on 401 without masking 403/500 or 409", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "unauth" }), { status: 401 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "unauth" }), { status: 401 }))
      .mockResolvedValueOnce(new Response("forbidden", { status: 403 }))
      .mockResolvedValueOnce(new Response("server err", { status: 500 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: "conflict", message: "stale", data: null }), {
          status: 409,
          headers: { "Content-Type": "application/json" },
        })
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(api.createProject({ name: "P", north_star: "N" })).rejects.toThrow(
      SessionAuthError
    );
    await expect(
      api.approveStage("stg_1", "focus", 4000, "rat", {}, "fp_1", "idem_1")
    ).rejects.toThrow(SESSION_EXPIRED_MESSAGE);

    await expect(api.createProject({ name: "P", north_star: "N" })).rejects.toThrow("HTTP 403");
    await expect(api.createProject({ name: "P", north_star: "N" })).rejects.toThrow("HTTP 500");

    const conflict = await api.approveStage("stg_1", "focus", 4000, "rat", {}, "fp_1", "idem_1");
    expect(conflict.status).toBe("conflict");
  });

  it("forces credentials: include even when caller init passes credentials: omit", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );
    vi.stubGlobal("fetch", fetchMock);

    await fetchWithSession("/items/item_1/confirm-evidence", {
      method: "POST",
      credentials: "omit",
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(init.credentials).toBe("include");
  });

  it("sends credentials: include on GET listProjects and throws SessionAuthError on 401", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "unauth" }), { status: 401 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(api.listProjects()).resolves.toEqual([]);
    await expect(api.listProjects()).rejects.toThrow(SessionAuthError);

    expect(fetchMock).toHaveBeenCalledTimes(2);
    for (const call of fetchMock.mock.calls) {
      const init = call[1] as RequestInit;
      expect(init.credentials).toBe("include");
    }
  });
});
