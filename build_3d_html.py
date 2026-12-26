#!/usr/bin/env python3
"""
Convert 3D CAD/BIM/Mesh files (DWG, DXF, GLB, GLTF, OBJ, STL, IFC)
into a single self-contained WebGL HTML viewer matching the studio PBR format.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

if getattr(sys, "frozen", False):
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    APP_DIR = Path(sys.executable).resolve().parent
else:
    BUNDLE_DIR = Path(__file__).resolve().parent
    APP_DIR = BUNDLE_DIR

SCRIPT_DIR = APP_DIR
DEFAULT_TEMPLATE = BUNDLE_DIR / "template.html"
DEFAULT_CONFIG = APP_DIR / "config.json"
BUNDLED_DWG2DXF = BUNDLE_DIR / "tools" / "libredwg" / "dwg2dxf.exe"
LOCAL_DWG2DXF = APP_DIR / "tools" / "libredwg" / "dwg2dxf.exe"

# Fallback pleasant architectural/structural palette if a layer has no color
FALLBACK_PALETTE = [
    (0.42, 0.56, 0.72),
    (0.78, 0.46, 0.20),
    (0.58, 0.60, 0.58),
    (0.32, 0.62, 0.48),
    (0.75, 0.62, 0.30),
    (0.52, 0.46, 0.68),
    (0.72, 0.36, 0.38),
    (0.38, 0.64, 0.72),
]

# Keywords to infer metallic shading (m=1) vs matte/concrete (m=0)
CONCRETE_KEYWORDS = (
    "concrete", "conc", "foundation", "footing", "slab", "wall", "floor",
    "بتن", "فونداسیون", "دال", "دیوار", "سقف", "شالوده",
)
STEEL_KEYWORDS = (
    "steel", "beam", "column", "col", "brace", "truss", "purlin", "plate",
    "bolt", "cladding", "ridge", "rafter", "girt", "frame", "metal", "iron",
    "فولاد", "ستون", "تیر", "مهاربند", "خرپا", "ورق", "پیچ", "سوله",
)

# DXF $INSUNITS to meters multiplier
DXF_UNITS_TO_METERS = {
    1: 0.0254,       # Inches
    2: 0.3048,       # Feet
    4: 0.001,        # Millimeters
    5: 0.01,         # Centimeters
    6: 1.0,          # Meters
    14: 0.1,         # Decimeters
}


def aci_to_rgb01(aci: int) -> Tuple[float, float, float]:
    """Convert AutoCAD Color Index (1-255) to normalized RGB tuple."""
    try:
        from ezdxf.colors import aci2rgb
        if 1 <= aci <= 255:
            r, g, b = aci2rgb(aci)
            return (r / 255.0, g / 255.0, b / 255.0)
    except Exception:
        pass
    return (0.72, 0.74, 0.77)


def truecolor_to_rgb01(val: int) -> Tuple[float, float, float]:
    r = (val >> 16) & 255
    g = (val >> 8) & 255
    b = val & 255
    return (r / 255.0, g / 255.0, b / 255.0)


def balance_studio_color(rgb: Tuple[float, float, float], raw: bool = False) -> Tuple[float, float, float]:
    """Keep hue recognizable while making pure white/black and harsh CAD neons look clean on a white studio background."""
    r, g, b = [max(0.0, min(1.0, float(c))) for c in rgb]
    if raw:
        return (round(r, 3), round(g, 3), round(b, 3))

    # Pure white (e.g. AutoCAD ACI 7 / Tekla class 1 & 99) -> crisp warm concrete/steel light gray
    if r > 0.93 and g > 0.93 and b > 0.93:
        return (0.76, 0.77, 0.79)
    # Near pure black -> dark charcoal so shading & edges remain visible
    if r < 0.08 and g < 0.08 and b < 0.08:
        return (0.22, 0.24, 0.28)

    # Gently desaturate & tame extreme neon CAD brightness for studio PBR tone mapping
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    sat_keep = 0.74
    r = lum + (r - lum) * sat_keep
    g = lum + (g - lum) * sat_keep
    b = lum + (b - lum) * sat_keep

    max_c = max(r, g, b)
    if max_c > 0.84:
        factor = 0.84 / max_c
        r *= factor
        g *= factor
        b *= factor

    return (round(max(0.05, min(0.92, r)), 3),
            round(max(0.05, min(0.92, g)), 3),
            round(max(0.05, min(0.92, b)), 3))


def infer_metallic(layer_name: str, rgb: Tuple[float, float, float]) -> int:
    low = layer_name.lower()
    if any(k in low for k in CONCRETE_KEYWORDS):
        return 0
    if any(k in low for k in STEEL_KEYWORDS):
        return 1
    # Pure gray / beige / off-white tends to look better matte (concrete/plaster); colored structural classes look crisp semi-metallic
    r, g, b = rgb
    spread = max(r, g, b) - min(r, g, b)
    return 1 if spread > 0.12 else 0


class LayerAccumulator:
    """Collects raw triangles (and optional per-triangle part IDs) per layer."""

    def __init__(self, name: str):
        self.name = name
        self.verts_chunks: List[np.ndarray] = []
        self.tris_chunks: List[np.ndarray] = []
        self.part_id_chunks: List[np.ndarray] = []
        self.vert_offset: int = 0
        self.color_votes: Counter = Counter()

    def add_mesh(
        self,
        verts: np.ndarray,
        tris: np.ndarray,
        color_rgb: Optional[Tuple[float, float, float]] = None,
        part_id: int = 0,
    ) -> None:
        if len(verts) == 0 or len(tris) == 0:
            return
        v = np.asarray(verts, dtype=np.float64).reshape(-1, 3)
        t = np.asarray(tris, dtype=np.int32).reshape(-1, 3) + self.vert_offset
        self.verts_chunks.append(v)
        self.tris_chunks.append(t)
        if part_id > 0:
            self.part_id_chunks.append(np.full(len(t), part_id, dtype=np.uint16))
        else:
            self.part_id_chunks.append(np.zeros(len(t), dtype=np.uint16))
        self.vert_offset += len(v)
        if color_rgb is not None:
            key = (round(color_rgb[0], 3), round(color_rgb[1], 3), round(color_rgb[2], 3))
            self.color_votes[key] += len(t)

    def finalize_raw(self) -> Tuple[np.ndarray, np.ndarray, np.ndarray, Optional[Tuple[float, float, float]]]:
        if not self.verts_chunks:
            return np.empty((0, 3), dtype=np.float64), np.empty((0, 3), dtype=np.int32), np.empty((0,), dtype=np.uint16), None
        verts = np.vstack(self.verts_chunks)
        tris = np.vstack(self.tris_chunks)
        pids = np.concatenate(self.part_id_chunks) if self.part_id_chunks else np.zeros(len(tris), dtype=np.uint16)
        dom_color = self.color_votes.most_common(1)[0][0] if self.color_votes else None
        return verts, tris, pids, dom_color


def find_dwg_converter(custom_path: Optional[str] = None) -> Tuple[str, Path]:
    """Locate dwg2dxf (LibreDWG) or ODAFileConverter."""
    if custom_path:
        p = Path(custom_path)
        if p.exists():
            kind = "oda" if "oda" in p.name.lower() else "libredwg"
            return kind, p
        raise FileNotFoundError(f"Specified DWG converter not found: {custom_path}")

    if BUNDLED_DWG2DXF.exists():
        return "libredwg", BUNDLED_DWG2DXF
    if LOCAL_DWG2DXF.exists():
        return "libredwg", LOCAL_DWG2DXF

    which_dwg2dxf = shutil.which("dwg2dxf")
    if which_dwg2dxf:
        return "libredwg", Path(which_dwg2dxf)

    # Check common ODA File Converter locations on Windows
    for base in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")), Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))):
        oda_dir = base / "ODA"
        if oda_dir.exists():
            for exe in oda_dir.rglob("ODAFileConverter.exe"):
                return "oda", exe

    raise FileNotFoundError(
        "No DWG-to-DXF converter found. Expected LibreDWG at "
        f"{BUNDLED_DWG2DXF} or ODAFileConverter installed."
    )


def convert_dwg_to_dxf(dwg_path: Path, tmp_dir: Path, converter_override: Optional[str] = None) -> Path:
    kind, exe = find_dwg_converter(converter_override)
    out_dxf = tmp_dir / f"{dwg_path.stem}.dxf"
    print(f"[1/4] Converting DWG -> DXF using {exe.name}...")
    t0 = time.perf_counter()

    run_kwargs = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace"}
    if sys.platform == "win32":
        run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    if kind == "libredwg":
        cmd = [str(exe), "-y", "-o", str(out_dxf), str(dwg_path)]
        res = subprocess.run(cmd, **run_kwargs)
        if res.returncode != 0 or not out_dxf.exists() or out_dxf.stat().st_size == 0:
            raise RuntimeError(f"dwg2dxf failed (code {res.returncode}):\n{res.stdout}\n{res.stderr}")
    else:
        in_dir = tmp_dir / "oda_in"
        out_dir = tmp_dir / "oda_out"
        in_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dwg_path, in_dir / dwg_path.name)
        cmd = [str(exe), str(in_dir), str(out_dir), "ACAD2018", "DXF", "0", "1", "*.dwg"]
        res = subprocess.run(cmd, **run_kwargs)
        produced = list(out_dir.glob("*.dxf"))
        if not produced:
            raise RuntimeError(f"ODAFileConverter failed:\n{res.stdout}\n{res.stderr}")
        out_dxf = produced[0]

    print(f"      Converted in {time.perf_counter() - t0:.1f}s ({out_dxf.stat().st_size / (1024*1024):.1f} MB)")
    return out_dxf


def _fast_scan_dxf_stream(dxf_path: Path, collect_part_info: bool = False) -> Tuple[Optional[Dict[str, LayerAccumulator]], List[str], Optional[int]]:
    """
    Ultra-fast streaming parser for DXF files containing AcDbPolyFaceMesh & 3DFACE.
    Returns (None, ..., ...) if complex entities like INSERT/MESH/SOLID/3DSOLID are found so ezdxf fallback runs.
    """
    insunits: Optional[int] = None
    layer_table_colors: Dict[str, Tuple[float, float, float]] = {}
    layers: Dict[str, LayerAccumulator] = {}
    part_info: List[str] = [""]

    def get_layer(name: str) -> LayerAccumulator:
        if name not in layers:
            layers[name] = LayerAccumulator(name)
        return layers[name]

    def resolve_color(lyr: str, aci: Optional[int], rgb_int: Optional[int]) -> Optional[Tuple[float, float, float]]:
        if rgb_int is not None:
            return truecolor_to_rgb01(rgb_int)
        if aci is not None and 1 <= aci <= 255:
            return aci_to_rgb01(aci)
        return layer_table_colors.get(lyr)

    section = ""
    in_header_insunits = False
    in_layer_record = False
    cur_layer_rec_name = ""
    cur_layer_rec_aci: Optional[int] = None
    cur_layer_rec_rgb: Optional[int] = None

    # Entity state
    ent_type = ""
    ent_layer = "0"
    ent_aci: Optional[int] = None
    ent_rgb: Optional[int] = None
    ent_flags = 0
    ent_tekla_id = ""
    awaiting_tekla_id = False

    # Polyface accumulation
    in_polyface = False
    pf_layer = "0"
    pf_aci: Optional[int] = None
    pf_rgb: Optional[int] = None
    pf_tekla_id = ""
    pf_verts: List[Tuple[float, float, float]] = []
    pf_tris: List[Tuple[int, int, int]] = []

    # Current vertex / 3DFACE fields
    vx = vy = vz = 0.0
    v_flags = 0
    f1 = f2 = f3 = f4 = 0
    f3d = [[0.0, 0.0, 0.0] for _ in range(4)]

    def flush_vertex() -> None:
        nonlocal vx, vy, vz, v_flags, f1, f2, f3, f4
        if (v_flags & 192) == 192:
            pf_verts.append((vx, vy, vz))
        elif (v_flags & 192) == 128:
            i1, i2, i3, i4 = abs(f1) - 1, abs(f2) - 1, abs(f3) - 1, abs(f4) - 1
            nv = len(pf_verts)
            if 0 <= i1 < nv and 0 <= i2 < nv and 0 <= i3 < nv:
                if i1 != i2 and i2 != i3 and i3 != i1:
                    pf_tris.append((i1, i2, i3))
                if f4 != 0 and 0 <= i4 < nv and i4 != i3 and i4 != i1 and i4 != i2:
                    pf_tris.append((i1, i3, i4))

    def flush_polyface() -> None:
        nonlocal in_polyface
        if pf_verts and pf_tris:
            pid = 0
            if collect_part_info and len(part_info) < 65500:
                arr = np.asarray(pf_verts, dtype=np.float64)
                mn, mx = arr.min(axis=0), arr.max(axis=0)
                dx, dy, dz = mx - mn
                label = f"قطعه لایه {pf_layer}"
                fields = [label, f"لایه::{pf_layer}"]
                if pf_tekla_id:
                    fields.append(f"شناسه Tekla::{pf_tekla_id}")
                fields.append(f"ابعاد (X×Y×Z)::{dx:.1f} × {dy:.1f} × {dz:.1f}")
                part_info.append("|".join(fields))
                pid = len(part_info) - 1
            get_layer(pf_layer).add_mesh(
                np.asarray(pf_verts, dtype=np.float64),
                np.asarray(pf_tris, dtype=np.int32),
                resolve_color(pf_layer, pf_aci, pf_rgb),
                part_id=pid,
            )
        pf_verts.clear()
        pf_tris.clear()
        in_polyface = False

    def flush_3dface() -> None:
        p0, p1, p2, p3 = f3d
        verts = [p0, p1, p2]
        tris = [(0, 1, 2)]
        if p3 != p2 and p3 != p0:
            verts.append(p3)
            tris.append((0, 2, 3))
        get_layer(ent_layer).add_mesh(
            np.asarray(verts, dtype=np.float64),
            np.asarray(tris, dtype=np.int32),
            resolve_color(ent_layer, ent_aci, ent_rgb),
            part_id=0,
        )

    unsupported_found = False

    with open(dxf_path, "r", encoding="utf-8", errors="ignore") as f:
        while True:
            c_line = f.readline()
            if not c_line:
                break
            v_line = f.readline()
            if not v_line:
                break
            c = c_line.strip()
            v = v_line.strip()

            if c == "2" and section == "WAIT_SECTION_NAME":
                section = v
                continue

            if c == "0":
                if v == "SECTION":
                    section = "WAIT_SECTION_NAME"
                    continue
                if v == "ENDSEC":
                    if in_layer_record and cur_layer_rec_name:
                        col = resolve_color(cur_layer_rec_name, cur_layer_rec_aci, cur_layer_rec_rgb)
                        if col:
                            layer_table_colors[cur_layer_rec_name] = col
                        in_layer_record = False
                    if ent_type == "VERTEX" and in_polyface:
                        flush_vertex()
                    elif ent_type == "3DFACE":
                        flush_3dface()
                    if in_polyface:
                        flush_polyface()
                    section = ""
                    ent_type = ""
                    continue

                if section == "TABLES":
                    if in_layer_record and cur_layer_rec_name:
                        col = resolve_color(cur_layer_rec_name, cur_layer_rec_aci, cur_layer_rec_rgb)
                        if col:
                            layer_table_colors[cur_layer_rec_name] = col
                        in_layer_record = False
                    if v == "LAYER":
                        in_layer_record = True
                        cur_layer_rec_name = ""
                        cur_layer_rec_aci = None
                        cur_layer_rec_rgb = None
                    continue

                if section == "ENTITIES":
                    # Finish previous entity
                    if ent_type == "POLYLINE":
                        if ent_flags & 64:
                            in_polyface = True
                            pf_layer = ent_layer
                            pf_aci = ent_aci
                            pf_rgb = ent_rgb
                            pf_tekla_id = ent_tekla_id
                            pf_verts.clear()
                            pf_tris.clear()
                        elif ent_flags & 16:
                            # Polygon mesh -> let ezdxf handle cleanly
                            unsupported_found = True
                            break
                    elif ent_type == "VERTEX" and in_polyface:
                        flush_vertex()
                    elif ent_type == "3DFACE":
                        flush_3dface()

                    if v == "SEQEND":
                        if in_polyface:
                            flush_polyface()
                        ent_type = ""
                        continue

                    if v in ("INSERT", "MESH", "SOLID", "3DSOLID", "BODY", "SURFACE"):
                        unsupported_found = True
                        break

                    ent_type = v
                    if v == "POLYLINE":
                        ent_layer = "0"
                        ent_aci = None
                        ent_rgb = None
                        ent_flags = 0
                        ent_tekla_id = ""
                        awaiting_tekla_id = False
                    elif v == "VERTEX":
                        vx = vy = vz = 0.0
                        v_flags = 0
                        f1 = f2 = f3 = f4 = 0
                    elif v == "3DFACE":
                        ent_layer = "0"
                        ent_aci = None
                        ent_rgb = None
                        f3d = [[0.0, 0.0, 0.0] for _ in range(4)]
                    continue

            # Non-zero codes
            if section == "HEADER":
                if c == "9":
                    in_header_insunits = (v == "$INSUNITS")
                elif in_header_insunits and c == "70":
                    try:
                        insunits = int(v)
                    except ValueError:
                        pass
                    in_header_insunits = False
            elif section == "TABLES" and in_layer_record:
                if c == "2":
                    cur_layer_rec_name = v
                elif c == "62":
                    try:
                        cur_layer_rec_aci = abs(int(v))
                    except ValueError:
                        pass
                elif c == "420":
                    try:
                        cur_layer_rec_rgb = int(v)
                    except ValueError:
                        pass
            elif section == "ENTITIES":
                if ent_type == "POLYLINE":
                    if c == "8":
                        ent_layer = v
                    elif c == "62":
                        ent_aci = abs(int(v))
                    elif c == "420":
                        ent_rgb = int(v)
                    elif c == "70":
                        ent_flags = int(v)
                    elif c == "1000":
                        if v == "ID":
                            awaiting_tekla_id = True
                        elif awaiting_tekla_id:
                            ent_tekla_id = v
                            awaiting_tekla_id = False
                elif ent_type == "VERTEX" and in_polyface:
                    if c == "10":
                        vx = float(v)
                    elif c == "20":
                        vy = float(v)
                    elif c == "30":
                        vz = float(v)
                    elif c == "70":
                        v_flags = int(v)
                    elif c == "71":
                        f1 = int(v)
                    elif c == "72":
                        f2 = int(v)
                    elif c == "73":
                        f3 = int(v)
                    elif c == "74":
                        f4 = int(v)
                elif ent_type == "3DFACE":
                    if c == "8":
                        ent_layer = v
                    elif c == "62":
                        ent_aci = abs(int(v))
                    elif c == "420":
                        ent_rgb = int(v)
                    elif c == "10": f3d[0][0] = float(v)
                    elif c == "20": f3d[0][1] = float(v)
                    elif c == "30": f3d[0][2] = float(v)
                    elif c == "11": f3d[1][0] = float(v)
                    elif c == "21": f3d[1][1] = float(v)
                    elif c == "31": f3d[1][2] = float(v)
                    elif c == "12": f3d[2][0] = float(v)
                    elif c == "22": f3d[2][1] = float(v)
                    elif c == "32": f3d[2][2] = float(v)
                    elif c == "13": f3d[3][0] = float(v)
                    elif c == "23": f3d[3][1] = float(v)
                    elif c == "33": f3d[3][2] = float(v)

    if unsupported_found or not layers:
        return None, [""], insunits
    return layers, part_info, insunits


def _load_dxf_ezdxf(dxf_path: Path, collect_part_info: bool = False) -> Tuple[Dict[str, LayerAccumulator], List[str], Optional[int]]:
    """General-purpose DXF 3D loader using ezdxf (supports INSERT blocks, MESH, POLYLINE, 3DFACE, SOLID)."""
    import ezdxf
    from ezdxf.render import MeshBuilder

    doc = ezdxf.readfile(str(dxf_path))
    insunits = doc.header.get("$INSUNITS", None)
    layers: Dict[str, LayerAccumulator] = {}
    part_info: List[str] = [""]

    layer_colors: Dict[str, Tuple[float, float, float]] = {}
    for lyr in doc.layers:
        if lyr.rgb is not None:
            r, g, b = lyr.rgb
            layer_colors[lyr.dxf.name] = (r / 255.0, g / 255.0, b / 255.0)
        else:
            layer_colors[lyr.dxf.name] = aci_to_rgb01(abs(lyr.color))

    def get_layer(name: str) -> LayerAccumulator:
        if name not in layers:
            layers[name] = LayerAccumulator(name)
        return layers[name]

    def entity_color(e, fallback_layer: str) -> Tuple[float, float, float]:
        rgb = getattr(e, "rgb", None)
        if rgb is not None:
            return (rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
        aci = getattr(e.dxf, "color", 256)
        if 1 <= aci <= 255:
            return aci_to_rgb01(aci)
        return layer_colors.get(fallback_layer, (0.72, 0.74, 0.77))

    def add_polygon_fan(layer_name: str, pts: List[Tuple[float, float, float]], col: Tuple[float, float, float]) -> None:
        if len(pts) < 3:
            return
        tris = [(0, i, i + 1) for i in range(1, len(pts) - 1)]
        get_layer(layer_name).add_mesh(np.asarray(pts, dtype=np.float64), np.asarray(tris, dtype=np.int32), col)

    def process_entity(e, parent_layer: Optional[str] = None) -> None:
        et = e.dxftype()
        lyr = e.dxf.layer if (hasattr(e.dxf, "layer") and e.dxf.layer != "0") else (parent_layer or getattr(e.dxf, "layer", "0"))
        col = entity_color(e, lyr)

        if et == "INSERT":
            for ve in e.virtual_entities():
                process_entity(ve, parent_layer=lyr)
        elif et == "3DFACE":
            pts = [tuple(p) for p in e.wcs_vertices(close=False)]
            add_polygon_fan(lyr, pts, col)
        elif et == "SOLID":
            pts = [tuple(p) for p in e.wcs_vertices(close=False)]
            if len(pts) == 4:
                # DXF SOLID swaps vertices 2 and 3
                pts = [pts[0], pts[1], pts[3], pts[2]]
            add_polygon_fan(lyr, pts, col)
        elif et == "MESH":
            verts = [tuple(v) for v in e.vertices]
            tris = []
            for face in e.faces:
                if len(face) >= 3:
                    for i in range(1, len(face) - 1):
                        tris.append((face[0], face[i], face[i + 1]))
            if verts and tris:
                get_layer(lyr).add_mesh(np.asarray(verts, dtype=np.float64), np.asarray(tris, dtype=np.int32), col)
        elif et == "POLYLINE":
            if e.is_poly_face_mesh or e.is_polygon_mesh:
                mb = MeshBuilder.from_polyface(e)
                verts = [(v.x, v.y, v.z) for v in mb.vertices]
                tris = []
                for face in mb.faces:
                    if len(face) >= 3:
                        for i in range(1, len(face) - 1):
                            tris.append((face[0], face[i], face[i + 1]))
                if verts and tris:
                    get_layer(lyr).add_mesh(np.asarray(verts, dtype=np.float64), np.asarray(tris, dtype=np.int32), col)

    for e in doc.modelspace():
        process_entity(e)

    return layers, part_info, insunits


def load_dxf(dxf_path: Path, collect_part_info: bool = False) -> Tuple[Dict[str, LayerAccumulator], List[str], Optional[int]]:
    print(f"[2/4] Parsing DXF geometry: {dxf_path.name}...")
    t0 = time.perf_counter()
    layers, part_info, insunits = _fast_scan_dxf_stream(dxf_path, collect_part_info=collect_part_info)
    if layers is None:
        print("      Detected complex DXF entities (blocks/meshes); switching to full ezdxf parser...")
        layers, part_info, insunits = _load_dxf_ezdxf(dxf_path, collect_part_info=collect_part_info)
    print(f"      Parsed {len(layers)} layers in {time.perf_counter() - t0:.2f}s")
    return layers, part_info, insunits


def load_trimesh_file(path: Path) -> Tuple[Dict[str, LayerAccumulator], List[str], Optional[int]]:
    """Load GLB, GLTF, OBJ, STL, PLY, OFF using trimesh."""
    import trimesh

    print(f"[2/4] Loading 3D mesh file: {path.name}...")
    t0 = time.perf_counter()
    loaded = trimesh.load(str(path), process=False)
    layers: Dict[str, LayerAccumulator] = {}

    def get_layer(name: str) -> LayerAccumulator:
        if name not in layers:
            layers[name] = LayerAccumulator(name)
        return layers[name]

    def extract_color(mesh) -> Optional[Tuple[float, float, float]]:
        vis = getattr(mesh, "visual", None)
        if vis is None:
            return None
        mat = getattr(vis, "material", None)
        if mat is not None:
            for attr in ("baseColorFactor", "diffuse", "main_color"):
                val = getattr(mat, attr, None)
                if val is not None and len(val) >= 3:
                    arr = np.asarray(val[:3], dtype=np.float64)
                    if arr.max() > 1.0:
                        arr /= 255.0
                    return (float(arr[0]), float(arr[1]), float(arr[2]))
        fc = getattr(vis, "face_colors", None)
        if fc is not None and len(fc) > 0:
            c = np.mean(fc[:, :3], axis=0) / 255.0
            return (float(c[0]), float(c[1]), float(c[2]))
        return None

    if isinstance(loaded, trimesh.Scene):
        for node_name in loaded.graph.nodes_geometry:
            matrix, geom_name = loaded.graph[node_name]
            geom = loaded.geometry.get(geom_name)
            if not isinstance(geom, trimesh.Trimesh) or len(geom.faces) == 0:
                continue
            verts = trimesh.transform_points(geom.vertices, matrix)
            layer_name = str(geom_name or node_name or "Model")
            get_layer(layer_name).add_mesh(verts, geom.faces, extract_color(geom))
    elif isinstance(loaded, trimesh.Trimesh):
        get_layer(path.stem).add_mesh(loaded.vertices, loaded.faces, extract_color(loaded))
    else:
        raise ValueError(f"Unsupported mesh object returned by trimesh: {type(loaded)}")

    print(f"      Loaded {len(layers)} groups in {time.perf_counter() - t0:.2f}s")
    return layers, [""], None


def load_ifc_file(path: Path, collect_part_info: bool = False) -> Tuple[Dict[str, LayerAccumulator], List[str], Optional[int]]:
    """Optional IFC loader (requires ifcopenshell)."""
    try:
        import ifcopenshell
        import ifcopenshell.geom
    except ImportError as exc:
        raise ImportError(
            "Reading .ifc files requires 'ifcopenshell'. Install it with: pip install ifcopenshell"
        ) from exc

    print(f"[2/4] Parsing IFC BIM model: {path.name}...")
    t0 = time.perf_counter()
    model = ifcopenshell.open(str(path))
    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_WORLD_COORDS, True)

    layers: Dict[str, LayerAccumulator] = {}
    part_info: List[str] = [""]

    def get_layer(name: str) -> LayerAccumulator:
        if name not in layers:
            layers[name] = LayerAccumulator(name)
        return layers[name]

    for elem in model.by_type("IfcProduct"):
        if elem.is_a("IfcOpeningElement") or elem.is_a("IfcSpace") or not getattr(elem, "Representation", None):
            continue
        try:
            shape = ifcopenshell.geom.create_shape(settings, elem)
        except Exception:
            continue
        g = shape.geometry
        verts = np.asarray(g.verts, dtype=np.float64).reshape(-1, 3)
        tris = np.asarray(g.faces, dtype=np.int32).reshape(-1, 3)
        if len(verts) == 0 or len(tris) == 0:
            continue
        col = None
        if g.materials:
            m0 = g.materials[0]
            if hasattr(m0, "diffuse"):
                col = (float(m0.diffuse[0]), float(m0.diffuse[1]), float(m0.diffuse[2]))
        pid = 0
        if collect_part_info and len(part_info) < 65500:
            name = getattr(elem, "Name", "") or elem.is_a()
            obj_type = getattr(elem, "ObjectType", "") or ""
            fields = [str(name), f"نوع IFC::{elem.is_a()}"]
            if obj_type:
                fields.append(f"پروفیل / تیپ::{obj_type}")
            part_info.append("|".join(fields))
            pid = len(part_info) - 1
        get_layer(elem.is_a()).add_mesh(verts, tris, col, part_id=pid)

    print(f"      Parsed {len(layers)} IFC classes in {time.perf_counter() - t0:.2f}s")
    return layers, part_info, 6  # ifcopenshell outputs meters


def extract_sharp_edges(verts: np.ndarray, tris: np.ndarray, angle_deg: float = 28.0) -> np.ndarray:
    """
    Fast vectorized sharp-edge extraction:
    keeps boundary edges, non-manifold edges, and dihedral creases > angle_deg.
    Returns flat int32/int64 vertex index pairs [u0, v0, u1, v1, ...].
    """
    if len(tris) == 0:
        return np.empty((0,), dtype=np.int32)

    p0 = verts[tris[:, 0]]
    p1 = verts[tris[:, 1]]
    p2 = verts[tris[:, 2]]
    normals = np.cross(p1 - p0, p2 - p0)
    norms = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = normals / np.maximum(norms, 1e-12)

    e01 = tris[:, [0, 1]]
    e12 = tris[:, [1, 2]]
    e20 = tris[:, [2, 0]]
    edges = np.vstack((e01, e12, e20))
    tri_idx = np.tile(np.arange(len(tris), dtype=np.int32), 3)

    u = np.minimum(edges[:, 0], edges[:, 1])
    v = np.maximum(edges[:, 0], edges[:, 1])
    n_verts = int(len(verts)) + 1
    keys = u.astype(np.int64) * n_verts + v.astype(np.int64)

    order = np.argsort(keys, kind="mergesort")
    keys_s = keys[order]
    u_s = u[order]
    v_s = v[order]
    tri_s = tri_idx[order]

    # Identify unique key runs
    change = np.empty(len(keys_s) + 1, dtype=bool)
    change[0] = True
    change[-1] = True
    change[1:-1] = keys_s[1:] != keys_s[:-1]
    starts = np.flatnonzero(change[:-1])
    counts = np.diff(np.flatnonzero(change))

    cos_thresh = math.cos(math.radians(angle_deg))

    # Boundary (count == 1) and non-manifold (count > 2) edges are always kept
    keep_single = starts[counts == 1]
    keep_multi = starts[counts > 2]

    # Dihedral check for count == 2
    pair_starts = starts[counts == 2]
    if len(pair_starts) > 0:
        n1 = normals[tri_s[pair_starts]]
        n2 = normals[tri_s[pair_starts + 1]]
        dots = np.sum(n1 * n2, axis=1)
        keep_sharp = pair_starts[dots < cos_thresh]
    else:
        keep_sharp = np.empty((0,), dtype=np.int64)

    keep = np.concatenate((keep_single, keep_sharp, keep_multi))
    if len(keep) == 0:
        return np.empty((0,), dtype=np.int32)

    out = np.empty(len(keep) * 2, dtype=np.int32)
    out[0::2] = u_s[keep]
    out[1::2] = v_s[keep]
    return out


def b64_array(arr: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(arr).tobytes()).decode("ascii")


def build_brand_html(cfg: dict, base_dir: Path, no_brand: bool) -> str:
    if no_brand or not cfg.get("show_brand_card", True):
        return ""

    parts = ['<div class="brandWrap" id="brandWrap">']
    has_logo = False
    logo_data_uri = cfg.get("logo_data_uri", "")
    if logo_data_uri and str(logo_data_uri).startswith("data:image/"):
        parts.append(f'  <div class="brandLogoWrap"><img class="brandLogo" src="{logo_data_uri}" alt="Logo" onclick="toggleAd()"></div>')
        has_logo = True
    else:
        logo_rel = cfg.get("logo_path", "")
        if logo_rel:
            logo_p = Path(logo_rel)
            if not logo_p.is_absolute():
                logo_p = base_dir / logo_p
            if logo_p.exists():
                ext = logo_p.suffix.lower().lstrip(".")
                mime = "image/png" if ext == "png" else ("image/webp" if ext == "webp" else "image/jpeg")
                b64 = base64.b64encode(logo_p.read_bytes()).decode("ascii")
                parts.append(f'  <div class="brandLogoWrap"><img class="brandLogo" src="data:{mime};base64,{b64}" alt="Logo" onclick="toggleAd()"></div>')
                has_logo = True

    brand = cfg.get("brand", {})
    if brand and any(str(brand.get(k, "")).strip() for k in ("name", "credential", "subtitle", "phone_display")):
        bullets = [str(b).strip() for b in brand.get("bullets", []) if str(b).strip()]
        bullets_block = ""
        if bullets:
            bullets_html = "\n".join(f"        <li>{html.escape(b)}</li>" for b in bullets)
            bullets_block = (
                f'    <div class="adBody">\n'
                f'      <div class="adLine"></div>\n'
                f'      <ul class="adList">\n{bullets_html}\n      </ul>\n'
                f'    </div>\n'
            )
        phone_disp = str(brand.get("phone_display", "")).strip()
        phone_href = str(brand.get("phone_href", "")).strip() or (f"tel:{phone_disp.replace(' ', '')}" if phone_disp else "")
        cta = f'    <a class="adCta" href="{html.escape(phone_href)}">📞 {html.escape(phone_disp)}</a>\n' if phone_disp else ""
        cred = str(brand.get("credential", "")).strip()
        sub = str(brand.get("subtitle", "")).strip()
        card_cls = "adCard" if has_logo else "adCard noLogo"
        min_btn = '<button class="adMinBtn" id="adMinBtn" onclick="event.stopPropagation();toggleAd()" title="باز/بسته کردن معرفی">▲</button>'
        parts.append(
            f'  <div class="{card_cls}" id="adCard">\n'
            f'    <div class="adHead" onclick="toggleAd()">\n'
            f'      <div class="adName">{html.escape(str(brand.get("name", "")))}</div>\n'
            f'      {min_btn}\n'
            f'    </div>\n'
            + (f'    <div class="adCred">{html.escape(cred)}</div>\n' if cred else "")
            + (f'    <div class="adSub">{html.escape(sub)}</div>\n' if sub else "")
            + bullets_block
            + cta
            + f'  </div>'
        )

    partner = cfg.get("partner", {})
    if partner and partner.get("enabled", False) and str(partner.get("name", "")).strip():
        p_disp = str(partner.get("phone_display", "")).strip()
        p_href = str(partner.get("phone_href", "")).strip() or (f"tel:{p_disp.replace(' ', '')}" if p_disp else "")
        p_cta = f'    <a class="adCta partnerCta" href="{html.escape(p_href)}">📞 {html.escape(p_disp)}</a>\n' if p_disp else ""
        p_sub = str(partner.get("subtitle", "")).strip()
        parts.append(
            f'  <div class="adPartner">\n'
            f'    <div class="adPartnerName">{html.escape(str(partner.get("name", "")))}</div>\n'
            + (f'    <div class="adPartnerSub">{html.escape(p_sub)}</div>\n' if p_sub else "")
            + p_cta
            + f'  </div>'
        )

    if len(parts) == 1:
        return ""
    parts.append("</div>")
    return "\n".join(parts)


def build_viewer(
    input_path: Path,
    output_path: Path,
    config_path: Path,
    template_path: Path,
    title_override: Optional[str] = None,
    scale_override: Optional[float] = None,
    z_up_override: Optional[bool] = None,
    edge_angle_override: Optional[float] = None,
    raw_colors: bool = False,
    no_brand: bool = False,
    collect_part_info: bool = False,
    dwg_converter: Optional[str] = None,
    cfg_override: Optional[dict] = None,
    progress_cb=None,
) -> dict:
    def report(pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(pct, msg)

    t_start = time.perf_counter()
    cfg = cfg_override if cfg_override is not None else (json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {})
    viewer_cfg = cfg.get("viewer", {})
    layer_overrides = cfg.get("layer_overrides", {})

    ext = input_path.suffix.lower()
    tmp_dir: Optional[Path] = None

    try:
        if ext == ".dwg":
            report(10, "در حال تبدیل فایل DWG به DXF...")
            tmp_dir = Path(tempfile.mkdtemp(prefix="construct3d_"))
            dxf_path = convert_dwg_to_dxf(input_path, tmp_dir, converter_override=dwg_converter)
            report(38, "در حال خواندن هندسه سه‌بعدی و لایه‌ها...")
            raw_layers, part_info, insunits = load_dxf(dxf_path, collect_part_info=collect_part_info)
            default_z_up = True
        elif ext == ".dxf":
            report(25, "در حال خواندن هندسه سه‌بعدی DXF...")
            raw_layers, part_info, insunits = load_dxf(input_path, collect_part_info=collect_part_info)
            default_z_up = True
        elif ext in (".glb", ".gltf", ".obj", ".stl", ".ply", ".off"):
            report(25, "در حال بارگذاری مش سه‌بعدی...")
            raw_layers, part_info, insunits = load_trimesh_file(input_path)
            default_z_up = ext in (".stl",)
        elif ext == ".ifc":
            report(25, "در حال خواندن مدل BIM (IFC)...")
            raw_layers, part_info, insunits = load_ifc_file(input_path, collect_part_info=collect_part_info)
            default_z_up = True
        else:
            raise ValueError(f"Unsupported input format: {ext}. Supported: .dwg, .dxf, .glb, .gltf, .obj, .stl, .ply, .ifc")
    finally:
        if tmp_dir and tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)

    z_up_to_y_up = default_z_up if z_up_override is None else z_up_override
    edge_angle = edge_angle_override if edge_angle_override is not None else float(viewer_cfg.get("edge_angle_deg", 28.0))

    report(65, "در حال بهینه‌سازی مش‌ها و استخراج خطوط لبه...")
    print("[3/4] Normalizing coordinates, deduplicating meshes, and extracting CAD edges...")
    t_proc = time.perf_counter()

    # Finalize raw arrays per layer
    layer_arrays: List[Tuple[str, np.ndarray, np.ndarray, np.ndarray, Optional[Tuple[float, float, float]]]] = []
    global_min = np.array([np.inf, np.inf, np.inf], dtype=np.float64)
    global_max = np.array([-np.inf, -np.inf, -np.inf], dtype=np.float64)

    for name, acc in raw_layers.items():
        v, t, pids, dom_col = acc.finalize_raw()
        if len(v) == 0 or len(t) == 0:
            continue
        if z_up_to_y_up:
            # Right-handed Z-up -> Y-up: (x, y, z) -> (x, z, -y)
            v = np.column_stack((v[:, 0], v[:, 2], -v[:, 1]))
        global_min = np.minimum(global_min, v.min(axis=0))
        global_max = np.maximum(global_max, v.max(axis=0))
        layer_arrays.append((name, v, t, pids, dom_col))

    if not layer_arrays:
        raise RuntimeError("No 3D triangles were found in the input file.")

    # Determine scale factor to meters
    raw_span = global_max - global_min
    raw_max_dim = float(np.max(raw_span))
    if scale_override is not None:
        unit_scale = float(scale_override)
    elif insunits in DXF_UNITS_TO_METERS:
        unit_scale = DXF_UNITS_TO_METERS[insunits]
    else:
        # Heuristic: typical building/structure in mm has span > 500; in cm > 120
        if raw_max_dim > 500.0:
            unit_scale = 0.001
        elif raw_max_dim > 200.0:
            unit_scale = 0.01
        else:
            unit_scale = 1.0

    center = 0.5 * (global_min + global_max)
    scaled_span = raw_span * unit_scale
    span_x = float(scaled_span[0])
    span_y = float(scaled_span[1])
    span_z = float(scaled_span[2])
    floor_y = -0.5 * span_y
    top_y = 0.5 * span_y
    bound_r = max(0.5, 0.5 * float(np.linalg.norm(scaled_span)))
    max_abs = max(1e-6, 0.5 * float(np.max(scaled_span)))
    q_scale = max_abs / 32700.0

    print(
        f"      Model span: {span_x:.2f}m × {span_y:.2f}m (H) × {span_z:.2f}m "
        f"(unit_scale={unit_scale}, Q_SCALE={q_scale:.7f})"
    )

    # Sort layers by triangle count descending so major structural groups appear first (or alphabetically if numeric prefix)
    layer_arrays.sort(key=lambda item: -len(item[2]))

    mesh_groups = []
    total_verts = 0
    total_tris = 0
    total_edges = 0

    for idx, (name, v, t, pids, dom_col) in enumerate(layer_arrays):
        # Center, scale to meters, quantize to int16
        v_m = (v - center) * unit_scale
        vq = np.clip(np.round(v_m / q_scale), -32767, 32767).astype(np.int16)

        # Deduplicate quantized vertices for compact size & accurate shared edge topology
        vq_view = vq.view([("x", np.int16), ("y", np.int16), ("z", np.int16)]).reshape(-1)
        uniq_view, inv = np.unique(vq_view, return_inverse=True)
        uniq_v = np.column_stack((uniq_view["x"], uniq_view["y"], uniq_view["z"])).astype(np.int16)
        t_mapped = inv[t].astype(np.int32)

        # Drop degenerate triangles
        valid = (t_mapped[:, 0] != t_mapped[:, 1]) & (t_mapped[:, 1] != t_mapped[:, 2]) & (t_mapped[:, 2] != t_mapped[:, 0])
        t_clean = t_mapped[valid]
        pids_clean = pids[valid] if collect_part_info else None
        if len(t_clean) == 0:
            continue

        # Extract sharp CAD edges on dequantized unique vertices
        uniq_vf = uniq_v.astype(np.float32) * q_scale
        edges = extract_sharp_edges(uniq_vf, t_clean, angle_deg=edge_angle)

        use_i32 = 1 if len(uniq_v) > 65535 else 0
        idx_dtype = np.uint32 if use_i32 else np.uint16

        ov = layer_overrides.get(name, {})
        label = ov.get("label") or (f"لایه {name}" if name.isdigit() else name)
        base_col = tuple(ov["c"]) if "c" in ov else (dom_col if dom_col is not None else FALLBACK_PALETTE[idx % len(FALLBACK_PALETTE)])
        col = balance_studio_color(base_col, raw=(raw_colors or "c" in ov))
        metal = int(ov["m"]) if "m" in ov else infer_metallic(label + " " + name, col)

        group_obj = {
            "id": name,
            "label": label,
            "c": [col[0], col[1], col[2]],
            "m": metal,
            "i32": use_i32,
            "v": b64_array(uniq_v.reshape(-1)),
            "t": b64_array(t_clean.reshape(-1).astype(idx_dtype)),
            "e": b64_array(edges.astype(idx_dtype)) if len(edges) > 0 else "",
        }
        if collect_part_info and pids_clean is not None and np.any(pids_clean > 0):
            group_obj["p"] = b64_array(pids_clean.astype(np.uint16))

        mesh_groups.append(group_obj)
        total_verts += len(uniq_v)
        total_tris += len(t_clean)
        total_edges += len(edges) // 2

    print(
        f"      Processed {len(mesh_groups)} layers | {total_verts:,} verts | "
        f"{total_tris:,} tris | {total_edges:,} sharp edges ({time.perf_counter() - t_proc:.2f}s)"
    )

    report(88, "در حال ساخت فایل HTML نهایی...")
    print(f"[4/4] Writing self-contained HTML viewer: {output_path}...")
    tpl = template_path.read_text(encoding="utf-8")
    page_title = title_override or f"{cfg.get('title', 'مدل سه‌بعدی سازه')} - {input_path.stem}"
    brand_html = build_brand_html(cfg, config_path.parent, no_brand=no_brand)

    init_yaw = float(viewer_cfg.get("init_yaw", 34.0))
    init_pitch = float(viewer_cfg.get("init_pitch", 22.0))

    out_html = (
        tpl.replace("{{TITLE}}", html.escape(page_title))
        .replace("{{BRAND_HTML}}", brand_html)
        .replace("{{MESH_DATA}}", json.dumps(mesh_groups, ensure_ascii=False, separators=(",", ":")))
        .replace("{{PART_INFO}}", json.dumps(part_info if collect_part_info else [""], ensure_ascii=False, separators=(",", ":")))
        .replace("{{INIT_YAW}}", f"{init_yaw:.2f}")
        .replace("{{INIT_PITCH}}", f"{init_pitch:.2f}")
        .replace("{{BOUND_R}}", f"{bound_r:.3f}")
        .replace("{{FLOOR_Y}}", f"{floor_y:.3f}")
        .replace("{{TOP_Y}}", f"{top_y:.3f}")
        .replace("{{SPAN_X}}", f"{span_x:.2f}")
        .replace("{{SPAN_Z}}", f"{span_z:.2f}")
        .replace("{{Q_SCALE}}", f"{q_scale:.8f}")
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(out_html, encoding="utf-8")
    size_mb = output_path.stat().st_size / (1024 * 1024)
    elapsed = time.perf_counter() - t_start
    report(100, "تبدیل با موفقیت انجام شد!")
    print(f"DONE! Output: {output_path} ({size_mb:.2f} MB) in {elapsed:.1f}s")
    return {
        "output_path": str(output_path),
        "output_name": output_path.name,
        "size_mb": round(size_mb, 2),
        "layers": len(mesh_groups),
        "verts": total_verts,
        "tris": total_tris,
        "edges": total_edges,
        "span_m": [round(span_x, 2), round(span_y, 2), round(span_z, 2)],
        "elapsed_sec": round(elapsed, 1),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert 3D CAD/BIM/Mesh models (DWG, DXF, GLB, OBJ, STL, IFC) into a standalone WebGL HTML viewer."
    )
    parser.add_argument("input", type=Path, help="Input 3D file (.dwg, .dxf, .glb, .gltf, .obj, .stl, .ply, .ifc)")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Output HTML file path (default: <input_stem>.html)")
    parser.add_argument("-c", "--config", type=Path, default=DEFAULT_CONFIG, help="Branding & viewer config JSON")
    parser.add_argument("--template", type=Path, default=DEFAULT_TEMPLATE, help="HTML template file")
    parser.add_argument("--title", type=str, default=None, help="Custom page title")
    parser.add_argument("--scale", type=float, default=None, help="Manual unit scale multiplier to meters (e.g. 0.001 for mm)")
    parser.add_argument("--z-up", dest="z_up", action="store_true", default=None, help="Force Z-up to Y-up conversion")
    parser.add_argument("--no-z-up", dest="z_up", action="store_false", help="Keep model Y-up as-is")
    parser.add_argument("--edge-angle", type=float, default=None, help="Sharp edge angle threshold in degrees (default: 28)")
    parser.add_argument("--raw-colors", action="store_true", help="Keep raw CAD RGB colors without studio softening")
    parser.add_argument("--no-brand", action="store_true", help="Hide branding card and logo")
    parser.add_argument("--part-info", action="store_true", help="Include clickable per-part metadata (ID & dimensions)")
    parser.add_argument("--dwg-converter", type=str, default=None, help="Path to dwg2dxf.exe or ODAFileConverter.exe")

    args = parser.parse_args()
    in_path = args.input.resolve()
    if not in_path.exists():
        print(f"Error: Input file not found: {in_path}", file=sys.stderr)
        return 1

    out_path = args.output.resolve() if args.output else in_path.with_suffix(".html")
    build_viewer(
        input_path=in_path,
        output_path=out_path,
        config_path=args.config.resolve(),
        template_path=args.template.resolve(),
        title_override=args.title,
        scale_override=args.scale,
        z_up_override=args.z_up,
        edge_angle_override=args.edge_angle,
        raw_colors=args.raw_colors,
        no_brand=args.no_brand,
        collect_part_info=args.part_info,
        dwg_converter=args.dwg_converter,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
