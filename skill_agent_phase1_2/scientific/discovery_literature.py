"""Accession-anchored publication retrieval. Source annotations are not expert review."""
import html
import re
import unicodedata
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

EP = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?"
NCBI = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
TERMS = {"ANTAGONIST": "antagonist", "INVERSE_AGONIST": "inverse agonist", "AGONIST": "agonist",
         "PARTIAL_AGONIST": "partial agonist", "ENZYME_INHIBITION": "inhibitor", "GENERAL": "ligand"}
OBJECTIVE_ALIASES = {"ANTAGONIST_INVERSE_AGONIST": ("ANTAGONIST", "INVERSE_AGONIST"),
                     "ENZYME_INHIBITION_SELECTIVITY": ("ENZYME_INHIBITION",),
                     "INHIBITOR": ("ENZYME_INHIBITION",), "INHIBITION": ("ENZYME_INHIBITION",)}


def objectives(value):
    if isinstance(value, str):
        value = [value]
    result = []
    for term in value:
        for name in OBJECTIVE_ALIASES.get(term, (term,)):
            if name not in TERMS:
                raise ValueError("UNKNOWN_DISCOVERY_OBJECTIVE")
            if name not in result:
                result.append(name)
    if not result:
        raise ValueError("DISCOVERY_OBJECTIVE_REQUIRED")
    return result


def plain(value):
    return re.sub(r"\s+", " ", re.sub("<[^>]+>", "", html.unescape(value or ""))).strip()


def names_of(protein):
    genes = protein.get("genes") or []
    desc = protein.get("proteinDescription") or {}
    candidates = [g.get("geneName", {}).get("value", "") for g in genes]
    for entry in [desc.get("recommendedName", {}), *desc.get("alternativeNames", [])]:
        candidates.append((entry.get("fullName") or {}).get("value", ""))
        candidates.extend(s.get("value", "") for s in entry.get("shortNames", []))
    for g in genes:
        candidates.extend(s.get("value", "") for s in g.get("synonyms", []))
    candidates.append(protein["primaryAccession"])
    names = []
    for entry in candidates:
        name = unicodedata.normalize("NFKC", entry).strip()
        if re.fullmatch(r"[\w α-ωΑ-Ω()/-]{2,90}", name) and name not in names:
            names.append(name)
    return names[:12]


def objective_query(wanted):
    # Search titles/abstracts using normalized terms, never user-supplied private prose.
    variants = {"ANTAGONIST": "antagonist*", "INVERSE_AGONIST": '"inverse agonist" OR "inverse agonism"',
                "AGONIST": "agonist*", "PARTIAL_AGONIST": '"partial agonist" OR "partial agonism"',
                "ENZYME_INHIBITION": "inhibitor* OR inhibition", "GENERAL": "ligand* OR binding"}
    return " OR ".join(variants[k] for k in wanted)


def classify(paper, abstract, names, wanted):
    title = paper["title"].casefold()
    text = title + " " + abstract.casefold()
    names = [n.casefold() for n in names]
    tags = []
    matches = {"ANTAGONIST":r"\bantagoni", "INVERSE_AGONIST":r"\binverse agoni",
               "AGONIST":r"(?<!inverse )(?<!partial )\bagonis", "PARTIAL_AGONIST":r"\bpartial agoni",
               "ENZYME_INHIBITION":r"\binhibit", "GENERAL":r"\b(?:ligand|bind|affinity)"}
    directions = [k for k in matches if re.search(matches[k], text)]
    title_direction = any(re.search(matches[k], title) for k in wanted)
    measurement = bool(re.search(r"\b(?:ic\s?50|ec\s?50|p?ki|k[db]|pa2|nmol|µm|nm)\b|half.maximal", text))
    if directions:
        tags.append("PHARMACOLOGY")
    for tag, regex in (("SAR",r"structure.activity|bioisoster|medicinal chemistry|derivatives|analogues"),
                       ("BINDING_ASSAY",r"radioligand|binding assay|binding affinity|displacement"),
                       ("FUNCTIONAL_ASSAY",r"functional assay|enzyme assay|catalytic activity|cyclic amp|camp accumulation"),
                       ("STRUCTURE",r"cryo.em|crystal structure|structural basis"),
                       ("SELECTIVITY",r"selectiv"), ("BACKGROUND",r"polymorphism|haplotype|disease association|gene expression")):
        if re.search(regex, text):
            tags.append(tag)
    review = any("review" in str(t).lower() or "preprint" in str(t).lower() for t in paper["publication_types"])
    direct = bool(set(wanted) & set(directions))
    title_target = any(n in title for n in names)
    background_only = "BACKGROUND" in tags and not title_direction
    paper.update(categories=tags or ["BACKGROUND"], mechanism_mentions=directions,
                 ranking_evidence={"objective_mention":direct, "objective_in_title":title_direction,
                                   "target_in_title":title_target, "quantitative_assay_language":measurement,
                                   "review_or_preprint":review, "abstract_available":bool(abstract)})
    return (not direct, background_only, review, not title_direction, not title_target,
            not measurement, "SAR" not in tags, paper.get("pmid") or paper.get("doi") or "")


def retrieve(out, names, wanted, read, read_raw):
    terms = "(" + " OR ".join(f'TITLE_ABS:"{name}"' for name in names[:8]) + ")"
    objective = "(" + objective_query(wanted) + ")"
    queries = [("Direct pharmacology", f"{terms} AND {objective} AND (binding OR assay OR potency OR activity)"),
               ("Medicinal chemistry / SAR", f'{terms} AND {objective} AND ("structure-activity" OR synthesis OR derivatives)'),
               ("Mechanism and selectivity", f"{terms} AND {objective} AND (selectivity OR mechanism OR efficacy)"),
               ("Structural evidence", f'{terms} AND (crystal OR "cryo-EM") AND ligand'),
               ("Background", f"{terms} AND (polymorphism OR disease)")]
    papers, identifiers = {}, {}

    def admit(item, abstract, query_name):
        aliases = [a for a in (("pmid:" + item["pmid"]) if item.get("pmid") else None,
                               ("doi:" + str(item["doi"]).lower().removeprefix("https://doi.org/")) if item.get("doi") else None) if a]
        if not aliases:
            return
        key = next((identifiers[a] for a in aliases if a in identifiers), aliases[0])
        if key not in papers:
            if len(papers) >= 200:
                return
            papers[key] = (item, abstract)
        previous, old_abstract = papers[key]
        if not old_abstract and abstract:
            papers[key] = (previous, abstract)
        previous.setdefault("discovery", [])
        if query_name not in previous["discovery"]:
            previous["discovery"].append(query_name)
        for alias in aliases:
            identifiers[alias] = key

    for name, query in queries:
        cursor = "*"
        for page in range(1, 2 if name == "Background" else 3):
            params = {"query":query,"format":"json","resultType":"core","pageSize":20,"cursorMark":cursor}
            result, receipt = read("europepmc", EP + urlencode(params))
            records = result.get("resultList", {}).get("result", [])
            next_cursor = result.get("nextCursorMark")
            out["queries"].append({"query":query,"source":"Europe PMC","category":name,"page":page,
                                   "cursor":cursor,"next_cursor":next_cursor,"returned":len(records),
                                   "hit_count":result.get("hitCount"), "response_sha256":receipt.get("sha256"),
                                   "retrieved_at":receipt.get("received_at"),"version":result.get("version")})
            for p in records:
                pid, doi = p.get("pmid"), p.get("doi")
                abstract = plain(p.get("abstractText"))
                item = {"pmid":pid,"doi":doi,"pmcid":p.get("pmcid"),"title":plain(p.get("title")),
                        "authors":p.get("authorString"),"date":p.get("firstPublicationDate"),
                        "journal":p.get("journalInfo",{}).get("journal",{}).get("title"),
                        "url":f"https://pubmed.ncbi.nlm.nih.gov/{pid}/" if pid else "https://doi.org/"+str(doi),
                        "evidence_level":"ABSTRACT" if abstract else "BIBLIOGRAPHIC",
                        "publication_types":p.get("pubTypeList",{}).get("pubType",[]),
                        "source":"Europe PMC","response_sha256":receipt.get("sha256")}
                admit(item, abstract, name)
            if len(records)<20 or not next_cursor or next_cursor==cursor or len(papers)>=200:
                break
            cursor = next_cursor

    target = "(" + " OR ".join(f'"{n}"[Title/Abstract]' for n in names[:6]) + ")"
    query = f"{target} AND {objective} AND (potency OR assay OR affinity OR selectivity)"
    data, rec = read("pubmed", NCBI+"esearch.fcgi?"+urlencode(
        {"db":"pubmed","term":query,"sort":"relevance","retmode":"json","retmax":25}))
    result = data.get("esearchresult", {})
    ids = [pid for pid in result.get("idlist",[]) if str(pid).isdigit()][:25]
    out["queries"].append({"source":"PubMed","category":"Direct pharmacology","query":query,"page":1,
                           "returned":len(ids),"hit_count":result.get("count"),"response_sha256":rec.get("sha256"),
                           "retrieved_at":rec.get("received_at")})
    missing = [pid for pid in ids if "pmid:"+pid not in identifiers]
    if missing and len(papers)<200:
        raw, rec = read_raw("pubmed", NCBI+"efetch.fcgi?"+urlencode({"db":"pubmed","id":",".join(missing),"retmode":"xml"}))
        if raw:
            try:
                root = ET.fromstring(raw)
            except ET.ParseError:
                out["limitations"].append("PubMed: INVALID_XML")
            else:
                for node in root.findall("PubmedArticle"):
                    pid = node.findtext("MedlineCitation/PMID")
                    article = node.find("MedlineCitation/Article")
                    if pid not in missing or article is None or article.find("ArticleTitle") is None:
                        continue
                    abstract = " ".join(t for para in article.findall("Abstract/AbstractText") for t in para.itertext())
                    ids_by_type = {p.get("IdType"):p.text for p in node.findall("PubmedData/ArticleIdList/ArticleId")}
                    date = article.find("Journal/JournalIssue/PubDate")
                    admit({"pmid":pid,"doi":ids_by_type.get("doi"),"pmcid":ids_by_type.get("pmc"),
                           "title":"".join(article.find("ArticleTitle").itertext()),"authors":", ".join(
                            " ".join(filter(None,[a.findtext("ForeName"),a.findtext("LastName"),a.findtext("CollectiveName")]))
                            for a in article.findall("AuthorList/Author")),"journal":article.findtext("Journal/Title"),
                           "date":" ".join(date.itertext()) if date is not None else None,
                           "url":f"https://pubmed.ncbi.nlm.nih.gov/{pid}/","source":"PubMed",
                           "publication_types":[p.text for p in article.findall("PublicationTypeList/PublicationType")],
                           "evidence_level":"ABSTRACT" if abstract else "BIBLIOGRAPHIC","response_sha256":rec.get("sha256")},
                          abstract,"PubMed direct")
    ranked = sorted(papers.values(), key=lambda pair: classify(pair[0], pair[1], names, wanted))
    out["paper_inventory"] = [p for p,_ in ranked]
    out["papers"] = out["paper_inventory"][:30]
    out["screened_count"] = len(papers)
    out["literature_selection"] = {"screened":len(papers),"retained":len(out["papers"]),
                                  "rule":"PUBLICATIONS_TARGET_OBJECTIVE_V2","coverage":"BOUNDED_SEARCH"}
