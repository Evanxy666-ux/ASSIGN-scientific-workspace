'use client';
export type Budget={ceiling_micro_cny:number;seeded_historical_micro_cny:number;assistant_settled_micro_cny:number;syncraft_settled_micro_cny:number;unsettled_micro_cny:number;remaining_micro_cny:number};
export const yuan=(n:number)=>'¥'+(n/1_000_000).toFixed(6).replace(/(\.\d{2})0+$/,'$1');
export function BudgetLine({budget,en=false}:{budget:Budget;en?:boolean}){
 const fields:[string,number][]=[[en?'Project limit':'项目上限',budget.ceiling_micro_cny],[en?'Assistant settled':'研究助手已结',budget.assistant_settled_micro_cny],[en?'SynCraft settled':'SynCraft 已结',budget.syncraft_settled_micro_cny],[en?'Unsettled holds':'未结与封存预留',budget.unsettled_micro_cny],[en?'Available':'剩余可用',budget.remaining_micro_cny]];
 return <><p><small>{en?'Opening assistant ledger, including historical holds':'研究助手历史基线（含历史封存预留）'} · {yuan(budget.seeded_historical_micro_cny)}</small></p><dl className="assistant-budget">{fields.map(([label,value])=><div key={label}><dt>{label}</dt><dd>{yuan(value)}</dd></div>)}</dl></>;
}
