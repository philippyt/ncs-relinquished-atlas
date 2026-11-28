import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
import polars as pl

ROOT = Path(r"C:\Users\philip\Documents\ncs-relinquished-atlas")
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "analyses"))

from loader import DEFAULT_FACTPAGES_WELLS, deduplicate_records, load_raw_records
import track4_dhi_plays_and_llm_consistency as t4
from track6_production_audit import (
    build_prospect_feature_maps,
    build_unit_to_period,
    build_well_penetrated_periods,
    geom_bbox,
    haversine_km,
    norm_period,
    pip_geom,
)
import track8_inference_and_rerisk as t8

OUT_DHI = ROOT / "reports" / "prospect_dhi_table.csv"
OUT_WELLS = ROOT / "reports" / "wildcats_398_table.csv"
INV_CSV = ROOT / "reports" / "open_acreage_inventory.csv"


def export_dhi_table(kept_json: dict, kept_geo: dict, wells_df: pl.DataFrame) -> dict:
    open_pids = set()
    if INV_CSV.exists():
        with INV_CSV.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                open_pids.add(r["prospect_id"])

    rows = []
    for stem, rec in kept_json.items():
        for p in rec.get("prospects") or []:
            if isinstance(p, dict):
                rows.append(t4.extract_prospect_summary(stem, rec, p))

    t4.attach_factpages_wells(rows, kept_geo, wells_df)

    fieldnames = [
        "prospect_id",
        "licence_id",
        "name",
        "basin",
        "report_year",
        "classification",
        "status_at_report",
        "in_open_inventory_227",
        "period",
        "crest_depth_m",
        "closure_area_km2",
        "poly_area_km2",
        "pg",
        "pg_before_dhi",
        "vol_mean_msmo3",
        "dhi_assessed",
        "dhi_observed",
        "dhi_support",
        "dhi_category",
        "dhi_types",
        "dhi_methods",
        "dhi_has_uplift",
        "dhi_csem_anomaly",
        "any_drilled",
        "any_discovery",
        "any_shows_only",
        "any_gas_only",
        "report_drilled",
        "report_discovery",
        "fp_drilled",
        "fp_discovery",
        "post_redrilled",
        "post_redrill_discovery",
        "report_drill_wells",
        "fp_wells_all",
    ]

    with OUT_DHI.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow(
                {
                    "prospect_id": r["prospect_id"],
                    "licence_id": r["licence_id"],
                    "name": r["name"],
                    "basin": r["basin"],
                    "report_year": r["report_year"],
                    "classification": r["classification"],
                    "status_at_report": r["status_at_report"],
                    "in_open_inventory_227": r["prospect_id"] in open_pids,
                    "period": r["period"],
                    "crest_depth_m": r["crest_depth_m"],
                    "closure_area_km2": r["closure_area_km2"],
                    "poly_area_km2": round(r["poly_area_km2"], 2) if r["poly_area_km2"] is not None else "",
                    "pg": r["pg"],
                    "pg_before_dhi": r["pg_before_dhi"],
                    "vol_mean_msmo3": r["vol_mean_msmo3"],
                    "dhi_assessed": r["dhi_assessed"],
                    "dhi_observed": r["dhi_observed"],
                    "dhi_support": r["dhi_support"],
                    "dhi_category": r["dhi_category"],
                    "dhi_types": "; ".join(r["dhi_types"]),
                    "dhi_methods": "; ".join(r["dhi_methods"]),
                    "dhi_has_uplift": r["dhi_has_uplift"],
                    "dhi_csem_anomaly": r["dhi_csem_anomaly"],
                    "any_drilled": r["any_drilled"],
                    "any_discovery": r["any_discovery"],
                    "any_shows_only": r["any_shows_only"],
                    "any_gas_only": r["any_gas_only"],
                    "report_drilled": r["report_drilled"],
                    "report_discovery": r["report_discovery"],
                    "fp_drilled": r["fp_drilled"],
                    "fp_discovery": r["fp_discovery"],
                    "post_redrilled": r["post_redrilled"],
                    "post_redrill_discovery": r["post_redrill_discovery"],
                    "report_drill_wells": "; ".join(r["report_drill_wells"]),
                    "fp_wells_all": "; ".join(x["well"] for x in r["fp_wells_all"]),
                }
            )

    pos_drilled = [r for r in rows if r["dhi_category"] == "positive_dhi" and r["any_drilled"]]
    neg_drilled = [r for r in rows if r["dhi_category"] == "negative_or_no_dhi" and r["any_drilled"]]
    return {
        "total_prospects": len(rows),
        "in_open_inventory_227_matched": sum(1 for r in rows if r["prospect_id"] in open_pids),
        "positive_dhi_drilled": len(pos_drilled),
        "positive_dhi_disc": sum(1 for r in pos_drilled if r["any_discovery"]),
        "negative_dhi_drilled": len(neg_drilled),
        "negative_dhi_disc": sum(1 for r in neg_drilled if r["any_discovery"]),
    }


def export_wildcats_398_table(
    kept_json: dict,
    kept_geo: dict,
    wells_df: pl.DataFrame,
    sodir: dict,
    feat_to_prospect: dict,
    well_periods: dict,
) -> dict:
    disc_df = sodir["disc"]
    disc_res = sodir["disc_res"]
    fld_res = sodir["field_res"]

    latest_fld = (
        fld_res.sort("fldVersion", descending=True)
        .unique(subset=["fldName"], keep="first")
        .select(["fldName", "fldRecoverableOE"])
    )
    fld_oe = {r["fldName"]: float(r["fldRecoverableOE"]) for r in latest_fld.drop_nulls().iter_rows(named=True)}
    dsc_oe = {r["dscName"]: float(r["dscRecoverableOe"]) for r in disc_res.select(["dscName", "dscRecoverableOe"]).drop_nulls().iter_rows(named=True)}

    commercial_statuses = {
        "PRODUCING",
        "APPROVED FOR PRODUCTION",
        "PLANNING PHASE",
        "DEVELOPMENT LIKELY",
        "PRODUCTION IS LIKELY, BUT UNCLARIFIED",
        "INCLUDED IN OTHER DISCOVERY",
    }

    well_disc_meta = {}
    for r in disc_df.iter_rows(named=True):
        wn = r.get("wlbName")
        if not wn:
            continue
        dn, fn = r.get("dscName"), r.get("fldName")
        st = str(r.get("dscCurrentActivityStatus") or "").strip().upper()
        oe = dsc_oe.get(dn)
        if oe is None and fn in fld_oe:
            oe = fld_oe[fn]
        well_disc_meta[wn] = {
            "oe": oe,
            "is_commercial": bool(fn) or (st in commercial_statuses),
            "discovery": dn or "",
            "field": fn or "",
        }

    wc = (
        wells_df.filter(pl.col("wlbPurpose").str.to_uppercase() == "WILDCAT")
        .filter(pl.col("wlbCompletionYear").is_not_null() & (pl.col("wlbCompletionYear") > 0))
        .filter(
            ~pl.col("wlbStatus")
            .fill_null("")
            .str.to_uppercase()
            .is_in(["JUNKED", "WILL NEVER BE DRILLED", "DRILLING", "PREDRILLED"])
        )
        .filter(
            pl.col("wlbContent").is_not_null()
            & (pl.col("wlbContent").str.strip_chars() != "")
            & (pl.col("wlbContent").str.to_uppercase() != "NOT APPLICABLE")
        )
        .with_columns(
            (
                pl.col("wlbContent").fill_null("").str.to_uppercase().str.contains("OIL|GAS|COND")
                & ~pl.col("wlbContent").fill_null("").str.to_uppercase().str.contains("SHOW")
            ).alias("is_disc")
        )
    )

    parent_shelf = {}
    for row in wc.to_dicts():
        pw = str(row["wlbWell"] or row["wlbWellboreName"]).strip()
        yr = int(row["wlbCompletionYear"])
        eyr = int(row["wlbEntryYear"]) if row.get("wlbEntryYear") and int(row["wlbEntryYear"]) > 0 else yr
        area = str(row["wlbMainArea"] or "UNKNOWN").strip().upper()
        disc = bool(row["is_disc"])
        lon, lat = row["wlbEwDecDeg"], row["wlbNsDecDeg"]
        wname = str(row["wlbWellboreName"]).strip()
        dmeta = well_disc_meta.get(wname, {})
        oe = dmeta.get("oe")
        is_comm = bool(dmeta.get("is_commercial")) or bool(row.get("wlbField"))
        op = t8.norm_operator(row.get("wlbDrillingOperator"))
        raw_op = str(row.get("wlbDrillingOperator") or "").strip()
        prl = str(row.get("wlbProductionLicence") or "").strip()
        hc_ages = {norm_period(row.get(c)) for c in ("wlbAgeWithHc1", "wlbAgeWithHc2", "wlbAgeWithHc3")} - {None}
        td_age = norm_period(row.get("wlbAgeAtTd"))
        ft_pers = set(well_periods.get(wname, set()))
        content = str(row.get("wlbContent") or "").strip()
        status = str(row.get("wlbStatus") or "").strip()
        dname = dmeta.get("discovery") or str(row.get("wlbDiscovery") or "").strip()
        fname = dmeta.get("field") or str(row.get("wlbField") or "").strip()

        if pw not in parent_shelf:
            parent_shelf[pw] = {
                "year": yr,
                "entry_year": eyr,
                "area": area,
                "is_disc": disc,
                "oe": oe,
                "is_comm": is_comm,
                "lon": lon,
                "lat": lat,
                "operator": op,
                "raw_operator": raw_op,
                "licence": prl,
                "hc_ages": hc_ages,
                "td_age": td_age,
                "ft_pers": ft_pers,
                "wellbores": [wname],
                "contents": [content] if content else [],
                "statuses": [status] if status else [],
                "discovery_name": dname,
                "field_name": fname,
            }
        else:
            p = parent_shelf[pw]
            p["is_disc"] = p["is_disc"] or disc
            p["is_comm"] = p["is_comm"] or is_comm
            if oe is not None and (p["oe"] is None or oe > p["oe"]):
                p["oe"] = oe
            p["year"] = min(p["year"], yr)
            p["hc_ages"] |= hc_ages
            p["ft_pers"] |= ft_pers
            if not p["td_age"] and td_age:
                p["td_age"] = td_age
            if wname not in p["wellbores"]:
                p["wellbores"].append(wname)
            if content and content not in p["contents"]:
                p["contents"].append(content)
            if status and status not in p["statuses"]:
                p["statuses"].append(status)
            if not p["discovery_name"] and dname:
                p["discovery_name"] = dname
            if not p["field_name"] and fname:
                p["field_name"] = fname

    lic_members = t8.build_incumbent_lookup(sodir)
    prior_discs = [
        (info["year"], float(info["lon"]), float(info["lat"]), info["licence"])
        for info in parent_shelf.values()
        if info["is_disc"] and info["year"] > 0 and info["lon"] is not None and info["lat"] is not None
    ]
    for pw, info in parent_shelf.items():
        if info["lon"] is None or info["lat"] is None or info["year"] <= 0:
            info["dist_km"] = None
            info["incumbent"] = 0
            continue
        best_d, best_lic = 1e9, ""
        for dy, dlon, dlat, dlic in prior_discs:
            if dy < info["year"]:
                d = haversine_km(float(info["lon"]), float(info["lat"]), dlon, dlat)
                if d < best_d:
                    best_d, best_lic = d, dlic
        info["dist_km"] = round(best_d, 2) if best_d < 1e8 else None
        spud_y = info["entry_year"] if info["entry_year"] > 0 else info["year"]
        inc = 0
        if best_lic and best_lic in lic_members:
            for mop, y0, y1 in lic_members[best_lic]:
                if mop == info["operator"] and y0 <= spud_y <= y1:
                    inc = 1
                    break
        info["incumbent"] = inc

    wildcats = wc.drop_nulls(subset=["wlbEwDecDeg", "wlbNsDecDeg"]).to_dicts()
    redrill_matches = {}
    for stem, rec in kept_json.items():
        rdate = str((rec.get("document") or {}).get("date") or "")
        if len(rdate) < 4 or not rdate[:4].isdigit():
            continue
        ryear = int(rdate[:4])
        rlic = str((rec.get("licence") or {}).get("licence_id") or stem)
        for feat in (kept_geo.get(stem) or {}).get("features") or []:
            props = feat.get("properties") or {}
            geom = feat.get("geometry")
            if props.get("layer") not in ("prospect", "lead") or not geom or geom.get("type") not in ("Polygon", "MultiPolygon"):
                continue
            fid = str(props.get("feature_id") or feat.get("id") or "")
            pobj = feat_to_prospect.get((stem, fid)) or {}
            status = str(pobj.get("status_at_report") or "").lower()
            if any(k in status for k in ("drilled", "discovery", "dry")):
                continue
            bb = geom_bbox(geom)
            if not bb:
                continue
            minx, maxx, miny, maxy = bb
            p_periods = sorted({
                norm_period(((t.get("reservoir") or {}).get("chrono") or {}).get("period"))
                for t in (pobj.get("targets") or [])
            } - {None})
            for w in wildcats:
                if int(w["wlbCompletionYear"]) <= ryear:
                    continue
                wx, wy = float(w["wlbEwDecDeg"]), float(w["wlbNsDecDeg"])
                if minx <= wx <= maxx and miny <= wy <= maxy and pip_geom(wx, wy, geom):
                    pw = str(w.get("wlbWell") or w["wlbWellboreName"]).strip()
                    if pw not in redrill_matches or ryear > redrill_matches[pw]["ryear"]:
                        redrill_matches[pw] = {
                            "ryear": ryear,
                            "rlic": rlic,
                            "pid": str(pobj.get("prospect_id") or ""),
                            "pname": str(pobj.get("name") or props.get("name") or fid),
                            "p_periods": p_periods,
                        }

    out_rows = []
    for pw, info in sorted(parent_shelf.items(), key=lambda kv: (kv[1]["year"], kv[0])):
        if info["dist_km"] is None or info["year"] < 2013 or info["area"] not in ("NORTH SEA", "NORWEGIAN SEA", "BARENTS SEA"):
            continue
        rm = redrill_matches.get(pw)
        oe = info["oe"]
        oe_val = oe or 0.0
        if rm and rm["p_periods"]:
            target_period = "; ".join(rm["p_periods"])
        elif info["hc_ages"]:
            target_period = "; ".join(sorted(info["hc_ages"]))
        elif info["td_age"]:
            target_period = info["td_age"]
        elif info["ft_pers"]:
            target_period = "; ".join(sorted(info["ft_pers"]))
        else:
            target_period = ""

        out_rows.append(
            {
                "well_id": pw,
                "wellbore_names": "; ".join(info["wellbores"]),
                "completion_year": info["year"],
                "entry_year": info["entry_year"],
                "operator": info["raw_operator"],
                "operator_norm": info["operator"],
                "licence": info["licence"],
                "basin": info["area"],
                "quadrant": pw.split("/")[0].strip(),
                "lon": round(float(info["lon"]), 6),
                "lat": round(float(info["lat"]), 6),
                "dist_nearest_prior_disc_km": info["dist_km"],
                "incumbent": info["incumbent"],
                "is_redrill": 1 if rm else 0,
                "matched_relinq_licence": rm["rlic"] if rm else "",
                "matched_prospect_id": rm["pid"] if rm else "",
                "matched_prospect_name": rm["pname"] if rm else "",
                "matched_prospect_periods": "; ".join(rm["p_periods"]) if rm else "",
                "penetrated_periods_tops": "; ".join(sorted(info["ft_pers"])),
                "age_at_td": info["td_age"] or "",
                "hc_ages": "; ".join(sorted(info["hc_ages"])),
                "target_period": target_period,
                "content": "; ".join(info["contents"]),
                "status": "; ".join(info["statuses"]),
                "discovery_name": info["discovery_name"],
                "field_name": info["field_name"],
                "recoverable_oe_msmo3": round(oe, 3) if oe is not None else "",
                "result_technical": 1 if info["is_disc"] else 0,
                "result_material_1msmo3": 1 if (info["is_disc"] and oe_val >= 1.0) else 0,
                "result_material_3msmo3": 1 if (info["is_disc"] and oe_val >= 3.0) else 0,
                "result_material_5msmo3": 1 if (info["is_disc"] and oe_val >= 5.0) else 0,
                "result_commercial_2013_2021": (1 if (info["is_disc"] and info["is_comm"]) else 0) if info["year"] <= 2021 else "",
            }
        )

    with OUT_WELLS.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(out_rows[0].keys()))
        w.writeheader()
        w.writerows(out_rows)

    return {
        "n_wells": len(out_rows),
        "n_redrills": sum(r["is_redrill"] for r in out_rows),
        "n_tech_disc": sum(r["result_technical"] for r in out_rows),
        "n_mat3_disc": sum(r["result_material_3msmo3"] for r in out_rows),
        "n_comm_2013_2021": sum(1 for r in out_rows if r["result_commercial_2013_2021"] == 1),
        "n_2013_2021": sum(1 for r in out_rows if r["completion_year"] <= 2021),
    }


def main() -> None:
    raw_json, raw_geo = load_raw_records()
    kept_json, kept_geo, _ = deduplicate_records(raw_json, raw_geo)
    wells_df = pl.read_parquet(DEFAULT_FACTPAGES_WELLS)
    sodir = t8.load_sodir_helpers()
    unit_to_period = build_unit_to_period()
    well_periods = build_well_penetrated_periods(unit_to_period)
    feat_to_prospect, _ = build_prospect_feature_maps(kept_json, kept_geo)

    dhi_stats = export_dhi_table(kept_json, kept_geo, wells_df)
    well_stats = export_wildcats_398_table(kept_json, kept_geo, wells_df, sodir, feat_to_prospect, well_periods)
    print("DHI TABLE:", json.dumps(dhi_stats, indent=2))
    print("WILDCATS 398 TABLE:", json.dumps(well_stats, indent=2))


if __name__ == "__main__":
    main()
