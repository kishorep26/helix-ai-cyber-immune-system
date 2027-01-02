import { useEffect, useState } from "react";

import { readLimits, type About } from "@/lib/api";

/** What Helix says about itself: `undefined` while asking, `null` if it cannot be reached. */
export function useAbout(): About | null | undefined {
  const [about, setAbout] = useState<About | null | undefined>(undefined);
  useEffect(() => {
    void readLimits().then(setAbout);
  }, []);
  return about;
}
