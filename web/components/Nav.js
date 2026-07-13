"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";

const I = {
  desk: (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <rect x="3" y="3" width="6" height="6" rx="1.5" /><rect x="11" y="3" width="6" height="6" rx="1.5" />
      <rect x="3" y="11" width="6" height="6" rx="1.5" /><rect x="11" y="11" width="6" height="6" rx="1.5" />
    </svg>
  ),
  orders: (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3 6.5 10 3l7 3.5v7L10 17l-7-3.5v-7Z" /><path d="M3 6.5 10 10l7-3.5" /><path d="M10 10v7" />
    </svg>
  ),
  listings: (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <path d="M10.5 3H16a1 1 0 0 1 1 1v5.5a1 1 0 0 1-.3.7l-6.6 6.6a1 1 0 0 1-1.4 0L3.2 11.3a1 1 0 0 1 0-1.4L9.8 3.3a1 1 0 0 1 .7-.3Z" />
      <circle cx="13.5" cy="6.5" r="1.2" fill="currentColor" stroke="none" />
    </svg>
  ),
  research: (
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3 14l4-4.5 3 2.5 6-7" /><path d="M12 5h4v4" />
    </svg>
  ),
};

const LINKS = [
  { href: "/dashboard", label: "Dashboard", icon: I.desk },
  { href: "/orders", label: "Orders", icon: I.orders },
  { href: "/listings", label: "Listings", icon: I.listings },
  { href: "/research", label: "Sold Comps", icon: I.research },
];

export default function Nav({ variant = "sidebar" }) {
  const path = usePathname();
  return (
    <nav className={variant === "tabbar" ? "tabbar" : "nav"}>
      {LINKS.map((l) => {
        const active = path.startsWith(l.href);
        return (
          <Link key={l.href} href={l.href} className={active ? "active" : ""}>
            <span className="nav-ico">{l.icon}</span>
            <span className="nav-lbl">{l.label}</span>
          </Link>
        );
      })}
    </nav>
  );
}
