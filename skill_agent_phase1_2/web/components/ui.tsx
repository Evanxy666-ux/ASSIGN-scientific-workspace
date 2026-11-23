import Link from '@/components/static-link';
import { Icon } from './icons';
import { gateLabel } from '@/lib/api';
export function PageHeader({title,description,action}:{title:string;description:string;action?:React.ReactNode}) {return <div className="page-header"><div><h1>{title}</h1><p>{description}</p></div>{action}</div>;}
export function LinkButton({href,children,primary=false}:{href:string;children:React.ReactNode;primary?:boolean}) {return <Link href={href} className={'button '+(primary?'primary':'')}>{children}<Icon name="arrow" size={16}/></Link>;}
export function Gate({value}:{value:string}) {return <span className={'badge '+(value==='PASS'?'success':value==='BOUNDARY_PASS'?'boundary':'neutral')}>{gateLabel(value)}</span>;}
export function SectionTitle({title,description,action}:{title:string;description?:string;action?:React.ReactNode}) {return <div className="section-title"><div><h2>{title}</h2>{description?<p>{description}</p>:null}</div>{action}</div>;}
export function Note({children,tone='info'}:{children:React.ReactNode;tone?:'info'|'warning'}) {return <div className={'note '+tone}><Icon name="info" size={19}/><div>{children}</div></div>;}
export function Hash({value}:{value:string}) {return <code className="hash" title={value}>{value}</code>;}
export function Empty({title,description}:{title:string;description:string}) {return <div className="empty"><Icon name="search" size={30}/><h3>{title}</h3><p>{description}</p></div>;}
