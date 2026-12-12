"""Target and assay ledgers for bounded public reference discovery."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import re
from urllib.parse import urlencode

CH = "https://www.ebi.ac.uk/chembl/api/data/"
IDENTIFIER = re.compile(r"CHEMBL[0-9]+")
INCHIKEY = re.compile(r"[A-Z]{14}-[A-Z]{10}-[A-Z]")
ACTIONS = {"ANTAGONIST":"ANTAGONIST","INVERSE AGONIST":"INVERSE_AGONIST","AGONIST":"AGONIST",
           "PARTIAL AGONIST":"PARTIAL_AGONIST","INHIBITOR":"ENZYME_INHIBITION",
           "NEGATIVE ALLOSTERIC MODULATOR":"NEGATIVE_ALLOSTERIC_MODULATOR"}


def endpoint(resource, params):
    return CH + resource + ".json?" + urlencode(params)


def hit_text(assay, activity, wanted):
    """Direction requires an explicit experimental subject/action and measured effect.

    A drug name, an assay title containing a control ligand, or Ki alone is insufficient.
    """
    text = (assay.get("description") or activity.get("assay_description") or "").casefold()
    kind = activity.get("assay_type") or assay.get("assay_type")
    if activity.get("standard_relation") not in ("=", "<", "<="):
        return set()
    if re.search(r"not (?:an? )?(?:antagonist|inhibitor|agonist)|inactive|no (?:significant )?(?:activity|inhibition)", text):
        return set()
    if "ENZYME_INHIBITION" in wanted and re.search(r"\binhibition (?:of|against)|\binhibitory (?:activity|potency) (?:against|at|on)|\benzyme inhibition\b", text):
        if activity.get("standard_type") in {"Ki","IC50","Inhibition","Potency"}:
            return {"ENZYME_INHIBITION"}
    if kind != "F":
        return set()
    out = set()
    for code, pattern in [("INVERSE_AGONIST",r"\binverse agonis(?:t|tic|m) (?:activity|potency|efficacy|at|of)"),
                          ("ANTAGONIST",r"\bantagonis(?:t|tic|m) (?:activity|potency|efficacy|at|of)"),
                          ("PARTIAL_AGONIST",r"\bpartial agonis(?:t|tic|m) (?:activity|potency|efficacy|at|of)"),
                          ("AGONIST",r"(?<!partial )(?<!inverse )\bagonis(?:t|tic|m) (?:activity|potency|efficacy|at|of)")]:
        if re.search(pattern, text):
            out.add(code)
    return out


def reject_reason(row, target, species):
    if row.get("target_chembl_id") != target or row.get("target_organism") != species:
        return "TARGET_OR_SPECIES_MISMATCH"
    if row.get("data_validity_comment") or row.get("potential_duplicate"):
        return "DATA_QUALITY_FLAG"
    if not IDENTIFIER.fullmatch(row.get("molecule_chembl_id") or ""):
        return "MOLECULE_ID_MISSING"
    try:
        value = Decimal(str(row.get("standard_value")))
    except InvalidOperation:
        return "VALUE_UNAVAILABLE"
    if not value.is_finite() or not row.get("standard_units"):
        return "VALUE_OR_UNIT_UNAVAILABLE"
    if row.get("assay_type") not in ("B", "F"):
        return "ASSAY_CATEGORY_OUT_OF_SCOPE"
    if row.get("standard_type") not in {"Ki", "Kd", "Kb", "KB", "KA", "IC50", "EC50", "AC50", "Potency"}:
        return "ENDPOINT_REQUIRES_REVIEW"
    if value <= 0 or row.get("standard_relation") not in ("=", "<", "<="):
        return "POSITIVE_ACTIVITY_UNRESOLVED"
    return None


def discover_references(out, wanted, read, progress, *, remaining=lambda: 42, update=False, cache=(frozenset(), None)):
    target = out["target"]
    acc, species = target["accession"], target["species"]
    coverage, funnel = out["coverage"], out["funnel"]
    initial_allowance = remaining()
    # Share the environment update allowance between both release journeys.
    floor = max(0, initial_allowance-8) if update else 0

    def room():
        return max(0, remaining()-floor)

    cached_urls, cached_details = cache
    def readable(url, minimum=1):
        return url in cached_urls or room() >= minimum

    def check_target(t):
        return (t.get("organism")==species and t.get("target_type")=="SINGLE PROTEIN"
                and {c.get("accession") for c in t.get("target_components",[])}=={acc}
                and bool(IDENTIFIER.fullmatch(t.get("target_chembl_id") or "")))

    mapping = coverage["target_resolution"] = []
    targets, exact = [], []
    cross = target.get("chembl_cross_references",[])
    if len(cross)==1:
        item, stamp=read("chembl",CH+"target/"+cross[0]+".json")
        mapping.append({"method":"UNIPROT_CROSS_REFERENCE","public_id":cross[0],
                        "sha256":stamp.get("sha256"),"verified":item.get("target_chembl_id")==cross[0] and check_target(item)})
        if mapping[-1]["verified"]:
            targets = exact = [item]
    if not exact and readable(endpoint("target", {"target_components__accession":acc,"limit":20})):
        if mapping:
            progress("INTERNAL_RECOVERY", {"stage":"target_mapping","method":"ACCESSION_SEARCH"})
            out.setdefault("phase_receipts", []).append({"stage":"internal_recovery","reason":"CROSS_REFERENCE_NOT_VERIFIED",
                                                        "method":"ACCESSION_SEARCH"})
        found, stamp=read("chembl",endpoint("target",{"target_components__accession":acc,"limit":20}))
        targets=found.get("targets",[])
        exact=[t for t in targets if check_target(t)]
        mapping.append({"method":"ACCESSION_SEARCH","sha256":stamp.get("sha256"),"returned":len(targets) if stamp else None,
                        "qualified":len(exact) if stamp else None})
    funnel.update(target_matches=len(targets) if any(m.get("sha256") for m in mapping) else None,qualified_targets=len(exact))
    if len(exact)!=1:
        reason=("REQUEST_BUDGET_EXHAUSTED" if room()==0 else
                "TARGET_SOURCE_UNAVAILABLE" if not any(m.get("sha256") for m in mapping)
                else "UNRESOLVED_UNIQUE_SINGLE_PROTEIN_TARGET")
        coverage.update(reference_stop=reason,stopped_stage="TARGET_MAPPING")
        out["limitations"].append(reason)
        return
    tid = target["chembl_id"] = exact[0]["target_chembl_id"]
    if not room() and not cached_urls:
        coverage.update(reference_stop="REQUEST_BUDGET_EXHAUSTED",stopped_stage="ACTIVITY_RETRIEVAL")
        out["limitations"].append("ACTIVITY_UNOBSERVED_NO_REMAINING_ALLOWANCE")
        return
    mech, rec = ({},{})
    mechanism_url = endpoint("mechanism", {"target_chembl_id":tid, "limit":100})
    if readable(mechanism_url, 8):
        mech, rec = read("chembl", mechanism_url)
    actions = defaultdict(list)
    for record in mech.get("mechanisms",[]):
        mid = record.get("molecule_chembl_id") or ""
        action = ACTIONS.get(record.get("action_type"))
        if record.get("target_chembl_id")!=tid or not IDENTIFIER.fullmatch(mid) or not action:
            continue
        actions[mid].append({"action":action,"text":record.get("mechanism_of_action"),"target":tid,
                              "source_id":record.get("mec_id"),"references":record.get("mechanism_refs") or [],
                              "direct_interaction":record.get("direct_interaction"),"source_sha256":rec.get("sha256")})
    cue = ("inhibition" if "ENZYME_INHIBITION" in wanted else "antagonist" if "ANTAGONIST" in wanted
           else "inverse agonist" if "INVERSE_AGONIST" in wanted else "agonist" if "AGONIST" in wanted else "activity")
    focused, focused_stamp = ({}, {})
    assay_url = endpoint("assay", {"target_chembl_id":tid,"description__icontains":cue,"confidence_score":9,"limit":20})
    if readable(assay_url, 5):
        focused, focused_stamp = read("chembl", assay_url)
    selected_assays = [a["assay_chembl_id"] for a in focused.get("assays",[]) if a.get("target_chembl_id")==tid
                       and IDENTIFIER.fullmatch(a.get("assay_chembl_id") or "")][:20]
    base = {"target_chembl_id":tid, "limit":200}
    branches = []
    directed = sorted(actions, key=lambda mid:(not any(a["action"] in wanted for a in actions[mid]),mid))
    if directed:
        branches.append(("CURATED_MECHANISM", {"molecule_chembl_id__in":",".join(directed[:24])}))
    if selected_assays:
        branches.append(("EXPERIMENTAL_ASSAYS", {"assay_chembl_id__in":",".join(selected_assays)}))
    publication_docs = [p["pmid"] for p in out["papers"] if p.get("pmid") and
                        p.get("ranking_evidence",{}).get("objective_mention")][:8]
    docs, doc_stamp = {}, {}
    if publication_docs and room()>=12:
        docs, doc_stamp = read("chembl",endpoint("document",{"pubmed_id__in":",".join(publication_docs),"limit":8}))
        doc_ids=[d["document_chembl_id"] for d in docs.get("documents",[])
                 if IDENTIFIER.fullmatch(d.get("document_chembl_id") or "")]
        if doc_ids:
            branches.append(("LITERATURE_ASSAYS", {"document_chembl_id__in":",".join(doc_ids)}))
    branches.extend([("FUNCTIONAL",{"assay_type":"F"}),("BINDING",{"assay_type":"B"}),
                     ("GENERAL_ACTIVITY",{})])
    coverage["iuphar"] = {"status":"NOT_CONFIGURED","reason":"REGISTERED_API_KEY_REQUIRED"}
    coverage["structure_association"] = {"status":"SEPARATE_STRUCTURE_WORKFLOW"}
    coverage["curated_mechanisms"] = {"returned":len(mech.get("mechanisms",[])),"available":mech.get("page_meta",{}).get("total_count")}
    pages, total, raw_ids, seen, rejected, groups = [],0,set(),{},Counter(),defaultdict(list)
    pages_next=[]
    def page(label,filters,offset):
        nonlocal total
        doc, receipt=read("chembl",endpoint("activity", {**base,**filters,"offset":offset}))
        values = doc.get("activities",[])[:200]
        count = doc.get("page_meta",{}).get("total_count")
        position = len(seen)
        for row in values:
            if row.get("molecule_chembl_id"):
                raw_ids.add(row["molecule_chembl_id"])
            aid = row.get("activity_id")
            if aid is None:
                rejected["ACTIVITY_ID_MISSING"]+=1
                continue
            if aid in seen:
                continue
            seen[aid] = row
            reason=reject_reason(row,tid,species)
            if reason:
                rejected[reason]+=1
                continue
            groups[row["molecule_chembl_id"]].append((row,receipt["sha256"]))
        total += len(values)
        pages.append({"branch":label,"offset":offset,"filters":filters,"returned":len(values),"available":count,
                      "distinct_new_rows":len(seen)-position,"response_sha256":receipt.get("sha256"),
                      "status":"FETCHED" if receipt else "UNAVAILABLE"})
        if doc.get("page_meta",{}).get("next") and len(seen)>position and len(values)==200:
            pages_next.append((label,filters,offset+200))
    unvisited = []
    for label,filters in branches:
        # A first activity page plus a molecule, assay and document batch is
        # the smallest useful evidence chain. Keep the latter batches reserved.
        if pages and not readable(endpoint("activity", {**base, **filters, "offset":0}), 4):
            unvisited.append(label)
            continue
        page(label,filters,0)
    if (not groups and room() >= 4 and len(pages) < 8 and
            not any(page["status"] == "FETCHED" and page["branch"] == "GENERAL_ACTIVITY"
                    and page["available"] == 0 for page in pages)):
        # A bounded alternate request for measured standard endpoints on the verified
        # target. This never provides molecule IDs and uses the original task allowance.
        detail = {"stage":"internal_recovery","reason":"NO_REVIEWABLE_ACTIVITY_IN_INITIAL_BRANCHES",
                  "method":"MEASURED_ACTIVITY","target":tid}
        progress("INTERNAL_RECOVERY",detail)
        out.setdefault("phase_receipts", []).append(detail)
        page("MEASURED_ACTIVITY", {"standard_type__in":"Ki,Kd,IC50,EC50","standard_relation":"="}, 0)
    coverage["unvisited_activity_branches"] = unvisited
    while pages_next and len(pages)<8 and len(groups)<24 and room()>6:
        label,filters,offset=pages_next.pop(0)
        page(label,filters,offset)
    coverage["activity_pages"] = pages
    out["activity_coverage"]={"returned":total,"available":next((p["available"] for p in pages if p["branch"]=="GENERAL_ACTIVITY"),None),
                              "unique_activity_rows":len(seen),"page_count":len(pages),
                              "truncated":any(isinstance(p["available"],int) and p["offset"]+p["returned"]<p["available"] for p in pages)}
    preferred=set(wanted)
    def priority(mid):
        rows = groups[mid]
        functional = any(hit_text({}, row, wanted) & preferred for row, _ in rows)
        curated = any(a["action"] in preferred and a["references"] for a in actions.get(mid, ()))
        return 0 if functional else 1 if curated else 2

    def order(mid):
        rows = groups[mid]
        return (not any(row.get("molecule_pref_name") for row, _ in rows),
                -len({row.get("document_chembl_id") for row, _ in rows}), mid)

    # Diversify experimental series within each evidence tier. A background assay
    # from a new publication must not displace direct objective-specific experiments.
    strata = defaultdict(dict)
    for mid in sorted(groups, key=order):
        strongest = min(groups[mid], key=lambda pair:(
            not bool(hit_text({}, pair[0], wanted) & preferred),
            pair[0].get("assay_type") != "F", str(pair[0].get("activity_id"))))[0]
        series_key = (strongest.get("document_chembl_id"), strongest.get("assay_chembl_id"))
        strata[priority(mid)].setdefault(series_key, []).append(mid)
    candidates = []
    # Cached activity pages and identity detail remain usable even when external
    # grants are nearly exhausted. New detail batches still require real grants.
    max_candidates = 24 if (room() >= 8 or any(p.get("response_sha256") and
        endpoint("activity", {**base, **p["filters"], "offset":p["offset"]}) in cached_urls for p in pages)) else 12
    tier_receipts = []
    for rank, series in sorted(strata.items()):
        before = len(candidates)
        count = sum(len(items) for items in series.values())
        while len(candidates) < max_candidates and any(series.values()):
            for values in sorted((v for v in series.values() if v), key=lambda v:order(v[0])):
                if len(candidates) == max_candidates:
                    break
                candidates.append(values.pop(0))
        tier_receipts.append({"tier":("OBJECTIVE_EXPERIMENT","CURATED_ACTION","OTHER_MEASUREMENT")[rank],
                              "eligible":count,"selected":len(candidates)-before})
    coverage["detail_selection"] = tier_receipts
    funnel.update(activity_records=total,unique_activity_records=len(seen),unique_molecules=len(raw_ids),
                  target_species_rows=sum(r.get("target_chembl_id")==tid and r.get("target_organism")==species for r in seen.values()),
                  eligible_measurement_rows=sum(map(len,groups.values())),eligible_measurement_molecules=len(groups),
                  detail_candidates=len(candidates),unprocessed_molecules=len(groups)-len(candidates),rejections=dict(rejected))
    progress("REFERENCE_QUALIFICATION",dict(funnel))
    if not candidates:
        if pages and not any(p["status"]=="FETCHED" for p in pages):
            coverage.update(reference_stop="REQUEST_BUDGET_EXHAUSTED" if not room() else "ACTIVITIES_SOURCE_UNAVAILABLE",
                            stopped_stage="ACTIVITY_RETRIEVAL")
        else:
            coverage.update(reference_stop="NO_QUALIFIED_ACTIVITY_IN_COVERED_SCOPE",stopped_stage="ACTIVITY_QUALIFICATION")
        return
    # Batch by public IDs; every returned object is rechecked against its requested ID.
    detail_log=coverage["detail_requests"]=[]
    def details(resource, plural, key, identifiers, available=None, reserve=0):
        requested=sorted({i for i in identifiers if IDENTIFIER.fullmatch(i or "")})
        mapping={i:item for i,item in (available or {}).items() if i in requested}
        reused = {}
        if cached_details:
            reused, receipts = cached_details(resource, set(requested).difference(mapping))
            mapping.update(reused)
            recorded = {(r.get("url"),r.get("sha256")) for r in out["sources"]}
            out["sources"].extend(r for r in receipts if (r.get("url"),r.get("sha256")) not in recorded)
        ids=[i for i in requested if i not in mapping]
        for start in range(0,len(ids),12):
            if room()<=reserve:
                break
            chunk=ids[start:start+12]
            data, stamp=read("chembl",endpoint(resource,{key+"__in":",".join(chunk),"limit":len(chunk)}))
            for item in data.get(plural,[]):
                if item.get(key) in chunk:
                    mapping[item[key]]=(item,stamp["sha256"])
        detail_log.append({"resource":resource,"requested_ids":len(requested),"resolved_ids":len(mapping),"cached_detail_objects":len(reused),
                           "unresolved_ids":[i for i in requested if i not in mapping]})
        return mapping
    molecules=details("molecule","molecules","molecule_chembl_id",candidates,reserve=2)
    reviewed={}
    for mid in candidates:
        # Keep distinct assays and publications. Prioritize explicit experimental aim.
        pairs=sorted(groups[mid],key=lambda pair:(not bool(hit_text({},pair[0],wanted)&preferred),
                    pair[0].get("standard_relation")!="=",str(pair[0]["activity_id"])))
        chosen={}
        for pair in pairs:
            row=pair[0]
            if len(chosen)<(1 if max_candidates==12 else 3):
                chosen.setdefault((row.get("assay_chembl_id"),row.get("document_chembl_id")),pair)
        reviewed[mid]=list(chosen.values())
    found_assays={a.get("assay_chembl_id"):(a,focused_stamp.get("sha256")) for a in focused.get("assays",[])}
    found_docs={d.get("document_chembl_id"):(d,doc_stamp.get("sha256")) for d in docs.get("documents",[])}
    assays=details("assay","assays","assay_chembl_id",(r.get("assay_chembl_id") for mid in candidates for r,_ in reviewed[mid]),
                   found_assays,reserve=1)
    documents=details("document","documents","document_chembl_id",(r.get("document_chembl_id") for mid in candidates for r,_ in reviewed[mid]),
                      found_docs)
    identities=set()
    for mid in candidates:
        compound, csha=molecules.get(mid,({},None))
        struct=compound.get("molecule_structures") or {}
        key,smiles=struct.get("standard_inchi_key") or "", struct.get("canonical_smiles")
        values, qualified_actions=[],set()
        curated={a["action"] for a in actions.get(mid,()) if a["references"] and a["direct_interaction"] is True}
        for row, sha in reviewed[mid]:
            aid,did=row.get("assay_chembl_id"),row.get("document_chembl_id")
            assay,asha=assays.get(aid,({},None))
            article,dsha=documents.get(did,({},None))
            if (assay.get("target_chembl_id")!=tid or assay.get("document_chembl_id")!=did
                    or assay.get("relationship_type") not in (None,"D") or str(assay.get("confidence_score"))!="9"
                    or not dsha or not (article.get("pubmed_id") or article.get("doi"))):
                rejected["EXPERIMENT_SOURCE_OR_DIRECT_TARGET_UNVERIFIED"]+=1
                continue
            direct=hit_text(assay,row,wanted)
            # A curated direct antagonist + a measured functional blockade of an
            # agonist-evoked response supports antagonism, but not inverse agonism.
            description=(assay.get("description") or "").casefold()
            if ("ANTAGONIST" in curated and assay.get("assay_type")=="F"
                    and re.search(r"\b(?:inhibit\w*|block\w*|antagoni\w*)\b",description)
                    and re.search(r"\b(?:stimulated|induced|evoked)\b",description)):
                direct.add("ANTAGONIST")
            qualified_actions.update(direct)
            values.append({"endpoint":row.get("standard_type"),"value":row["standard_value"],"units":row["standard_units"],
                           "relation":row.get("standard_relation"),"raw_endpoint":row.get("type"),"raw_value":row.get("value"),
                           "raw_units":row.get("units"),"raw_relation":row.get("relation"),"species":species,
                           "system":assay.get("description"),"assay_type":assay.get("assay_type"),"source_id":row["activity_id"],
                           "assay_id":aid,"document_id":did,"primary_publication":{"doi":article.get("doi"),
                           "pmid":article.get("pubmed_id"),"title":article.get("title"),"source_sha256":dsha},
                           "evidence_level":"DATABASE_SECONDARY","source_url":f"https://www.ebi.ac.uk/chembl/explore/assay/{aid}",
                           "source_sha256":sha,"assay_sha256":asha,"supported_actions":sorted(direct)})
        if not values:
            rejected["NO_QUALIFIED_ASSAY"]+=1
            continue
        # Curated target actions are displayed separately. They do not substitute for experimental direction.
        opposing = (bool(qualified_actions & {"ANTAGONIST","INVERSE_AGONIST"}) and
                    bool(qualified_actions & {"AGONIST","PARTIAL_AGONIST"}))
        curated={a["action"] for a in actions.get(mid,()) if a["references"]}
        opposing=opposing or (bool((qualified_actions|curated)&{"ANTAGONIST","INVERSE_AGONIST"})
                              and bool((qualified_actions|curated)&{"AGONIST","PARTIAL_AGONIST"}))
        status="CONFLICTING_EVIDENCE" if opposing else "MECHANISM_QUALIFIED" if qualified_actions else "MECHANISM_UNRESOLVED"
        roles=["KNOWN_ACTIVE_COMPOUND"]
        if status=="MECHANISM_QUALIFIED":
            roles.append("MECHANISM_QUALIFIED_REFERENCE")
        complete = bool(INCHIKEY.fullmatch(key) and smiles)
        if complete and key in identities:
            rejected["IDENTITY_ALIAS"]+=1
            for known in out["references"]:
                if known["identity"]["full_inchikey"] == key:
                    known.setdefault("alternate_public_ids", []).append(mid)
                    break
            continue
        if complete:
            identities.add(key)
        else:
            rejected["MOLECULE_DETAIL_MISSING_OR_INCOMPLETE"] += 1
        ref = {"id":mid,"source_id":mid,"name":compound.get("pref_name") or mid,"role":"REFERENCE_COMPOUND",
                                  "roles":roles,"mechanism":" / ".join(sorted(qualified_actions)) if status=="MECHANISM_QUALIFIED" else status,
                                  "mechanism_status":status,"target_mechanism_match":status=="MECHANISM_QUALIFIED" and bool(qualified_actions&preferred),
                                  "curated_actions":actions.get(mid,[]),"assays":values,"target":target,
                                  "identity":{"canonical_isomeric_smiles":smiles,"full_inchikey":key},
                                  "identity_status":"PENDING_LOCAL_STEREO_QC","source_url":f"https://www.ebi.ac.uk/chembl/explore/compound/{mid}",
                                  "response_sha256":csha,"max_phase":compound.get("max_phase")}
        if complete:
            out["references"].append(ref)
        else:
            out.setdefault("pending_references", []).append(dict(ref, identity_status="AWAITING_IDENTITY",
                identity_grade=None, computable=False, qualification_reason="MOLECULE_DETAIL_MISSING_OR_INCOMPLETE"))
    out["references"].sort(key=lambda r:(not r["target_mechanism_match"],r["id"]))
    funnel.update(source_qualified_molecules=len(out["references"]),
                  mechanism_qualified_before_chemistry=sum(r["target_mechanism_match"] for r in out["references"]),
                  rejections=dict(rejected),chemical_identity_qualified=None,registered_references=None)
    missing_details=any(item["unresolved_ids"] for item in detail_log)
    if missing_details:
        coverage.update(reference_stop="REQUEST_BUDGET_EXHAUSTED" if not room() else "DETAILS_INCOMPLETE",
                        stopped_stage="IDENTITY_AND_SOURCE_DETAILS")
    coverage["detail_limits"]={"candidates":max_candidates,"assays_per_candidate":1 if max_candidates==12 else 3,"qualified_references":12,
                              "local_chemistry_required":True}
