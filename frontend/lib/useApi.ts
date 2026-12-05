"use client";
import { useEffect, useState } from "react";
import { ApiError, getJson } from "./api";

export function useApi<T>(path: string | null, params?: Record<string, string | number>) {
  const key = path ? path + JSON.stringify(params ?? {}) : null;
  const [state, setState] = useState<{ data?: T; error?: ApiError; loading: boolean }>({ loading: !!path });
  useEffect(() => {
    if (!path) return;
    let live = true;
    setState((s) => ({ data: s.data, loading: true }));
    getJson<T>(path, params)
      .then((data) => live && setState({ data, loading: false }))
      .catch((error: ApiError) => live && setState({ error, loading: false }));
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return state;
}
