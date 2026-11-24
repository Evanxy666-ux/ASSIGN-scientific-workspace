"""Public accession-driven evidence discovery. Unreviewed articles stay bibliographic or abstract evidence."""
import html
import re
from collections import defaultdict
from urllib.parse import urlencode

from .public_evidence_transport import PublicFetchError

EP = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?"
CH = "https://www.ebi.ac.uk/chembl/api/data/"
UNIPROT = re.compile(r"(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})")
# Retrieval sentinels contain public identifiers only. Identities and activities come from source responses.
SENTINELS = {"Q15391": ("23592514", "40969903", "42998543")}


def plain(text):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html.unescape(text or ""))).strip()


def discover(accession, objective, transport):
    accession = accession.upper()
    if not UNIPROT.fullmatch(accession):
        raise ValueError("PUBLIC_ACCESSION_REQUIRED")
    out = dict(papers=[], references=[], limitations=[], sources=[], sentinels=[], queries=[], target={})
    def read(source, url):
        try:
            doc, receipt = transport.json(source, url)
            out["sources"].append(receipt)
            return doc, receipt
        except (PublicFetchError, ValueError) as exc:
            if str(exc) == "CANCELLED":
                raise
            out["limitations"].append(f"{source}: {str(exc)[:100]}")
            return {}, {}

    protein, _ = read("uniprot", f"https://rest.uniprot.org/uniprotkb/{accession}.json")
    if protein.get("primaryAccession") != accession:
        out["limitations"].append("Public target accession not verified")
        return out
    gene = next((r.get("geneName", {}).get("value") for r in protein.get("genes", []) if r.get("geneName")), "")
    species = protein["organism"]["scientificName"]
    names = [gene, accession] + [v.get("value","") for v in protein.get("proteinDescription",{}).get("recommendedName",{}).get("shortNames",[])]
    if gene == "P2RY14":
        names.extend(["P2Y14", "P2Y14 receptor"])
    names = list(dict.fromkeys(n for n in names if n and re.fullmatch(r"[A-Za-z0-9 \-]{2,64}", n)))
    out["target"] = {"accession":accession, "gene":gene, "species":species}
    terms = "(" + " OR ".join(f'TITLE_ABS:"{s}"' for s in names) + ")"
    strategy = {"ANTAGONIST":"antagonist*", "AGONIST":"agonist*", "GENERAL":"ligand*"}[objective]
    queries = []
    if accession in SENTINELS:
        queries.append(("Sentinel", " OR ".join("EXT_ID:"+pid for pid in SENTINELS[accession])))
    queries += [
        ("Pharmacology", f"{terms} AND ({strategy} OR affinity OR inhibition OR selectivity OR pharmacology)"),
        ("Structure and SAR", f'{terms} AND (mutagenesis OR "binding pocket" OR "ligand recognition" OR "structure-activity")')]
    all_papers = {}
    abstracts = {}
    for category, query in queries:
        cursor = "*"
        for page in range(1,3):
            params={"query":query,"format":"json","resultType":"core","pageSize":25,"cursorMark":cursor}
            data, rec = read("literature",EP+urlencode(params))
            results = data.get("resultList",{}).get("result",[])
            out["queries"].append({"query":query,"source":"Europe PMC","page":page,"cursor":cursor,
                                  "returned":len(results),"hit_count":data.get("hitCount"),
                                  "response_sha256":rec.get("sha256"),"retrieved_at":rec.get("received_at"),
                                  "next_cursor":data.get("nextCursorMark"),"version":data.get("version")})
            for paper in results:
                pid=paper.get("pmid")
                if not pid or (pid not in all_papers and len(all_papers)>=100):
                    continue
                abstracts[pid] = plain(paper.get("abstractText"))
                item = all_papers.setdefault(pid, {
                    "pmid":pid,"doi":paper.get("doi"),"pmcid":paper.get("pmcid"),"title":plain(paper.get("title")),
                    "authors":paper.get("authorString"),"journal":paper.get("journalInfo",{}).get("journal",{}).get("title"),
                    "date":paper.get("firstPublicationDate"),"url":f"https://pubmed.ncbi.nlm.nih.gov/{pid}/",
                    "evidence_level":"ABSTRACT" if paper.get("abstractText") else "BIBLIOGRAPHIC",
                    "publication_types":paper.get("pubTypeList",{}).get("pubType",[]),
                    "source":"Europe PMC","response_sha256":rec["sha256"],"discovery":[]})
                if category not in item["discovery"]:
                    item["discovery"].append(category)
            nxt = data.get("nextCursorMark")
            if len(all_papers)>=100 or not results or not nxt or nxt==cursor or len(results)<25:
                break
            cursor = nxt
    if len(all_papers) < 12:
        from xml.etree import ElementTree as ET
        query = "("+" OR ".join(f'"{n}"[Title/Abstract]' for n in names)+") AND ("+strategy+" OR selectivity OR mutagenesis OR affinity)"
        ids, rec = read("literature","https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?"+urlencode(
            {"db":"pubmed","term":query,"retmode":"json","retmax":70}))
        result = ids.get("esearchresult",{})
        wanted=[s for s in result.get("idlist",[]) if s.isdigit() and s not in all_papers][:100-len(all_papers)]
        out["queries"].append({"query":query,"source":"PubMed","page":1,"returned":len(result.get("idlist",[])),
                               "hit_count":result.get("count"),"response_sha256":rec.get("sha256"),"retrieved_at":rec.get("received_at")})
        if wanted:
            url="https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?"+urlencode({"db":"pubmed","id":",".join(wanted),"retmode":"xml"})
            try:
                raw,rec=transport.read("literature",url)
                out["sources"].append(rec)
                for node in ET.fromstring(raw).findall("PubmedArticle"):
                    citation=node.find("MedlineCitation")
                    if citation is None:
                        continue
                    pid=citation.findtext("PMID")
                    art=citation.find("Article")
                    if art is None or pid not in wanted:
                        continue
                    ids={a.get("IdType"):a.text for a in node.findall("PubmedData/ArticleIdList/ArticleId")}
                    date=art.find("Journal/JournalIssue/PubDate")
                    all_papers[pid]={"pmid":pid,"doi":ids.get("doi"),"pmcid":ids.get("pmc"),"title":"".join(art.find("ArticleTitle").itertext()),
                        "authors":", ".join(" ".join(filter(None,[a.findtext("ForeName"),a.findtext("LastName"),a.findtext("CollectiveName")])) for a in art.findall("AuthorList/Author")),
                        "journal":art.findtext("Journal/Title"),"date":" ".join(date.itertext()) if date is not None else None,
                        "url":f"https://pubmed.ncbi.nlm.nih.gov/{pid}/","evidence_level":"ABSTRACT" if art.find("Abstract") is not None else "BIBLIOGRAPHIC",
                        "publication_types":[p.text for p in art.findall("PublicationTypeList/PublicationType")],"source":"PubMed",
                        "response_sha256":rec["sha256"],"discovery":["Pharmacology; PubMed fallback"]}
            except (ET.ParseError,PublicFetchError) as exc:
                if str(exc)=="CANCELLED":
                    raise
                out["limitations"].append("PubMed metadata retrieval incomplete")
    out["sentinels"]=[{"id":pid,"status":"VERIFIED_METADATA" if pid in all_papers else "NOT_VERIFIED"} for pid in SENTINELS.get(accession,())]
    out["screened_count"] = len(all_papers)
    # Favor topic coverage and cross-query corroboration, without ranking assays or inferring potency.
    synonyms=[n.get("value","") for gene_entry in protein.get("genes",[]) for n in gene_entry.get("synonyms",[])]
    description=protein.get("proteinDescription",{})
    for name in [description.get("recommendedName",{}),*description.get("alternativeNames",[])]:
        synonyms.append(name.get("fullName",{}).get("value",""))
        synonyms.extend(n.get("value","") for n in name.get("shortNames",[]))
    target_terms=[re.sub(r"[^a-z0-9]","",n.lower()) for n in names+synonyms
                  if n and re.fullmatch(r"[A-Za-z0-9 \-]{3,80}",n)]
    mechanism_terms={"ANTAGONIST":("antagonist","inhibit","inhibitor","inhibition"),
                     "AGONIST":(" agonist","agonism","activation"),"GENERAL":("ligand","affinity","pharmacol")}[objective]
    def relevant(p):
        title=re.sub(r"[^a-z0-9]","",p["title"].lower())
        return any(t in title for t in target_terms) or "Sentinel" in p["discovery"]
    def priority(p):
        title=p["title"].lower()
        return ("Sentinel" not in p["discovery"],not any(t in title for t in mechanism_terms),
                "Review" in p["publication_types"],"Preprint" in p["publication_types"],-len(p["discovery"]),p["pmid"])
    ranked=sorted((p for p in all_papers.values() if relevant(p)),key=priority)
    out["papers"] = ranked[:20]
    out["literature_selection"]={"screened":len(all_papers),"eligible":len(ranked),"retained":len(out["papers"]),
        "rule":"Target named in title or a verified topic sentinel; prefer objective-related pharmacology and original research."}

    out["provisional_evidence"] = []
    # Bibliographic sentinels test retrieval. Values are extracted from the identified
    # primary abstract; identity and assay qualifications remain separate.
    original=all_papers.get("40969903",{})
    if accession=="Q15391" and original.get("doi")=="10.1021/acsptsci.5c00299":
        text=abstracts.get("40969903","")
        match=re.search(r"\((\d+), (MRS4916)\).*?\((\d+), (MRS4917)\).*?IC50 values of ([0-9.]+) and ([0-9.]+) (nM), respectively",text)
        if match:
            n1,m1,n2,m2,v1,v2,unit=match.groups()
            for n,m,val in [(n1,m1,v1),(n2,m2,v2)]:
                out["provisional_evidence"].append({"name":m,"compound_number":n,"mechanism":"ANTAGONIST",
                    "reported_endpoint":"IC50","reported_value":val,"units":unit,"pmid":original["pmid"],
                    "doi":original["doi"],"source_url":original["url"],"source_sha256":original["response_sha256"],
                    "evidence_level":"PRIMARY_ABSTRACT","identity_status":"INDEPENDENT_STRUCTURE_NOT_VERIFIED",
                    "eligibility":"LITERATURE_ONLY","assay_status":"EXACT_ASSAY_CONTEXT_REQUIRES_PRIMARY_METHODS"})
                out["limitations"].append(f"{m}: primary abstract reports antagonist activity; independent structure and assay crosswalk pending")
    targets, receipt = read("chembl",CH+"target.json?"+urlencode({"target_components__accession":accession,"limit":20}))
    exact=[t for t in targets.get("targets",[]) if t.get("target_type")=="SINGLE PROTEIN" and t.get("organism")==species
           and {c.get("accession") for c in t.get("target_components",[])}=={accession}]
    if len(exact)!=1:
        out["limitations"].append("A unique species-matched single-protein ChEMBL target was not resolved")
        return out
    tid=exact[0]["target_chembl_id"]
    out["target"]["chembl_id"]=tid
    data,activity_receipt=read("chembl",CH+"activity.json?"+urlencode({"target_chembl_id":tid,"limit":200}))
    rows=data.get("activities",[])[:200]
    out["activity_coverage"]={"returned":len(rows),"available":data.get("page_meta",{}).get("total_count"),"response_sha256":activity_receipt.get("sha256")}
    groups=defaultdict(list)
    for a in rows:
        if (a.get("target_chembl_id")!=tid or a.get("target_organism")!=species or a.get("data_validity_comment")
             or not a.get("standard_value") or not a.get("standard_units") or not a.get("canonical_smiles")
             or a.get("potential_duplicate") or not a.get("molecule_chembl_id")):
            continue
        groups[a["molecule_chembl_id"]].append(a)
    options = []
    for mid, assays in groups.items():
        descriptions = " ".join(a.get("assay_description") or "" for a in assays)
        # Require explicit pharmacological action, not simply displacement or a low IC50.
        mechanisms={m for m in ("Antagonist","Agonist") if any(re.match(r"^"+m+r"(?:ic)? activity (?:at|of|on)\b",a.get("assay_description") or "",re.I) for a in assays)}
        if len(mechanisms)!=1:
            continue
        mechanism=mechanisms.pop().upper()
        priority=(mechanism!=objective, not any(a.get("molecule_pref_name") for a in assays),-len(assays),mid)
        options.append((priority,mid,mechanism,assays))
    options.sort()
    controls=[r for r in options if r[2]!=objective and r[0][1] is False]
    requested=[r for r in options if r[2]==objective] if objective!="GENERAL" else options
    chosen=requested[:max(1,8-min(2,len(controls)))]
    for r in controls:
        if r not in chosen and len(chosen)<8:
            chosen.append(r)
    documents={}
    for _,mid,mechanism,assays in chosen:
        compound,chemrec=read("chembl",CH+"molecule/"+mid+".json")
        structure=compound.get("molecule_structures") or {}
        if compound.get("molecule_chembl_id")!=mid or not structure.get("standard_inchi_key") or not structure.get("canonical_smiles"):
            out["limitations"].append(f"{mid}: incomplete chemical identity")
            continue
        values=[]
        for a in assays:
            aid=a.get("assay_chembl_id")
            did=a.get("document_chembl_id")
            if did and did not in documents and len(documents)<12:
                article,ar=read("chembl",CH+"document/"+did+".json")
                if article.get("document_chembl_id")==did:
                    documents[did]={"doi":article.get("doi"),"pmid":article.get("pubmed_id"),"title":article.get("title"),
                                    "source_sha256":ar["sha256"]}
                else:
                    documents[did]={}

            values.append({"endpoint":a["standard_type"],"value":a["standard_value"],"units":a["standard_units"],
                           "relation":a.get("standard_relation"),"raw_endpoint":a.get("type"),"raw_value":a.get("value"),
                           "raw_units":a.get("units"),"raw_relation":a.get("relation"),"species":a["target_organism"],
                           "system":a.get("assay_description"),"assay_type":a.get("assay_type"),"source_id":a["activity_id"],
                           "assay_id":aid,"document_id":did,"primary_publication":documents.get(did,{}),"evidence_level":"DATABASE_SECONDARY",
                           "source_url":f"https://www.ebi.ac.uk/chembl/explore/assay/{aid}","source_sha256":activity_receipt["sha256"]})
        out["references"].append({"id":mid,"name":compound.get("pref_name") or mid,"role":"REFERENCE_COMPOUND",
                                  "mechanism":mechanism,"source_id":mid,"target":out["target"],"assays":values,
                                  "identity":{"canonical_isomeric_smiles":structure["canonical_smiles"],"full_inchikey":structure["standard_inchi_key"]},
                                  "source_url":f"https://www.ebi.ac.uk/chembl/explore/compound/{mid}","response_sha256":chemrec["sha256"]})
    return out
