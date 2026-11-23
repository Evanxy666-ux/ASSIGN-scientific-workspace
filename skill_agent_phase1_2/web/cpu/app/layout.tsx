import type {Metadata} from 'next';
import type {ReactNode} from 'react';
import './style.css';
export const metadata: Metadata = {title:'ASSIGN · Scientific Workspace',description:'Local CPU research workspace'};
export default function Layout({children}:{children:ReactNode}) {
  return <html lang="zh-CN"><body>{children}</body></html>;
}
