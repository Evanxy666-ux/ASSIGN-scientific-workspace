import FrozenDashboard from '@/components/frozen-dashboard';
import { ResearchWorkspace } from '@/components/research-workspace';
export default function Page(){return process.env.ASSIGN_WEB_MODE === 'platform' ? <ResearchWorkspace/> : <FrozenDashboard/>;}
