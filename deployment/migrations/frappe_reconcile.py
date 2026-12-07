"""Read-only reconciliation of explicitly scoped Frappe JSON rows and DocType definitions."""
import argparse
from collections import Counter
from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import unicodedata


OWNERS = {
    "navari": {
        "Weight Record":"livestock-core","Weight Capture":"livestock-core",
        "Offspring Record":"livestock-core","Breeding Record":"livestock-core","Veterinary Diagnosis":"livestock-core",
        "Livestock Event":"livestock-core","Feed Formula":"supply-service",
    },
    "rancher": {
        "Cattle":"livestock-core","Paddock":"livestock-core","Weight Record":"livestock-core",
        "Calving Event":"livestock-core","Health Treatment":"livestock-core","Cattle Movement":"livestock-core",
        "Milk Production Entry":"livestock-core","Cattle Sale":"economics-service","Milk Sale":"economics-service",
        "Farm Payment":"economics-service",
    },
}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read_definitions(root):
    definitions={}
    for path in sorted(root.glob("**/doctype/*/*.json")):
        if path.parent.name != path.stem:
            continue
        raw=path.read_bytes()
        doc=json.loads(raw)
        if isinstance(doc,dict) and doc.get("doctype")=="DocType":
            name=doc["name"]
            if name in definitions:
                raise ValueError("Ambiguous duplicate DocType definition.")
            definitions[name]=(doc,digest(raw))
    if not definitions:
        raise ValueError("No Frappe DocType definitions found.")
    return definitions


def reconcile(product, source_tree, export, tenant, farm):
    if product not in OWNERS or not tenant.strip() or not farm.strip():
        raise ValueError("Choose a supported source product and explicit tenant/farm scope.")
    raw=Path(export).read_bytes()
    data=json.loads(raw,parse_float=Decimal)
    keys={"version","source_system","source_instance","tenant_id","farm_id","source_checkpoint","rows"}
    if (not isinstance(data,dict) or set(data)!=keys or data["version"]!=1 or data["source_system"]!=product
        or (data["tenant_id"],data["farm_id"])!=(tenant,farm) or not isinstance(data["rows"],list)
        or not all(isinstance(data[k],str) and data[k].strip() for k in ("source_instance","source_checkpoint"))):
        raise ValueError("Export requires a versioned, explicitly scoped envelope with source checkpoint.")
    docs=read_definitions(Path(source_tree))
    rows=data["rows"]
    if any(not isinstance(row,dict) or not all(isinstance(row.get(k),str) and row[k] for k in ("doctype","name")) for row in rows):
        raise ValueError("Each row requires a source DocType and record name.")
    identities=Counter((row["doctype"],row["name"]) for row in rows)
    def tag(row):
        return unicodedata.normalize("NFKC",str(row.get("tag_number") or "")).strip().casefold()
    tags=Counter(tag(row) for row in rows if row["doctype"]=="Cattle" and tag(row))
    results=[]
    for row in rows:
        kind,old_id=row["doctype"],row["name"]
        issues=set()
        owner=OWNERS[product].get(kind)
        if kind not in docs:issues.add("MISSING_SOURCE_DOCTYPE")
        if not owner:issues.add("TARGET_OWNER_UNMAPPED")
        if identities[kind,old_id]>1:issues.add("DUPLICATE_SOURCE_ID")
        if any(row.get(k,v)!=v for k,v in (("tenant_id",tenant),("farm_id",farm))):
            issues.add("SCOPE_MISMATCH")
        if row.get("docstatus")==2:issues.add("CANCELLED_RECORD_REQUIRES_HISTORY")
        if kind=="Cattle":
            if not tag(row):issues.add("MISSING_TAG")
            elif tags[tag(row)]>1:issues.add("DUPLICATE_NORMALIZED_TAG")
            if row.get("dob_estimated"):issues.add("ESTIMATED_BIRTH_REQUIRES_BOUNDS_AND_SOURCE")
        if product=="navari" and kind=="Weight Record":
            issues.add("WEIGHT_UNIT_REQUIRES_SOURCE_CONFIRMATION")
            if not row.get("serial_no"):issues.add("BATCH_OR_SAMPLE_MEASUREMENT")
        fields=docs.get(kind,({},None))[0].get("fields",[])
        for field in fields:
            key=field["fieldname"]
            value=row.get(key)
            if value is None or value=="":
                if field.get("reqd"):issues.add("MISSING_REQUIRED_FIELD:"+key)
                continue
            if field.get("fieldtype")=="Link" and (field.get("options"),str(value)) not in identities:
                issues.add("UNRESOLVED_REFERENCE:"+key)
            if field.get("fieldtype")=="Table":
                if not isinstance(value,list):issues.add("INVALID_CHILD_TABLE:"+key)
                elif value:issues.add("CHILD_TABLE_REQUIRES_RECONCILIATION:"+key)
            if field.get("fieldtype")=="Date":
                try:date.fromisoformat(value)
                except (ValueError,TypeError):issues.add("INVALID_DATE:"+key)
        if owner=="economics-service":issues.add("LEDGER_OWNER_RECONCILIATION_REQUIRED")
        canonical=json.dumps(row,ensure_ascii=False,sort_keys=True,separators=(",",":"),default=lambda value: {"$source_decimal":str(value)})
        results.append({"doctype":kind,"old_id":old_id,"candidate_owner":owner,
                        "source_fact_sha256":digest(canonical.encode()),"issues":sorted(issues)})
    return {"format":1,"operation":"read_only_dry_run","source_system":product,
            "source_instance":data["source_instance"],"source_checkpoint":data["source_checkpoint"],
            "tenant_id":tenant,"farm_id":farm,"source_export_sha256":digest(raw),
            "source_definitions_sha256":{k:docs[k][1] for k in sorted({r["doctype"] for r in rows}&docs.keys())},
            "source_count":len(rows),"counts_by_doctype":dict(Counter(r["doctype"] for r in rows)),
            "rows_requiring_review":sum(bool(r["issues"]) for r in results),"rows":results,
            "writes":0,"cutover_approved":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product",choices=sorted(OWNERS),required=True)
    parser.add_argument("--source-tree",type=Path,required=True)
    parser.add_argument("--export",type=Path,required=True)
    parser.add_argument("--tenant",required=True)
    parser.add_argument("--farm",required=True)
    parser.add_argument("--report",type=Path,required=True)
    args=parser.parse_args()
    result=reconcile(args.product,args.source_tree,args.export,args.tenant,args.farm)
    import os
    with os.fdopen(os.open(args.report,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as out:
        json.dump(result,out,ensure_ascii=False,indent=2,sort_keys=True)
        out.write("\n")


if __name__=="__main__":
    main()
