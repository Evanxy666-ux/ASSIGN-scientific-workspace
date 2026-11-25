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


def query_names(names):
    """Short symbols and element/charge-like aliases are unsafe standalone anchors.

    UniProt's descriptive names and accession come from the official response. Short
    aliases remain in the target record; omitting them from an OR clause protects
    against search engines stripping punctuation, parentheses and charges.
    """
    safe = []
    for name in names:
        folded = unicodedata.normalize("NFKC", name)
        compact = re.sub(r"[\s\-/()]", "", folded)
        if len(compact) < 5:
            continue
        if re.fullmatch(r"[A-Za-z]{1,2}[\d\s]+[+-]?", folded):
            continue
        safe.append(name)
    return safe


def phrases_in(text, names):
    def fold(value):
        value = unicodedata.normalize("NFKC", value).casefold()
        for symbol, word in (("α","alpha"), ("β","beta"), ("γ","gamma"), ("δ","delta")):
            value = value.replace(symbol, word)
        # Match "beta2", "beta-2" and "beta 2" identically while preserving word
        # boundaries and the original text in the source receipt.
        value = re.sub(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])", " ", value)
        return " ".join(re.findall(r"[^\W_]+", value))
    normalized = " " + fold(text) + " "
    return [name for name in names if " " + fold(name) + " " in normalized]


def objective_query(wanted):
    # Search titles/abstracts using normalized terms, never user-supplied private prose.
    variants = {"ANTAGONIST": "antagonist*", "INVERSE_AGONIST": '"inverse agonist" OR "inverse agonism"',
                "AGONIST": "agonist*", "PARTIAL_AGONIST": '"partial agonist" OR "partial agonism"',
                "ENZYME_INHIBITION": "inhibitor* OR inhibition", "GENERAL": "ligand* OR binding"}
    return " OR ".join(variants[k] for k in wanted)


_TARGET_ASSAY = re.compile(
    r"\b(?:radioligand|ligand binding|binding (?:assays?|experiments?|affinit(?:y|ies)|kinetics?)|"
    r"competition (?:binding|assay)|functional assays?|enzyme assays?|catalytic (?:activity|rate)|"
    r"enzyme kinetics|substrate turnover|surface plasmon resonance|isothermal titration calorimetry|"
    r"concentration.response|dose.response|camp accumulation|beta.arrestin recruitment|"
    r"ic\s*50|ec\s*50|p?k[ibd])\b", re.I)
_EXPERIMENT = re.compile(
    r"\b(?:measured|assayed|quantified|titrated|experimentally (?:determined|confirmed|validated)|"
    r"determined (?:using|by)|using (?:a |an )?(?:radioligand|functional assay|binding assay)|"
    r"(?:yielded|exhibited|displayed|showed|was|were|of|=)\s+(?:an? )?(?:ic50|ec50|p?k[ibd])"
    r"\s*(?:values?\s*)?(?:of|=|was|were)?\s*\d|(?:ic50|ec50|p?k[ibd])\s*[=<>]\s*\d)\b", re.I)
_COMPUTATION = re.compile(
    r"\b(?:in silico|molecular docking|docking (?:study|simulation|score)|molecular dynamics|"
    r"virtual screening|homology model\w*|qsar|computational\w*|predicted (?:affinit\w*|binding|potenc\w*))\b", re.I)
_BACKGROUND = re.compile(
    r"\b(?:polymorphisms?|haplotypes?|disease association|gene expression|cohort|epidemiolog\w*|"
    r"disease progression|survival analysis|downstream signaling|risk factors?)\b", re.I)
_INDIRECT = re.compile(
    r"\b(?:previous(?:ly)? (?:studies|reported|measured|published)|published (?:assays?|data|values?)|"
    r"literature (?:values?|data)|reported by|will (?:measure|test)|propose to|"
    r"not (?:measured|assayed|tested)|without (?:an? )?(?:assay|experimental validation))\b", re.I)


def study_evidence(paper, abstract, names):
    kinds = [str(k).casefold() for k in paper.get("publication_types", [])]
    title = paper["title"]
    review = any("review" in k or "meta-analysis" in k for k in kinds) or bool(
        re.search(r"\b(?:systematic review|meta.analysis|narrative review|scoping review)\b", title, re.I))
    preprint = any("preprint" in k for k in kinds)
    labels, supported = [], []
    sentences = [("title", 0, title)] + [
        ("abstract", i, s) for i, s in enumerate(re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", abstract))]
    previous_target = False
    for field, index, sentence in sentences:
        named = bool(phrases_in(sentence, names))
        anchored = named or (previous_target and re.search(
            r"\b(?:this|the same) (?:target|receptor|enzyme|protein)\b", sentence, re.I))
        previous_target = named
        if review or not anchored or _INDIRECT.search(sentence):
            continue
        # For a mixed study, an independent experimental clause can establish evidence.
        # A predicted numeric endpoint alone is never an experimental assay.
        for clause in re.split(r";|\bwhereas\b|\bwhile\b", sentence, flags=re.I):
            if _COMPUTATION.search(clause) or not (_TARGET_ASSAY.search(clause) and _EXPERIMENT.search(clause)):
                continue
            if len(clause) < len(sentence) and not phrases_in(clause, names):
                continue
            supported.append({"field":field, "sentence_index":index})
            break
    text = title + " " + abstract
    computational = bool(_COMPUTATION.search(text))
    if supported:
        labels.append("TARGET_EXPERIMENT_REPORTED")
    if computational:
        labels.append("COMPUTATIONAL_METHOD")
        apparent_experiment = any(_EXPERIMENT.search(s) and _TARGET_ASSAY.search(s) and not _COMPUTATION.search(s)
                                  for _, _, s in sentences)
        if not supported and not review and not apparent_experiment:
            labels.append("COMPUTATIONAL_EVIDENCE_ONLY_IN_AVAILABLE_TEXT")
    if _BACKGROUND.search(text):
        labels.append("DOWNSTREAM_OR_DISEASE_BACKGROUND")
    if review:
        labels.append("REVIEW")
    if preprint:
        labels.append("PREPRINT")
    if not supported and not review:
        labels.append("DIRECT_EXPERIMENT_UNCONFIRMED")
    return labels, supported


# Signals below prioritize original measurements; independent review determines scientific labels.
_ACTION = {"ANTAGONIST":r"\bantagoni|\bblockad[ei]|\bblockers?\b",
           "INVERSE_AGONIST":r"\binverse agoni|\bnegative intrinsic efficacy",
           "AGONIST":r"(?<!inverse )(?<!partial )\bagonis",
           "PARTIAL_AGONIST":r"\bpartial agoni",
           "ENZYME_INHIBITION":r"\binhibi", "GENERAL":r"\bligand|\bbind|\baffinit"}
_MATERIAL = re.compile(r"\b(?:new |these |the |tested |selected |synthesized |novel )?(?:compounds?|derivatives?|"
                       r"analog(?:ue)?s?|antagonists?|agonists?|inhibitors?|ligands?|sulfonamides?)\b", re.I)
_NUMERIC = re.compile(r"\b(?:p?k[iabd]|pA2|[IE]C\s*50)\b.{0,45}?\d"
                      r"|\d(?:[.,]\d+)?\s*(?:[npµμu]M\b|[npµμu]mol\b|nanomolar|micromolar)", re.I)
_WET = re.compile(r"\b(?:assay(?:s|ed)?|measur(?:ed|ements?)|test(?:ed|ing)|evaluated|synthesi[sz]ed|"
                  r"characteri[sz]ed|in vitro|recombinant|purified|transfect(?:ed|ants?)|express(?:ed|ing)|"
                  r"radioligand|stopped.flow|cataly[sz]ed|membrane preparations|intrinsic efficacy|"
                  r"concentration.response|functional response|transfected cells)\b", re.I)
_COMPUTED = re.compile(r"\b(?:model(?:l?ing)?|predicted|prediction|in silico|virtual screening|docking)\b",re.I)
_ASSAY_CONTEXT = re.compile(r"\b(?:enzyme|receptor|iso(?:form|enzyme)|protein|ligand|binding|affinity|"
                            r"inhibit|antagoni|potenc|activit|affinit|selectiv|efficac|enzyme kinetics)",re.I)


def target_variants(names, species):
    """Generate equivalent typography and an explicitly human-prefixed subtype abbreviation."""
    names = query_names(names)
    variants = list(names)
    for name in names:
        greek = re.match(r"^(alpha|beta|gamma|delta)[ -]?(\d+)[ -](.+)$", name, re.I)
        if greek:
            word, subtype, receptor = greek.groups()
            symbol = {"alpha":"α","beta":"β","gamma":"γ","delta":"δ"}[word.lower()]
            variants.append(f"{symbol}{subtype}-{receptor}")
            suffix = receptor.split()
            if len(suffix) > 1 and suffix[-1].casefold() == "receptor":
                variants.append(f"{symbol}{subtype}"+"".join(w[0].upper() for w in suffix))
        isoform = re.fullmatch(r"([a-zA-Z]+(?: [a-zA-Z]+)+) ([IVX]{1,5})",name)
        if isoform and species=="Homo sapiens":
            family,number=isoform.groups()
            variants.append("h"+"".join(w[0].upper() for w in family.split())+" "+number)
    return list(dict.fromkeys(variants))


def objective_experiment(paper, abstract, names, wanted, species):
    title = paper["title"]
    chunks = [("title",0,title)]+[("abstract",i,t) for i,t in enumerate(
        re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])",abstract)) if t]
    title_anchor = bool(phrases_in(title,names))
    title_direction = any(re.search(_ACTION[k],title,re.I) for k in wanted)
    locations=[]
    human = species=="Homo sapiens"
    for index,(field,num,chunk) in enumerate(chunks):
        if _INDIRECT.search(chunk) or not _ASSAY_CONTEXT.search(chunk):
            continue
        # Numeric or measured values must be tied to targeted experimental text.
        # Calculations, cohort outcomes and background alone do not qualify.
        if _COMPUTATION.search(chunk) or _COMPUTED.search(chunk):
            continue
        prior = chunks[index-1][2] if field=="abstract" and index>=1 else ""
        here = phrases_in(chunk,names)
        neighboring = phrases_in(prior,names)
        if not (here or (neighboring and re.search(r"\b(?:these|this|the) (?:isoforms?|enzymes?|receptors?|compounds?|inhibitors?|ligands?)\b", chunk,re.I))):
            continue
        context=prior+" "+chunk
        direction = any(re.search(_ACTION[k],chunk,re.I) for k in wanted)
        if not direction:
            direction = (any(re.search(_ACTION[k],prior,re.I) for k in wanted) and bool(neighboring)
                         or title_anchor and title_direction)
        direction_terms = "|".join(_ACTION[k] for k in wanted)
        if re.search(r"(?:in the presence of|as (?:an? )?(?:control|tracer)|(?:control|tracer) (?:ligand )?was)"
                     r".{0,55}(?:"+direction_terms+r")",chunk,re.I):
            continue
        if not direction or not _MATERIAL.search(context) or not _WET.search(context):
            continue
        if not (_NUMERIC.search(chunk) or (_TARGET_ASSAY.search(chunk) and _EXPERIMENT.search(chunk))):
            continue
        species_anchor = False
        if species:
            species_anchor = (bool(re.search(r"\bhuman\b",context,re.I)) or
                              any(a.startswith("h") and a in context for a in here+neighboring)) if human else species.casefold() in context.casefold()
        locations.append({"field":field,"sentence_index":num,"species_in_context":species_anchor,
                          "explicit_target_in_sentence":bool(here),"numeric_measurement":bool(_NUMERIC.search(chunk))})
    return locations


def focused_query_terms(wanted, *, pubmed=False):
    terms = {"ANTAGONIST":("antagonist","antagonism","blockade"),"INVERSE_AGONIST":("inverse agonist","inverse agonism","intrinsic efficacy"),
             "AGONIST":("agonist","agonism"),"PARTIAL_AGONIST":("partial agonist","partial agonism"),
             "ENZYME_INHIBITION":("inhibition","inhibitor","inhibitors"),"GENERAL":("ligand","binding")}
    experiments=("binding affinity","functional assay","radioligand","Ki","IC50","potency",
                 "structure-activity","enzyme inhibition","inhibitory activity")
    def disjunction(words):
        return "("+" OR ".join((f'"{w}"[Title/Abstract]' if pubmed else f'TITLE_ABS:"{w}"')
                               for w in dict.fromkeys(words))+")"
    return disjunction(w for k in wanted for w in terms[k])+" AND "+disjunction(experiments)


def classify(paper, abstract, names, wanted, species=None):
    title = paper["title"].casefold()
    text = title + " " + abstract.casefold()
    names = target_variants(names,species)
    title_hits = phrases_in(title, names)
    abstract_hits = phrases_in(abstract, names)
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
    study_types, assay_locations = study_evidence(paper, abstract, names)
    review = "REVIEW" in study_types
    objective_locations = [] if review else objective_experiment(paper, abstract, names, wanted, species)
    experimental_species = any(loc["species_in_context"] for loc in objective_locations)
    direct = bool(set(wanted) & set(directions))
    title_target = bool(title_hits)
    target_qualified = bool(title_hits or abstract_hits)
    assay_language = measurement or "BINDING_ASSAY" in tags or "FUNCTIONAL_ASSAY" in tags
    background_only = "DOWNSTREAM_OR_DISEASE_BACKGROUND" in study_types and not assay_locations
    paper.update(categories=tags or ["UNCLASSIFIED"], mechanism_mentions=directions, study_evidence=study_types,
                 ranking_evidence={"target_qualified":target_qualified,
                                   "target_aliases_in_title":title_hits,"target_aliases_in_abstract":abstract_hits,
                                   "objective_mention":direct, "objective_in_title":title_direction,
                                   "target_in_title":title_target, "quantitative_assay_language":measurement,
                                   "review_or_preprint":review or "PREPRINT" in study_types,
                                   "objective_experiment_locations":objective_locations,"species_in_objective_experiment":experimental_species,
                                   "target_assay_text_locations":assay_locations, "abstract_available":bool(abstract)})
    return (not target_qualified, review, not experimental_species, not bool(objective_locations),
            not bool(assay_locations), not direct, background_only,
            "COMPUTATIONAL_EVIDENCE_ONLY_IN_AVAILABLE_TEXT" in study_types, not assay_language,
            not title_direction, not title_target, not measurement, "SAR" not in tags,
            paper.get("pmid") or paper.get("doi") or "")


def retrieve(out, names, wanted, read, read_raw):
    species = (out.get("target") or {}).get("species")
    names = target_variants(names, species)
    if not names:
        raise ValueError("NO_UNAMBIGUOUS_PUBLIC_TARGET_TERMS")
    terms = "(" + " OR ".join(f'TITLE_ABS:"{name}"' for name in names[:8]) + ")"
    objective = "(" + objective_query(wanted) + ")"
    queries = [("Direct pharmacology", f"{terms} AND {objective} AND (binding OR assay OR potency OR activity)"),
               ("Medicinal chemistry / SAR", f'{terms} AND {objective} AND ("structure-activity" OR synthesis OR derivatives)'),
               ("Mechanism and selectivity", f"{terms} AND {objective} AND (selectivity OR mechanism OR efficacy)"),
               ("Structural evidence", f'{terms} AND (crystal OR "cryo-EM") AND ligand'),
               ("Background", f"{terms} AND (polymorphism OR disease)")]
    primary = f"{terms} AND {focused_query_terms(wanted)}"
    if species=="Homo sapiens":
        primary += ' AND TITLE_ABS:"human"'
    elif species:
        primary += f' AND TITLE_ABS:"{species}"'
    queries.insert(0, ("Objective-specific experimental pharmacology", primary))
    papers, identifiers = {}, {}

    def admit(item, abstract, query_name):
        evidence = {"source":item["source"],"response_sha256":item["response_sha256"],
                    "pmid":item.get("pmid"),"doi":item.get("doi"),
                    "title_field":"ArticleTitle" if item["source"]=="PubMed" else "title",
                    "abstract_field":("Abstract/AbstractText" if item["source"]=="PubMed" else "abstractText") if abstract else None}
        license_name = str(item.get("license") or "").lower().strip()
        if abstract and re.fullmatch(r"cc(?:0|[- ]by(?:[- ]sa)?)(?: [1-4]\.0)?", license_name):
            item["abstract"] = abstract
            item["abstract_access"] = {"status":"LICENSED_TEXT", "license":item["license"],
                                        "source_url":item["url"], "source_sha256":item["response_sha256"]}
        else:
            item["abstract_access"] = {"status":"SOURCE_LINK" if abstract else "NOT_AVAILABLE",
                                       "source_url":item["url"]}
        item["text_sources"] = [evidence]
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
        if item.get("abstract") and not previous.get("abstract"):
            previous.update(abstract=item["abstract"], abstract_access=item["abstract_access"])
        if evidence not in previous["text_sources"]:
            previous["text_sources"].append(evidence)
        if not old_abstract and abstract:
            papers[key] = (previous, abstract)
            previous["evidence_level"] = "ABSTRACT"
        previous.setdefault("discovery", [])
        if query_name not in previous["discovery"]:
            previous["discovery"].append(query_name)
        for alias in aliases:
            identifiers[alias] = key

    for name, query in queries:
        cursor = "*"
        for page in range(1, 2 if name in {"Background","Objective-specific experimental pharmacology"} else 3):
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
                        "source":"Europe PMC","license":p.get("license"),"response_sha256":receipt.get("sha256")}
                admit(item, abstract, name)
            if len(records)<20 or not next_cursor or next_cursor==cursor or len(papers)>=200:
                break
            cursor = next_cursor

    target = "(" + " OR ".join(f'"{n}"[Title/Abstract]' for n in names[:6]) + ")"
    query = f"{target} AND {focused_query_terms(wanted, pubmed=True)}"
    if species=="Homo sapiens":
        query += ' AND (humans[MeSH Terms] OR human[Title/Abstract])'
    elif species:
        query += f' AND "{species}"[Title/Abstract]'
    query += " NOT (Review[Publication Type] OR Meta-Analysis[Publication Type])"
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
    ranked = sorted(papers.values(), key=lambda pair: classify(pair[0], pair[1], names, wanted, species))
    out["paper_inventory"] = [p for p,_ in ranked]
    eligible = [p for p in out["paper_inventory"] if p["ranking_evidence"]["target_qualified"]]
    out["papers"] = eligible[:30]
    out["screened_count"] = len(papers)
    out["literature_selection"] = {"screened":len(papers),"retained":len(out["papers"]),
                                  "eligible":len(eligible), "target_not_verified_in_text":len(papers)-len(eligible),
                                  "rule":"PUBLICATIONS_OBJECTIVE_EXPERIMENT_V5","coverage":"BOUNDED_SEARCH"}
