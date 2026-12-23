import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Chat condivisa",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

export default function PublicShareLayout({ children }: { children: React.ReactNode }) {
  return <>{children}</>;
}
