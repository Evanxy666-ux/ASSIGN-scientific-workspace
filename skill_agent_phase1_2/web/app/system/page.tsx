import {PlatformWorkspace} from '@/components/platform-workspace';
import {ExpertNavigation} from '@/components/expert-navigation';
import {notFound} from 'next/navigation';
export const metadata={title:'System / Expert'};
export default function Page(){if(process.env.ASSIGN_WEB_MODE!=='platform')notFound();return <><ExpertNavigation/><PlatformWorkspace/></>;}
