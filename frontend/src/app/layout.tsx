import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "IncidentIQ — Autonomous SRE Incident Command Center",
  description:
    "Multi-hop Agentic RAG, Text-to-SQL Telemetry Diagnostics, and HITL Rollback Remediation.",
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-obsidian text-slate-100 antialiased">
        {children}
      </body>
    </html>
  );
}
