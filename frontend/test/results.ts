/**
 * Real checks of the author's own sites, recorded on 2027-01-01 (UTC), in the shape of the API.
 * Times are rounded to a tenth of a millisecond, as the engine does.
 */
import { readResult, type CheckResult } from "@/lib/api";

import raw from "./fixtures.json";

export type Name = keyof typeof raw;
export const recorded = (name: Name, changes: Partial<CheckResult> = {}): CheckResult => ({
  ...readResult(raw[name]),
  ...changes,
});
export { raw };
