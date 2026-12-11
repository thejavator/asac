import { useEffect, useState } from "react";

const BASE = "/app";

function readParts(): string[] {
  return window.location.pathname.slice(BASE.length).split("/").filter(Boolean).map(decodeURIComponent);
}

export function useRoute(): [string[], (to: string) => void] {
  const [loc, setLoc] = useState<{ parts: string[]; search: string }>(() => ({
    parts: readParts(),
    search: window.location.search,
  }));
  useEffect(() => {
    const on = () => setLoc({ parts: readParts(), search: window.location.search });
    window.addEventListener("popstate", on);
    return () => window.removeEventListener("popstate", on);
  }, []);
  const go = (to: string) => {
    window.history.pushState({}, "", BASE + to);
    setLoc({ parts: readParts(), search: window.location.search });
  };
  return [loc.parts, go];
}
