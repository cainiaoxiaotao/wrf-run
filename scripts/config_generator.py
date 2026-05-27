#!/usr/bin/env python3
"""Generate WRF/WPS namelist files from user parameters + templates.

Usage:
    from config_generator import generate_namelists

    result = generate_namelists(params, template_dir="/path/to/templates")
    print(result["namelist_wps"])
    print(result["namelist_input"])
"""

from __future__ import annotations

import math, re
from datetime import datetime
from pathlib import Path
from typing import Any


def generate_namelists(
    params: dict,
    template_dir: str = "",
    output_dir: str = "",
) -> dict:
    """Generate namelist.wps and namelist.input.

    Args:
        params: user-provided simulation parameters (see _DEFAULTS for keys)
        template_dir: path to directory containing .tmpl files
        output_dir: if set, write namelist.* files here

    Returns:
        {"namelist_wps": str, "namelist_input": str, "files": [paths]}
    """
    tdir = Path(template_dir) if template_dir else _default_template_dir()

    # Merge params with defaults
    p = dict(_DEFAULTS, **params)

    # Derive computed values
    derived = _derive(p)

    # Build variable dict for template substitution
    vars_dict = _build_vars(p, derived)

    # Render templates
    wps = _render(tdir / "namelist.wps.tmpl", vars_dict, _FALLBACK_WPS)
    inp = _render(tdir / "namelist.input.tmpl", vars_dict, _FALLBACK_INPUT)

    files = []
    if output_dir:
        odir = Path(output_dir)
        odir.mkdir(parents=True, exist_ok=True)
        (odir / "namelist.wps").write_text(wps)
        (odir / "namelist.input").write_text(inp)
        files = [str(odir / "namelist.wps"), str(odir / "namelist.input")]

    return {"namelist_wps": wps, "namelist_input": inp, "files": files}


# ── Defaults ────────────────────────────────────────────────────────────

_DEFAULTS = {
    # Time
    "simulation_start": "2025-01-08 00:00:00",
    "simulation_end": "2025-01-08 03:00:00",
    "interval_seconds": 3600,
    "history_interval": 60,
    "frames_per_outfile": 1440,
    # Domain
    "max_dom": 4,
    "e_we": [91, 91, 91, 91],
    "e_sn": [91, 91, 91, 91],
    "e_vert": [45, 45, 45, 45],
    "dx": [27000, 9000, 3000, 1000],
    "dy": [27000, 9000, 3000, 1000],
    "parent_id": [1, 1, 2, 3],
    "parent_grid_ratio": [1, 3, 3, 3],
    "i_parent_start": [1, 31, 31, 31],
    "j_parent_start": [1, 31, 31, 31],
    "time_step": 60,
    "dzbot": 20.0,
    "dzstretch_s": 1.2,
    "p_top_requested": 5000,
    "num_metgrid_levels": 38,
    "num_metgrid_soil_levels": 4,
    # Physics
    "mp_physics": [6, 6, 6, 6],
    "cu_physics": [0, 0, 0, 0],
    "ra_lw_physics": [4, 4, 4, 4],
    "ra_sw_physics": [4, 4, 4, 4],
    "bl_pbl_physics": [2, 2, 2, 2],
    "sf_sfclay_physics": [2, 2, 2, 2],
    "sf_surface_physics": [2, 2, 2, 2],
    "sf_urban_physics": [1, 1, 1, 1],
    "radt": [1, 1, 1, 1],
    "bldt": [0, 0, 0, 0],
    "cudt": [0, 0, 0, 0],
    "icloud": 1,
    "num_land_cat": 21,
    # Dynamics
    "diff_opt": [2, 2, 2, 2],
    "km_opt": [4, 4, 4, 4],
    "diff_6th_opt": [0, 0, 0, 0],
    "diff_6th_factor": [0.12, 0.12, 0.12, 0.12],
    "damp_opt": 3,
    "zdamp": [5000, 5000, 5000, 5000],
    "dampcoef": [0.2, 0.2, 0.2, 0.2],
    "khdif": [0, 0, 0, 0],
    "kvdif": [0, 0, 0, 0],
    "moist_adv_opt": [1, 1, 1, 1],
    "scalar_adv_opt": [1, 1, 1, 1],
    "non_hydrostatic": True,
    # WPS
    "map_proj": "lambert",
    "ref_lat": 30.714,
    "ref_lon": 103.85,
    "truelat1": 30.714,
    "truelat2": 30.714,
    "stand_lon": 103.85,
    "geog_data_path": "",
    "geog_data_res": "default",
    # I/O
    "io_form_history": 1,
    "io_form_restart": 2,
    "io_form_input": 2,
    "io_form_boundary": 2,
}


# ── Derivation ──────────────────────────────────────────────────────────

def _derive(p: dict) -> dict:
    start = _parse_dt(p["simulation_start"])
    end = _parse_dt(p["simulation_end"])
    secs = int((end - start).total_seconds())
    return {
        "run_days": secs // 86400,
        "run_hours": (secs % 86400) // 3600,
        "run_minutes": (secs % 3600) // 60,
        "start_year": [start.year] * p["max_dom"],
        "start_month": [start.month] * p["max_dom"],
        "start_day": [start.day] * p["max_dom"],
        "start_hour": [start.hour] * p["max_dom"],
        "end_year": [end.year] * p["max_dom"],
        "end_month": [end.month] * p["max_dom"],
        "end_day": [end.day] * p["max_dom"],
        "end_hour": [end.hour] * p["max_dom"],
    }


# ── Variable Dict Builder ───────────────────────────────────────────────

def _build_vars(p: dict, d: dict) -> dict[str, str]:
    md = p["max_dom"]

    def il(vals, pad=None):
        if not isinstance(vals, list): vals = [vals] * md
        vals = vals[:md]
        return ", ".join(f"{v:0{pad}d}" if pad else str(v) for v in vals)

    def fl(vals, prec=3):
        if not isinstance(vals, list): vals = [vals] * md
        vals = vals[:md]
        return ", ".join(_fmt_float(v, prec) for v in vals)

    def bl(vals):
        if not isinstance(vals, list): vals = [vals] * md
        vals = vals[:md]
        return ", ".join(".true." if v else ".false." for v in vals)

    def ff(v, prec=3): return _fmt_float(v, prec)

    def ql(vals):
        if not isinstance(vals, list): vals = [vals] * md
        return ", ".join(f"'{v}'" for v in vals[:md])

    # WPS datetimes
    def wps_dt(dt): return dt.strftime("%Y-%m-%d_%H:%M:%S")
    start_dt = _parse_dt(p["simulation_start"])
    end_dt = _parse_dt(p["simulation_end"])

    return {
        # time_control
        "run_days": str(d["run_days"]),
        "run_hours": str(d["run_hours"]),
        "run_minutes": str(d.get("run_minutes", 0)),
        "start_year": il(d["start_year"]),
        "start_month": il(d["start_month"], pad=2),
        "start_day": il(d["start_day"], pad=2),
        "start_hour": il(d["start_hour"], pad=2),
        "end_year": il(d["end_year"]),
        "end_month": il(d["end_month"], pad=2),
        "end_day": il(d["end_day"], pad=2),
        "end_hour": il(d["end_hour"], pad=2),
        "interval_seconds": str(p["interval_seconds"]),
        "input_from_file": bl(True),
        "history_interval": il(p["history_interval"]),
        "frames_per_outfile": il(p["frames_per_outfile"]),
        "restart_interval": str(p["interval_seconds"]),
        "io_form_history": str(p["io_form_history"]),
        "io_form_restart": str(p["io_form_restart"]),
        "io_form_input": str(p["io_form_input"]),
        "io_form_boundary": str(p["io_form_boundary"]),
        # domains
        "time_step": str(p["time_step"]),
        "i_parent_start": il(p["i_parent_start"]),
        "j_parent_start": il(p["j_parent_start"]),
        "e_we": il(p["e_we"]),
        "e_sn": il(p["e_sn"]),
        "max_dom": str(md),
        "e_vert": il(p["e_vert"]),
        "dzbot": ff(p["dzbot"], 1),
        "dzstretch_s": ff(p["dzstretch_s"], 2),
        "p_top_requested": str(p["p_top_requested"]),
        "num_metgrid_levels": str(p["num_metgrid_levels"]),
        "num_metgrid_soil_levels": str(p["num_metgrid_soil_levels"]),
        "dx": il(p["dx"]),
        "dy": il(p["dy"]),
        "grid_id": il(list(range(1, md + 1))),
        "parent_id": il(p["parent_id"]),
        "parent_grid_ratio": il(p["parent_grid_ratio"]),
        "parent_time_step_ratio": il(p["parent_grid_ratio"]),
        # physics
        "mp_physics": il(p["mp_physics"]),
        "cu_physics": il(p["cu_physics"]),
        "ra_lw_physics": il(p["ra_lw_physics"]),
        "ra_sw_physics": il(p["ra_sw_physics"]),
        "bl_pbl_physics": il(p["bl_pbl_physics"]),
        "sf_sfclay_physics": il(p["sf_sfclay_physics"]),
        "sf_surface_physics": il(p["sf_surface_physics"]),
        "sf_urban_physics": il(p["sf_urban_physics"]),
        "radt": il(p["radt"]),
        "bldt": il(p["bldt"]),
        "cudt": il(p["cudt"]),
        "icloud": str(p["icloud"]),
        "num_land_cat": str(p["num_land_cat"]),
        # dynamics
        "diff_opt": il(p["diff_opt"]),
        "km_opt": il(p["km_opt"]),
        "diff_6th_opt": il(p["diff_6th_opt"]),
        "diff_6th_factor": fl(p["diff_6th_factor"], 2),
        "damp_opt": str(p["damp_opt"]),
        "zdamp": fl(p["zdamp"], 1),
        "dampcoef": fl(p["dampcoef"], 1),
        "khdif": il(p["khdif"]),
        "kvdif": il(p["kvdif"]),
        "non_hydrostatic": bl(p["non_hydrostatic"]),
        "moist_adv_opt": il(p["moist_adv_opt"]),
        "scalar_adv_opt": il(p["scalar_adv_opt"]),
        # wps
        "start_date": ql([wps_dt(start_dt)]),
        "end_date": ql([wps_dt(end_dt)]),
        "geog_data_res": ql([p["geog_data_res"]]),
        "dx_wps": str(p["dx"][0] if isinstance(p["dx"], list) else p["dx"]),
        "dy_wps": str(p["dy"][0] if isinstance(p["dy"], list) else p["dy"]),
        "map_proj": p["map_proj"],
        "ref_lat": ff(p["ref_lat"]),
        "ref_lon": ff(p["ref_lon"]),
        "truelat1": ff(p["truelat1"]),
        "truelat2": ff(p["truelat2"]),
        "stand_lon": ff(p["stand_lon"]),
        "geog_data_path": p["geog_data_path"],
    }


# ── Template Helpers ────────────────────────────────────────────────────

def _default_template_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "config" / "templates"


def _render(tmpl_path: Path, vars_dict: dict, fallback: str) -> str:
    if tmpl_path.exists():
        template = tmpl_path.read_text(encoding="utf-8")
    else:
        template = fallback
    result = template
    unresolved = []
    for var_name, var_value in vars_dict.items():
        placeholder = "{{ " + var_name + " }}"
        if placeholder in result:
            result = result.replace(placeholder, str(var_value))
        else:
            # Try compact version
            compact = "{{ " + var_name + " }}"
            result = result.replace(placeholder, str(var_value))
    # Check for unresolved
    remaining = re.findall(r'\{\{\s*(\w+)\s*\}\}', result)
    if remaining:
        import sys
        print(f"[config_generator] WARNING: unresolved placeholders: {remaining}", file=sys.stderr)
    return result


def _parse_dt(value: str) -> datetime:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try: return datetime.strptime(value, fmt)
        except ValueError: continue
    raise ValueError(f"Unsupported datetime format: {value}")


def _fmt_float(value: float, precision: int = 3) -> str:
    text = f"{value:.{precision}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


# ── Fallback Templates ──────────────────────────────────────────────────

_FALLBACK_WPS = """\
&share
 wrf_core             = 'ARW'
 max_dom              = {{ max_dom }}
 start_date           = {{ start_date }}
 end_date             = {{ end_date }}
 interval_seconds     = {{ interval_seconds }}
 io_form_geogrid      = 2
/
&geogrid
 parent_id            = {{ parent_id }}
 parent_grid_ratio    = {{ parent_grid_ratio }}
 i_parent_start       = {{ i_parent_start }}
 j_parent_start       = {{ j_parent_start }}
 e_we                 = {{ e_we }}
 e_sn                 = {{ e_sn }}
 geog_data_res        = {{ geog_data_res }}
 dx                   = {{ dx_wps }}
 dy                   = {{ dy_wps }}
 map_proj             = '{{ map_proj }}'
 ref_lat              = {{ ref_lat }}
 ref_lon              = {{ ref_lon }}
 truelat1             = {{ truelat1 }}
 truelat2             = {{ truelat2 }}
 stand_lon            = {{ stand_lon }}
 geog_data_path       = '{{ geog_data_path }}'
/
&ungrib
 out_format           = 'WPS'
 prefix               = 'FILE'
/
&metgrid
 fg_name              = 'FILE'
 io_form_metgrid      = 2
/
"""

_FALLBACK_INPUT = """\
&time_control
 run_days                            = {{ run_days }},
 run_hours                           = {{ run_hours }},
 run_minutes                         = {{ run_minutes }},
 run_seconds                         = 0,
 start_year                          = {{ start_year }},
 start_month                         = {{ start_month }},
 start_day                           = {{ start_day }},
 start_hour                          = {{ start_hour }},
 end_year                            = {{ end_year }},
 end_month                           = {{ end_month }},
 end_day                             = {{ end_day }},
 end_hour                            = {{ end_hour }},
 interval_seconds                    = {{ interval_seconds }},
 input_from_file                     = {{ input_from_file }},
 history_interval                    = {{ history_interval }},
 frames_per_outfile                  = {{ frames_per_outfile }},
 restart                             = .false.,
 restart_interval                    = {{ restart_interval }},
 io_form_history                     = {{ io_form_history }},
 io_form_restart                     = {{ io_form_restart }},
 io_form_input                       = {{ io_form_input }},
 io_form_boundary                    = {{ io_form_boundary }}
/
&domains
 time_step                           = {{ time_step }},
 i_parent_start                      = {{ i_parent_start }},
 j_parent_start                      = {{ j_parent_start }},
 e_we                                = {{ e_we }},
 e_sn                                = {{ e_sn }},
 max_dom                             = {{ max_dom }},
 e_vert                              = {{ e_vert }},
 dzbot                               = {{ dzbot }},
 dzstretch_s                         = {{ dzstretch_s }},
 p_top_requested                     = {{ p_top_requested }},
 num_metgrid_levels                  = {{ num_metgrid_levels }},
 num_metgrid_soil_levels             = {{ num_metgrid_soil_levels }},
 dx                                  = {{ dx }},
 dy                                  = {{ dy }},
 grid_id                             = {{ grid_id }},
 parent_id                           = {{ parent_id }},
 parent_grid_ratio                   = {{ parent_grid_ratio }},
 parent_time_step_ratio              = {{ parent_time_step_ratio }},
 feedback                            = 1,
 smooth_option                       = 0
/
&physics
 mp_physics                          = {{ mp_physics }},
 cu_physics                          = {{ cu_physics }},
 ra_lw_physics                       = {{ ra_lw_physics }},
 ra_sw_physics                       = {{ ra_sw_physics }},
 bl_pbl_physics                      = {{ bl_pbl_physics }},
 sf_sfclay_physics                   = {{ sf_sfclay_physics }},
 sf_surface_physics                  = {{ sf_surface_physics }},
 radt                                = {{ radt }},
 bldt                                = {{ bldt }},
 cudt                                = {{ cudt }},
 icloud                              = {{ icloud }},
 num_land_cat                        = {{ num_land_cat }},
 sf_urban_physics                    = {{ sf_urban_physics }}
/
&fdda /
&dynamics
 hybrid_opt                          = 2,
 w_damping                           = 0,
 diff_opt                            = {{ diff_opt }},
 km_opt                              = {{ km_opt }},
 diff_6th_opt                        = {{ diff_6th_opt }},
 diff_6th_factor                     = {{ diff_6th_factor }},
 base_temp                           = 290.,
 damp_opt                            = {{ damp_opt }},
 zdamp                               = {{ zdamp }},
 dampcoef                            = {{ dampcoef }},
 khdif                               = {{ khdif }},
 kvdif                               = {{ kvdif }},
 non_hydrostatic                     = {{ non_hydrostatic }},
 moist_adv_opt                       = {{ moist_adv_opt }},
 scalar_adv_opt                      = {{ scalar_adv_opt }}
/
&bdy_control
 spec_bdy_width                      = 5,
 specified                           = .true.
/
&namelist_quilt
 nio_tasks_per_group                 = 0,
 nio_groups                          = 1,
/
"""
