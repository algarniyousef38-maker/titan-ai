"use client";
import type { ReactNode } from "react";
import { Shell } from "@/components/Shell";
import { I18nProvider } from "@/lib/i18n";
import { SourceProvider } from "@/lib/source";

export function Providers({ children }: { children: ReactNode }) {
  return (
    <I18nProvider>
      <SourceProvider>
        <Shell>{children}</Shell>
      </SourceProvider>
    </I18nProvider>
  );
}
