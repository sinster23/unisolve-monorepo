import type { Metadata } from "next";
import SakugaScripts from "@/components/SakugaScripts";
import "./globals.css";

export const metadata: Metadata = {
  title: "Developer Profile Aggregator",
  description: "A self-hosted developer profile and coding statistics dashboard.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body>
        {children}
        <SakugaScripts />
      </body>
    </html>
  );
}
