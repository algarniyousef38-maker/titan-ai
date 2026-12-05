"use client";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import type { Source } from "./api";

type Ctx = { source: Source; setSource: (s: Source) => void; ready: boolean };
const SourceCtx = createContext<Ctx | null>(null);

export function SourceProvider({ children }: { children: ReactNode }) {
  const [source, setS] = useState<Source>("binance");
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const v = window.localStorage.getItem("titan.source");
    if (v === "binance" || v === "demo") setS(v);
    setReady(true);
  }, []);
  const setSource = (s: Source) => { window.localStorage.setItem("titan.source", s); setS(s); };
  return <SourceCtx.Provider value={{ source, setSource, ready }}>{children}</SourceCtx.Provider>;
}

export function useSource(): Ctx {
  const c = useContext(SourceCtx);
  if (!c) throw new Error("useSource outside provider");
  return c;
}
