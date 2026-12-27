import { useSyncExternalStore } from "react";

export interface Route {
  page: "overview" | "jobs" | "job" | "history" | "unknown";
  id: string;
  query: URLSearchParams;
}

export function parseRoute(hash: string): Route {
  const [path = "", search = ""] = hash.replace(/^#/, "").split("?");
  const [first = "", second = ""] = path.split("/").filter(Boolean).map(safeDecode);
  const query = new URLSearchParams(search);
  if (first === "") return { page: "overview", id: "", query };
  if (first === "jobs") return { page: second ? "job" : "jobs", id: second, query };
  if (first === "history") return { page: "history", id: "", query };
  return { page: "unknown", id: "", query };
}

function safeDecode(text: string): string {
  try {
    return decodeURIComponent(text);
  } catch {
    return text;
  }
}

function subscribe(listener: () => void): () => void {
  window.addEventListener("hashchange", listener);
  return () => window.removeEventListener("hashchange", listener);
}

export function useRoute(): Route {
  return parseRoute(useSyncExternalStore(subscribe, () => window.location.hash));
}

export const jobLink = (id: string): string => `#/jobs/${encodeURIComponent(id)}`;
