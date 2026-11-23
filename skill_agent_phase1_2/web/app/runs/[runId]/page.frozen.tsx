import {getSnapshot} from '@/lib/frozen-preview';
import {ReplayDetail} from '@/components/replay-detail';
export const dynamicParams=false;
export function generateStaticParams(){const snapshot=getSnapshot();return snapshot?[{runId:snapshot.runId}]:[];}
export default ReplayDetail;
