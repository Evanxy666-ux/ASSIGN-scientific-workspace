import {ResearchWorkspace} from '@/components/research-workspace';
import {notFound} from 'next/navigation';
export const metadata={title:'ADMET & Developability'};
export default function Page(){if(process.env.ASSIGN_WEB_MODE!=='platform')notFound();return <ResearchWorkspace view="admet"/>;}
