import { PlatformWorkspace } from '@/components/platform-workspace';
import {ResearchWorkspace} from '@/components/research-workspace';
export default function Page(){return process.env.ASSIGN_WEB_MODE==='platform'?<ResearchWorkspace view="literature"/>:<PlatformWorkspace view='literature'/>;}
