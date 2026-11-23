import type { AnchorHTMLAttributes } from 'react';
// Exported preview uses complete static HTML navigations, avoiding runtime/RSC requests.
// Keep this boundary explicit for the later PR2-backed PR3 integration.
export default function StaticLink(props:AnchorHTMLAttributes<HTMLAnchorElement>){return <a {...props}/>;}
