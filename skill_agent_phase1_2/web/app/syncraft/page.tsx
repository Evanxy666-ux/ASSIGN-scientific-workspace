import { PlatformWorkspace } from '@/components/platform-workspace';
import {SynCraftPortfolioPage} from '@/components/syncraft-portfolio';
export default function Page(){return process.env.ASSIGN_WEB_MODE==='platform'?<SynCraftPortfolioPage/>:<PlatformWorkspace view='syncraft'/>;}
