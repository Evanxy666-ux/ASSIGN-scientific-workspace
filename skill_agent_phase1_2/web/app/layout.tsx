import type { Metadata } from 'next';
import { Shell } from '@/components/shell';
import {getSnapshot} from '@/lib/frozen-preview';
import { WorkspaceLanguage } from '@/components/workspace-language';
import './globals.css';
import './research.css';
import './selection.css';
export const metadata: Metadata={title:{default:process.env.ASSIGN_WEB_MODE === 'platform' ? 'ASSIGN · 本机研究工作台' : 'ASSIGN · historical-study 只读研究工作台',template:'%s · ASSIGN'},description:'可追溯研究、独立运行记录与科学资格；历史证据明确标识。',robots:{index:false,follow:false}};
export default function RootLayout({children}:{children:React.ReactNode}) {return <html lang="zh-CN"><body><WorkspaceLanguage><Shell hasFrozenSnapshot={Boolean(getSnapshot())}>{children}</Shell></WorkspaceLanguage></body></html>;}
