import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import {
  LIFECYCLE_LABELS,
  REASON_LABELS,
  RESOURCE_STATE_LABELS,
  STATUS_LABELS,
  VERIFICATION_LABELS,
  humanLifecycle,
  humanReason,
  humanResourceState,
  humanStatus,
  humanVerification,
} from "./labels";

const LABEL_CASES: Array<{
  name: string;
  table: Record<string, string>;
  fn: (key: string) => string;
}> = [
  { name: "humanLifecycle", table: LIFECYCLE_LABELS, fn: humanLifecycle },
  { name: "humanVerification", table: VERIFICATION_LABELS, fn: humanVerification },
  { name: "humanReason", table: REASON_LABELS, fn: humanReason },
  { name: "humanStatus", table: STATUS_LABELS, fn: humanStatus },
  { name: "humanResourceState", table: RESOURCE_STATE_LABELS, fn: humanResourceState },
];

const PROTOTYPE_KEYS = [
  "toString",
  "constructor",
  "valueOf",
  "hasOwnProperty",
  "__proto__",
  "isPrototypeOf",
  "propertyIsEnumerable",
  "toLocaleString",
] as const;

describe("labels property-based invariants", () => {
  for (const { name, table, fn } of LABEL_CASES) {
    describe(name, () => {
      it("always returns a string and falls back to input when key is not an own property", () => {
        fc.assert(
          fc.property(fc.string(), (input) => {
            const result = fn(input);
            expect(typeof result).toBe("string");
            if (!Object.hasOwn(table, input)) {
              expect(result).toBe(input);
            }
          }),
          { numRuns: 100 }
        );
      });

      it("is safe against Object.prototype key collisions", () => {
        for (const protoKey of PROTOTYPE_KEYS) {
          const result = fn(protoKey);
          expect(typeof result).toBe("string");
          if (!Object.hasOwn(table, protoKey)) {
            expect(result).toBe(protoKey);
          }
        }
      });

      it("maps every known domain key to a non-empty label", () => {
        const keys = Object.keys(table);
        fc.assert(
          fc.property(fc.constantFrom(...keys), (key) => {
            const result = fn(key);
            expect(result).toBe(table[key]);
            expect(result.trim().length).toBeGreaterThan(0);
          }),
          { numRuns: 100 }
        );
      });

      it("is deterministic across repeated calls", () => {
        fc.assert(
          fc.property(fc.string(), (input) => {
            expect(fn(input)).toBe(fn(input));
          }),
          { numRuns: 100 }
        );
      });
    });
  }
});
