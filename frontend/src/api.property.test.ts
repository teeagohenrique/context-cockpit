import * as fc from "fast-check";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchWithSession, SESSION_EXPIRED_MESSAGE, SessionAuthError } from "./api";

const HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"] as const;
const CREDENTIAL_MODES = [undefined, "omit", "same-origin", "include"] as const;
const NON_401_STATUSES = [200, 201, 204, 400, 403, 404, 409, 422, 500, 502, 503] as const;

describe("fetchWithSession property-based invariants", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("always forces credentials: include regardless of route, method, or caller credentials", async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.string(),
        fc.constantFrom(...HTTP_METHODS),
        fc.constantFrom(...CREDENTIAL_MODES),
        async (routeSuffix, method, callerCreds) => {
          const fetchMock = vi.fn().mockResolvedValue(
            new Response(JSON.stringify({ ok: true }), {
              status: 200,
              headers: { "Content-Type": "application/json" },
            })
          );
          vi.stubGlobal("fetch", fetchMock);

          const init: RequestInit = callerCreds ? { method, credentials: callerCreds } : { method };
          await fetchWithSession(`/${routeSuffix}`, init);

          expect(fetchMock).toHaveBeenCalledTimes(1);
          const calledInit = fetchMock.mock.calls[0][1] as RequestInit;
          expect(calledInit.credentials).toBe("include");
        }
      ),
      { numRuns: 50 }
    );
  });

  it("always rejects with SessionAuthError and SESSION_EXPIRED_MESSAGE on HTTP 401", async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.string(),
        fc.constantFrom(...HTTP_METHODS),
        fc.string(),
        async (routeSuffix, method, bodyText) => {
          const fetchMock = vi.fn().mockResolvedValue(new Response(bodyText, { status: 401 }));
          vi.stubGlobal("fetch", fetchMock);

          await expect(fetchWithSession(`/${routeSuffix}`, { method })).rejects.toSatisfy(
            (err: unknown) =>
              err instanceof SessionAuthError && err.message.includes(SESSION_EXPIRED_MESSAGE)
          );
        }
      ),
      { numRuns: 50 }
    );
  });

  it("never throws SessionAuthError for any non-401 HTTP status", async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.string(),
        fc.constantFrom(...HTTP_METHODS),
        fc.constantFrom(...NON_401_STATUSES),
        fc.string(),
        async (routeSuffix, method, status, bodyText) => {
          const body = status === 204 ? null : bodyText;
          const fetchMock = vi.fn().mockResolvedValue(new Response(body, { status }));
          vi.stubGlobal("fetch", fetchMock);

          const res = await fetchWithSession(`/${routeSuffix}`, { method });
          expect(res.status).toBe(status);
        }
      ),
      { numRuns: 50 }
    );
  });
});
