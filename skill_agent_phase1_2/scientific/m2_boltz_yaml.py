"""Read the supported block-style Boltz v1 sequence declarations without YAML execution."""
import re


def load_sequences(raw):
    if len(raw)>1024*1024:
        raise ValueError("YAML_SIZE_LIMIT")
    text=raw.decode("utf-8-sig")
    lines=text.splitlines()
    chains=[]
    top=None
    chain=None
    binders=[]
    version=None
    for original in lines:
        s=original.strip()
        if not s or s.startswith("#"): continue
        if "\t" in original or "!!" in s or s.startswith(("&","*","!","<<:")):
            raise ValueError("UNSUPPORTED_YAML_CONSTRUCT")
        if not original[0].isspace() and not s.startswith("-"):
            k,sep,v=s.partition(":")
            if not sep:raise ValueError("UNSUPPORTED_YAML_LAYOUT")
            top=k
            chain=None
            if k=="version":version=v.strip()
            continue
        if top=="sequences":
            m=re.fullmatch(r"-\s*(protein|ligand)\s*:",s)
            if m:
                chain={"kind":m[1]};chains.append(chain);continue
            k,sep,v=s.partition(":")
            if not sep or chain is None:raise ValueError("UNSUPPORTED_YAML_SEQUENCE")
            if k not in ("id","sequence","smiles","msa","ccd"):raise ValueError("UNSUPPORTED_YAML_SEQUENCE_FIELD")
            if k in chain:raise ValueError("DUPLICATE_YAML_FIELD")
            val=v.strip()
            if len(val)>1 and val[0]==val[-1] and val[0] in "'\"":
                if val[0]=='"':
                    import json
                    val=json.loads(val)
                else:val=val[1:-1].replace("''","'")
            chain[k]=val
        if top=="properties" and s.startswith("binder:"):
            binders.append(s.split(":",1)[1].strip(" '\""))
    proteins=[g for g in chains if g["kind"]=="protein"]
    ligands=[g for g in chains if g["kind"]=="ligand"]
    if version!="1" or len(proteins)!=1 or len(ligands)!=1:
        raise ValueError("SINGLE_NATIVE_RECEPTOR_LIGAND_REQUIRED")
    p,l=proteins[0],ligands[0]
    if not (p.get("id") and l.get("id") and p["id"]!=l["id"] and binders in ([],[l["id"]]) and l.get("smiles")
            and re.fullmatch("[A-Z]{1,20000}",p.get("sequence",""))):
        raise ValueError("BOLTZ_SEQUENCE_OR_BINDER_INVALID")
    return {"sequence":p["sequence"],"smiles":l["smiles"],"ligand_chain":l["id"],"protein_chain":p["id"]}

