import Link from '@/components/static-link';
import { nodeLabel, utcLabel } from '@/lib/api';
import type { WorkflowNode } from '@/lib/api';
import { Icon } from './icons';
export function WorkflowMonitor({nodes,compact=false}:{nodes:WorkflowNode[];compact?:boolean}) {
  return <ol className={compact?'workflow compact':'workflow'} aria-label="冻结回放的六节点历史执行记录">{nodes.map((node,i)=>{const duration=(Date.parse(node.endedUtc)-Date.parse(node.startedUtc))/1000;return <li key={node.id}><Link href={`/workflow/#${node.id}`} className="workflow-node"><span className="node-icon"><Icon name="check" size={18}/></span><div><small>0{i+1}</small><h3>{nodeLabel(node.id)}</h3><p>{node.status==='COMPLETE'?'历史已完成':node.status}</p>{!compact?<><time>{utcLabel(node.endedUtc)}</time><span className="node-duration">节点记录间隔 {duration.toFixed(2)} s</span></>:null}</div></Link></li>;})}</ol>;
}
