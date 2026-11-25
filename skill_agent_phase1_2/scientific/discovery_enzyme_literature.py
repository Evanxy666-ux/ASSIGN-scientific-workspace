"""Additional bounded PubMed branches for enzyme inhibition and isoform selectivity."""
import re
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

from . import discovery_literature as v5

METHOD = "ENZYME_EXPERIMENTAL_PUBMED_BRANCHES_V1"


def queries(target):
    descriptors = [k for k in v5.query_names(target["aliases"])
                   if " " in k and len(k.split()) >= 2]
    descriptors = list(dict.fromkeys([target["name"], *descriptors]))
    names = [n for n in descriptors if n in target["aliases"]][:7] or v5.query_names(target["aliases"])[:5]

    def union(terms, field):
        return "(" + " OR ".join(f'"{x}"[{field}]' for x in dict.fromkeys(terms)) + ")"

    anchor = union(names, "Title/Abstract")
    # UniProt short form and subtype have to agree. A bare chemical symbol with
    # a charge-like number is never an independent target anchor.
    short = [n for n in target["aliases"] if re.fullmatch(r"[A-Z]{2,5}[ -]+[IVX]{1,5}",n)]
    family = [re.sub(r"\s+(?:[IVX]+|\d+)$","",n) for n in names
              if re.search(r"\s+(?:[IVX]+|\d+)$",n)]
    if short and family:
        guarded = [re.sub(r"[ -]+"," ",n) for n in short]
        if target["species"]=="Homo sapiens":
            guarded += ["h"+n for n in guarded]
        anchor = "(" + anchor + " OR (" + union(guarded,"Title/Abstract")+" AND "+union(family,"Title/Abstract")+"))"
    organism = ('(human[Title/Abstract] OR Humans[MeSH Terms])' if target["species"]=="Homo sapiens"
                else union([target["species"]],"Title/Abstract"))
    common = anchor + " AND " + organism
    exclusion = " NOT (Review[Publication Type] OR Meta-Analysis[Publication Type])"
    directions = union(["inhibition","inhibitory","inhibitor","inhibitors"],"Title")
    measurement = union(["inhibition constant","inhibition constants","Ki","IC50","in vitro",
                         "enzyme kinetics","inhibitory activity","inhibitory activities"],"Title/Abstract")
    primary = common+" AND "+directions+" AND "+measurement+exclusion
    series = union(["synthesis","structure-activity","inhibitors","inhibition"],"Title")
    selectivity = union(["isoforms","isoenzymes","selective","selectivity"],"Title/Abstract")
    secondary = common+" AND "+series+" AND "+selectivity+" AND "+measurement+exclusion
    return [("Enzyme inhibition measurements",primary),("Inhibitor series and isoform selectivity",secondary)]


def articles(raw):
    root = ET.fromstring(raw)
    for node in root.findall("PubmedArticle"):
        pid = node.findtext("MedlineCitation/PMID")
        a = node.find("MedlineCitation/Article")
        if not pid or a is None or a.find("ArticleTitle") is None:
            continue
        ids = {e.get("IdType"):e.text for e in node.findall("PubmedData/ArticleIdList/ArticleId")}
        date = a.find("Journal/JournalIssue/PubDate")
        text = " ".join("".join(el.itertext()) for el in a.findall("Abstract/AbstractText"))
        paper = {"pmid":pid,"doi":ids.get("doi"),"pmcid":ids.get("pmc"),"title":"".join(a.find("ArticleTitle").itertext()),
                 "authors":", ".join(" ".join(filter(None,[au.findtext("ForeName"),au.findtext("LastName"),
                    au.findtext("CollectiveName")])) for au in a.findall("AuthorList/Author")),
                 "journal":a.findtext("Journal/Title"),"date":" ".join(date.itertext()) if date is not None else None,
                 "url":f"https://pubmed.ncbi.nlm.nih.gov/{pid}/","source":"PubMed",
                 "publication_types":[el.text for el in a.findall("PublicationTypeList/PublicationType") if el.text],
                 "evidence_level":"ABSTRACT" if text else "BIBLIOGRAPHIC"}
        yield paper, text


def retrieve(out, names, wanted, read, read_raw):
    target = out["target"]
    extra, texts = {}, {}
    for label, query in queries(target):
        data, rec = read("pubmed",v5.NCBI+"esearch.fcgi?"+urlencode(
            {"db":"pubmed","term":query,"sort":"relevance","retmode":"json","retmax":40}))
        result = data.get("esearchresult",{})
        ids = [str(pid) for pid in result.get("idlist",[]) if str(pid).isdigit()][:40]
        log = {"source":"PubMed","category":label,"query":query,"page":1,"returned":len(ids),
               "hit_count":result.get("count"),"response_sha256":rec.get("sha256"),
               "retrieved_at":rec.get("received_at"),"coverage_limit":40}
        out["queries"].append(log)
        for pid in ids:
            if pid in extra and label not in extra[pid]["discovery"]:
                extra[pid]["discovery"].append(label)
        missing = [pid for pid in ids if pid not in extra]
        if not missing:
            continue
        raw, stamp = read_raw("pubmed",v5.NCBI+"efetch.fcgi?"+urlencode(
            {"db":"pubmed","id":",".join(missing),"retmode":"xml"}))
        if not raw:
            continue
        try:
            records = list(articles(raw))
        except ET.ParseError:
            out["limitations"].append("PubMed: INVALID_XML")
            continue
        log["fetch_sha256"]=stamp.get("sha256")
        log["articles_verified"]=0
        for paper,text in records:
            pid=paper["pmid"]
            if pid not in missing:
                continue
            log["articles_verified"]+=1
            paper.update(response_sha256=stamp["sha256"],discovery=[label],
                abstract_access={"status":"SOURCE_LINK" if text else "NOT_AVAILABLE","source_url":paper["url"]},
                text_sources=[{"source":"PubMed","response_sha256":stamp["sha256"],"pmid":pid,"doi":paper["doi"],
                               "title_field":"ArticleTitle","abstract_field":"Abstract/AbstractText" if text else None}])
            extra[pid]=paper
            texts[(stamp["sha256"],pid)]=text

    # Preserve ordinary cross-database coverage. Capture only working abstract text
    # for the same unchanged V5 classifier. Publication of full text is never implied.
    def source_json(source,url):
        data,receipt=read(source,url)
        if source=="europepmc":
            for row in data.get("resultList",{}).get("result",[]):
                texts[(receipt.get("sha256"),row.get("pmid") or row.get("doi"))]=v5.plain(row.get("abstractText"))
        return data,receipt
    def source_raw(source,url):
        raw,stamp=read_raw(source,url)
        if raw and source=="pubmed":
            try:
                for paper,abstract in articles(raw):
                    texts[(stamp.get("sha256"),paper["pmid"])]=abstract
            except ET.ParseError:
                pass  # V5 handles this same source error and records its limitation.
        return raw,stamp
    v5.retrieve(out,names,wanted,source_json,source_raw)
    index={}; count={}
    for row in list(extra.values())+out["paper_inventory"]:
        keys=[(field,str(row[field]).lower()) for field in ("pmid","doi") if row.get(field)]
        if not keys: continue
        key=next((index[k] for k in keys if k in index),keys[0])
        if key not in count:
            if len(count)>=200:continue
            count[key]=row
        else:
            original=count[key]
            for field in ("discovery","text_sources"):
                for entry in row.get(field,[]):
                    if entry not in original[field]:original[field].append(entry)
            if row.get("abstract") and not original.get("abstract"):
                original.update(abstract=row["abstract"],abstract_access=row["abstract_access"])
        for k in keys:index[k]=key
    def rank(row):
        abstracts=[texts.get((src.get("response_sha256"),src.get("pmid") or src.get("doi")),"")
                   for src in row["text_sources"]]
        abstract=next((a for a in abstracts if a),row.get("abstract") or "")
        if abstract:row["evidence_level"]="ABSTRACT"
        return v5.classify(row,abstract,v5.target_variants(names,target["species"]),wanted,target["species"])
    ranked=sorted(count.values(),key=rank)
    eligible=[r for r in ranked if r["ranking_evidence"]["target_qualified"]]
    out["paper_inventory"],out["papers"],out["screened_count"]=ranked,eligible[:30],len(ranked)
    out["literature_selection"].update(screened=len(ranked),retained=len(out["papers"]),eligible=len(eligible),
             target_not_verified_in_text=len(ranked)-len(eligible),retrieval_method=METHOD)
