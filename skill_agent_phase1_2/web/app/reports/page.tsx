import {ResearchWorkspace} from '@/components/research-workspace';
import {getSnapshot} from '@/lib/frozen-preview';
import {FrozenPreviewEmpty} from '@/components/frozen-preview-empty';
import {PageHeader,Note} from '@/components/ui';
import {ReportViewer} from '@/components/report-viewer';
export const metadata={title:'报告中心'};
export default function Page(){if(process.env.ASSIGN_WEB_MODE==='platform')return <ResearchWorkspace view="reports"/>;const snapshot=getSnapshot();if(!snapshot)return <FrozenPreviewEmpty/>;return <><PageHeader title="报告中心" description="查看原始回放报告，下载与来源哈希一致的冻结证据。"/><Note>报告中的 predicted IC50 是模型估计，不是实验抑制活性。导出保持历史原文与术语，本页面不修改或重新解释 Current4。</Note><ReportViewer snapshot={snapshot}/></>;}
