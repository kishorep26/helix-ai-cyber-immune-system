import { useEffect, useState, useSyncExternalStore } from "react";

import type { Answer } from "@/lib/api";
import { openStatus, type Status } from "@/lib/watching";

export const LOOK_AGAIN_MS = 5 * 60_000;
const never = () => () => {};

/** The parts of this page's address after `/status/`. Empty until the browser has the page. */
export function useStatusPath(): string[] {
  const path = useSyncExternalStore(never, () => location.pathname, () => "");
  return path.split("/").slice(2);
}

/**
 * The public facts about a watch. They are asked for again while somebody looks at the page, so
 * that a page left open does not go on saying "Working". If that fails, the page says so.
 */
export function useStatus(id: string | undefined): Answer<Status> | null {
  const [answer, setAnswer] = useState<Answer<Status> | null>(null);
  useEffect(() => {
    if (id === undefined) return;
    let current = true;
    const look = async () => {
      if (document.visibilityState === "hidden") return;
      const fresh = await openStatus(id);
      if (current) setAnswer(fresh);
    };
    void look();
    const timer = setInterval(look, LOOK_AGAIN_MS);
    document.addEventListener("visibilitychange", look);
    return () => {
      current = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", look);
    };
  }, [id]);
  return answer;
}
