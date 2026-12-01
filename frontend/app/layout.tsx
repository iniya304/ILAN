import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "ILAN Parent Dashboard",
  description: "Manage study sessions and review focus alerts.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
