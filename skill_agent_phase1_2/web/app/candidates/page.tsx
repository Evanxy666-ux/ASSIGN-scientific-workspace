import {getSnapshot} from '@/lib/frozen-preview';
import {FrozenPreviewEmpty} from '@/components/frozen-preview-empty';
import {PageHeader} from '@/components/ui';
import {EvidenceTable} from '@/components/evidence-table';
import {CandidatePage} from '@/components/candidate-prioritization';
export const metadata={title:'分子详情'};
export default function Page(){if(process.env.ASSIGN_WEB_MODE==='platform')return <CandidatePage/>;const snapshot=getSnapshot();if(!snapshot)return <FrozenPreviewEmpty/>;return <><PageHeader title="分子证据目录" description="选择分子，检查身份、历史 D2 Seed、结构接触和开发性注释。"/><EvidenceTable records={snapshot.records}/></>;}
