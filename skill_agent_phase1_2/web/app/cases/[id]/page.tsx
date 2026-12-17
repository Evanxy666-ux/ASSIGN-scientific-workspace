import {CaseBrowser} from '@/components/local-science/case-browser';

export default async function CasePage({params}: {params: Promise<{id:string}>}) {
  const {id}=await params;
  return <CaseBrowser caseId={id}/>;
}
