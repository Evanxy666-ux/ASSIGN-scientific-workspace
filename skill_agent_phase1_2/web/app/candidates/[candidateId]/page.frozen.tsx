import {notFound} from 'next/navigation';
import {getSnapshot} from '@/lib/frozen-preview';
import {CandidateDetail} from '@/components/candidate-detail';
export const dynamicParams=false;
export function generateStaticParams(){return getSnapshot()?.records.map(r=>({candidateId:r.id})) ?? [];}
export default async function Page({params}:{params:Promise<{candidateId:string}>}){const {candidateId}=await params;const candidate=getSnapshot()?.records.find(record=>record.id===candidateId);if(!candidate)notFound();return <CandidateDetail candidate={candidate}/>;}
