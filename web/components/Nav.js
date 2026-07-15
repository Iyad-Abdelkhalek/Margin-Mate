"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";

const _p = (d) => (
  <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6"
       strokeLinecap="round" strokeLinejoin="round">{d}</svg>
);

const I = {
  desk: _p(<><rect x="3" y="3" width="6" height="6" rx="1.5" /><rect x="11" y="3" width="6" height="6" rx="1.5" />
    <rect x="3" y="11" width="6" height="6" rx="1.5" /><rect x="11" y="11" width="6" height="6" rx="1.5" /></>),
  orders: _p(<><path d="M3 6.5 10 3l7 3.5v7L10 17l-7-3.5v-7Z" /><path d="M3 6.5 10 10l7-3.5" /><path d="M10 10v7" /></>),
  inventory: _p(<><rect x="3" y="10" width="14" height="7" rx="1.5" /><path d="M5 10V6.5A1.5 1.5 0 0 1 6.5 5h7A1.5 1.5 0 0 1 15 6.5V10" /><path d="M8 13.5h4" /></>),
  sales: _p(<><circle cx="10" cy="10" r="7" /><path d="M12.5 7.8c-.4-.9-1.4-1.3-2.5-1.3-1.3 0-2.4.7-2.4 1.8 0 2.4 5 1.2 5 3.6 0 1.1-1.1 1.8-2.6 1.8-1.2 0-2.2-.5-2.6-1.4" /><path d="M10 5v10" /></>),
  expenses: _p(<><rect x="2.5" y="5" width="15" height="11" rx="2" /><path d="M2.5 8.5h15" /><path d="M5.5 12.5h4" /></>),
  listings: _p(<><path d="M10.5 3H16a1 1 0 0 1 1 1v5.5a1 1 0 0 1-.3.7l-6.6 6.6a1 1 0 0 1-1.4 0L3.2 11.3a1 1 0 0 1 0-1.4L9.8 3.3a1 1 0 0 1 .7-.3Z" />
    <circle cx="13.5" cy="6.5" r="1.2" fill="currentColor" stroke="none" /></>),
  parcels: _p(<><path d="M2.5 5.5h9.5v9H2.5z" /><path d="M12 8h3l2.5 3v3.5H12" /><circle cx="5.8" cy="15.8" r="1.7" /><circle cx="14.4" cy="15.8" r="1.7" /></>),
  preorders: _p(<><circle cx="10" cy="10" r="7" /><path d="M10 6v4l2.8 2" /></>),
  tools: _p(<><path d="M12.6 4.2a3.6 3.6 0 0 0-4.9 4.3L3 13.2a1.6 1.6 0 0 0 0 2.3l1.5 1.5a1.6 1.6 0 0 0 2.3 0l4.7-4.7a3.6 3.6 0 0 0 4.3-4.9l-2.4 2.4-2.2-.6-.6-2.2 2-2.8Z" /></>),
  research: _p(<><path d="M3 14l4-4.5 3 2.5 6-7" /><path d="M12 5h4v4" /></>),
  reports: _p(<><rect x="4" y="2.5" width="12" height="15" rx="1.5" /><path d="M7 6.5h6M7 9.5h6M7 12.5h3.5" /></>),
  analytics: _p(<><path d="M3 17V3" /><path d="M3 17h14" /><rect x="6" y="10" width="2.6" height="4.5" rx="0.8" />
    <rect x="10.2" y="7" width="2.6" height="7.5" rx="0.8" /><rect x="14.4" y="4.5" width="2.6" height="10" rx="0.8" /></>),
  settings: _p(<><circle cx="10" cy="10" r="2.6" />
    <path d="M10 2.5v2M10 15.5v2M2.5 10h2M15.5 10h2M4.7 4.7l1.4 1.4M13.9 13.9l1.4 1.4M15.3 4.7l-1.4 1.4M6.1 13.9l-1.4 1.4" /></>),
};

const GROUPS = [
  { name: "Operate", links: [
    { href: "/dashboard", label: "Dashboard", icon: I.desk },
    { href: "/orders", label: "Orders", icon: I.orders },
    { href: "/parcels", label: "Parcels", icon: I.parcels },
    { href: "/preorders", label: "Preorders", icon: I.preorders },
    { href: "/inventory", label: "Inventory", icon: I.inventory },
  ]},
  { name: "Sell", links: [
    { href: "/sales", label: "Sales", icon: I.sales },
    { href: "/listings", label: "Listings", icon: I.listings },
    { href: "/research", label: "Sold Comps", icon: I.research },
    { href: "/tools", label: "Toolbox", icon: I.tools },
  ]},
  { name: "Money", links: [
    { href: "/expenses", label: "Expenses", icon: I.expenses },
    { href: "/reports", label: "Tax Reports", icon: I.reports },
    { href: "/analytics", label: "Analytics", icon: I.analytics },
  ]},
];

function NavLink({ l, path }) {
  return (
    <Link href={l.href} className={path.startsWith(l.href) ? "active" : ""}>
      <span className="nav-ico">{l.icon}</span>
      <span className="nav-lbl">{l.label}</span>
    </Link>
  );
}

export default function Nav({ variant = "sidebar" }) {
  const path = usePathname();
  if (variant === "tabbar") {
    // The desktop sidebar reaches Settings from its footer; on mobile that footer
    // is hidden, so append Settings here to keep it one tap away.
    const links = [...GROUPS.flatMap((g) => g.links),
                   { href: "/settings", label: "Settings", icon: I.settings }];
    return (
      <nav className="tabbar">
        {links.map((l) => <NavLink key={l.href} l={l} path={path} />)}
      </nav>
    );
  }
  return (
    <nav className="nav">
      {GROUPS.map((g) => (
        <div className="nav-group" key={g.name}>
          <div className="nav-group-lbl">{g.name}</div>
          {g.links.map((l) => <NavLink key={l.href} l={l} path={path} />)}
        </div>
      ))}
    </nav>
  );
}
