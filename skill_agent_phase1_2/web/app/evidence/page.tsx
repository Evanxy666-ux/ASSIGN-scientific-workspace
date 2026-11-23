import {PlatformWorkspace} from '@/components/platform-workspace';
import {getSnapshot} from '@/lib/frozen-preview';
import {FrozenPreviewEmpty} from '@/components/frozen-preview-empty';
import {PageHeader,Note} from '@/components/ui';
import {EvidenceTable} from '@/components/evidence-table';
export const metadata={title:'Evidence Table'};
export default function Page(){if(process.env.ASSIGN_WEB_MODE==='platform')return <PlatformWorkspace/>;const snapshot=getSnapshot();if(!snapshot)return <FrozenPreviewEmpty/>;return <><PageHeader title="Evidence Table" description="18 个候选的冻结证据。筛选只改变视图，不修改科学判定或 Current4。"/><Note>所有数值均为历史预测证据。缺失值明确显示为“未记录”；Tier 2 保留条件资格，未实验验证。</Note><EvidenceTable records={snapshot.records}/></>;}
