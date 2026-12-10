import io
import os
import csv
import json
import time
import uuid
import math
import base64
import zipfile
import traceback
import urllib.request
from datetime import datetime
import re
import numpy as np
import streamlit as st
import trimesh
import ezdxf
from ezdxf import recover
from ezdxf.enums import TextEntityAlignment
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from shapely.geometry import Polygon, MultiPolygon, LineString, MultiLineString, Point, box
from shapely.affinity import translate, rotate
from shapely.ops import unary_union, nearest_points, linemerge, polygonize
from shapely.prepared import prep


# ==============================================================================
# 0. CONFIGURAÇÃO DE TEMA CLARO, TELEMETRIA E ARMAZENAMENTO DE RELATOS
# ==============================================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "scrapless_data")
REPORTED_FILES_DIR = os.path.join(DATA_DIR, "reported_files")
METRICS_CSV_PATH = os.path.join(DATA_DIR, "usage_metrics.csv")
REPORTS_CSV_PATH = os.path.join(DATA_DIR, "bug_reports.csv")


def garantir_tema_claro_streamlit():
    try:
        cfg_dir = os.path.join(BASE_DIR, ".streamlit")
        cfg_path = os.path.join(cfg_dir, "config.toml")
        if not os.path.exists(cfg_path):
            os.makedirs(cfg_dir, exist_ok=True)
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write(
                    '[theme]\n'
                    'base = "light"\n'
                    'primaryColor = "#2E6F40"\n'
                    'backgroundColor = "#F7F4EB"\n'
                    'secondaryBackgroundColor = "#DCEBE0"\n'
                    'textColor = "#16261C"\n'
                    'font = "sans serif"\n'
                )
    except Exception:
        pass


def garantir_pastas_dados():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(REPORTED_FILES_DIR, exist_ok=True)


def obter_segredo(chave: str, padrao: str = "") -> str:
    try:
        return str(st.secrets.get(chave, padrao)).strip()
    except Exception:
        return padrao


def registrar_telemetria(evento: str = "view", modo: str = "", arquivo_nome: str = ""):
    """
    Registra e atualiza em scrapless_data/usage_metrics.csv:
    - Acessos (sessões únicas)
    - Usos (processamentos de arquivos e downloads)
    - Tempo de uso acumulado por sessão (em segundos)
    """
    try:
        garantir_pastas_dados()
        agora_ts = time.time()
        agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if "telemetry_sid" not in st.session_state:
            st.session_state["telemetry_sid"] = uuid.uuid4().hex[:12]
            st.session_state["telemetry_start_ts"] = agora_ts
            st.session_state["telemetry_started_str"] = agora_str
            st.session_state["telemetry_views"] = 0
            st.session_state["telemetry_uses"] = 0
            st.session_state["telemetry_downloads"] = 0
            st.session_state["telemetry_last_write_ts"] = 0.0
            st.session_state["telemetry_files"] = []

        sid = st.session_state["telemetry_sid"]
        duracao = round(max(0.0, agora_ts - st.session_state["telemetry_start_ts"]), 1)

        if evento == "view":
            st.session_state["telemetry_views"] += 1
        elif evento == "process":
            st.session_state["telemetry_uses"] += 1
        elif evento == "download":
            st.session_state["telemetry_downloads"] += 1

        if arquivo_nome and arquivo_nome not in st.session_state["telemetry_files"]:
            st.session_state["telemetry_files"].append(arquivo_nome)

        # Evita escrita excessiva em disco em reruns muito rápidos, exceto em eventos importantes
        if evento == "view" and (agora_ts - st.session_state["telemetry_last_write_ts"]) < 4.0:
            return

        st.session_state["telemetry_last_write_ts"] = agora_ts

        cabecalho = [
            "session_id",
            "inicio_acesso",
            "ultima_atividade",
            "tempo_uso_seg",
            "interacoes",
            "processamentos",
            "downloads_dxf",
            "ultimo_modo",
            "arquivos_testados",
        ]

        linhas = []
        encontrou = False
        if os.path.exists(METRICS_CSV_PATH):
            with open(METRICS_CSV_PATH, "r", encoding="utf-8", newline="") as f:
                leitor = csv.DictReader(f)
                for row in leitor:
                    if row.get("session_id") == sid:
                        row["ultima_atividade"] = agora_str
                        row["tempo_uso_seg"] = f"{duracao:.1f}"
                        row["interacoes"] = str(st.session_state["telemetry_views"])
                        row["processamentos"] = str(st.session_state["telemetry_uses"])
                        row["downloads_dxf"] = str(st.session_state["telemetry_downloads"])
                        if modo:
                            row["ultimo_modo"] = modo
                        row["arquivos_testados"] = " | ".join(st.session_state["telemetry_files"])
                        encontrou = True
                    linhas.append(row)

        if not encontrou:
            linhas.append({
                "session_id": sid,
                "inicio_acesso": st.session_state["telemetry_started_str"],
                "ultima_atividade": agora_str,
                "tempo_uso_seg": f"{duracao:.1f}",
                "interacoes": str(st.session_state["telemetry_views"]),
                "processamentos": str(st.session_state["telemetry_uses"]),
                "downloads_dxf": str(st.session_state["telemetry_downloads"]),
                "ultimo_modo": modo or "COVER",
                "arquivos_testados": " | ".join(st.session_state["telemetry_files"]),
            })

        with open(METRICS_CSV_PATH, "w", encoding="utf-8", newline="") as f:
            escritor = csv.DictWriter(f, fieldnames=cabecalho)
            escritor.writeheader()
            escritor.writerows(linhas)
    except Exception:
        pass


def enviar_arquivo_github_api(caminho_repo: str, conteudo_bytes: bytes, mensagem_commit: str) -> bool:
    """
    Opcional: se GITHUB_TOKEN e GITHUB_REPO (ex.: 'usuario/scrapless-lab') estiverem
    configurados nos Secrets do Streamlit Cloud, envia o relato e o arquivo anexo
    diretamente para o repositório GitHub para backup permanente.
    """
    token = obter_segredo("GITHUB_TOKEN")
    repo = obter_segredo("GITHUB_REPO")
    if not token or not repo:
        return False

    try:
        url = f"https://api.github.com/repos/{repo}/contents/{caminho_repo}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "ScrapLessLab-App",
        }

        sha_existente = None
        try:
            req_get = urllib.request.Request(url, headers=headers, method="GET")
            with urllib.request.urlopen(req_get, timeout=8) as resp:
                dados_get = json.loads(resp.read().decode("utf-8"))
                sha_existente = dados_get.get("sha")
        except Exception:
            sha_existente = None

        payload = {
            "message": mensagem_commit,
            "content": base64.b64encode(conteudo_bytes).decode("ascii"),
        }
        if sha_existente:
            payload["sha"] = sha_existente

        req_put = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"},
            method="PUT",
        )
        with urllib.request.urlopen(req_put, timeout=12) as resp:
            return resp.status in (200, 201)
    except Exception:
        return False


def enviar_webhook_relato(payload_dict: dict) -> bool:
    """
    Opcional: se REPORT_WEBHOOK_URL (ex.: Formspree, Discord ou Apps Script)
    estiver configurado nos Secrets, dispara uma notificação imediata.
    """
    webhook_url = obter_segredo("REPORT_WEBHOOK_URL")
    if not webhook_url:
        return False
    try:
        req = urllib.request.Request(
            webhook_url,
            data=json.dumps(payload_dict, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "ScrapLessLab-App"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def salvar_relato_erro(
    categoria: str,
    descricao: str,
    contato: str,
    arquivos_autorizados: list,
    contexto_tecnico: dict,
):
    garantir_pastas_dados()
    report_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    data_hora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    sid = st.session_state.get("telemetry_sid", "unknown")

    nomes_salvos = []
    for nome_orig, f_bytes in arquivos_autorizados:
        nome_limpo = re.sub(r"[^a-zA-Z0-9._-]", "_", nome_orig)
        nome_destino = f"{report_id}_{nome_limpo}"
        caminho_local = os.path.join(REPORTED_FILES_DIR, nome_destino)
        with open(caminho_local, "wb") as f:
            f.write(f_bytes)
        nomes_salvos.append(nome_destino)

        # Backup opcional no GitHub se configurado
        enviar_arquivo_github_api(
            f"reports/files/{nome_destino}",
            f_bytes,
            f"Bug report file {nome_destino}",
        )

    cabecalho = [
        "report_id",
        "data_hora",
        "session_id",
        "categoria",
        "contato",
        "descricao",
        "arquivos_anexados",
        "contexto_tecnico",
    ]
    existe_csv = os.path.exists(REPORTS_CSV_PATH)
    registro = {
        "report_id": report_id,
        "data_hora": data_hora,
        "session_id": sid,
        "categoria": categoria,
        "contato": contato,
        "descricao": descricao,
        "arquivos_anexados": " | ".join(nomes_salvos) if nomes_salvos else "Nenhum",
        "contexto_tecnico": json.dumps(contexto_tecnico, ensure_ascii=False),
    }

    with open(REPORTS_CSV_PATH, "a", encoding="utf-8", newline="") as f:
        escritor = csv.DictWriter(f, fieldnames=cabecalho)
        if not existe_csv:
            escritor.writeheader()
        escritor.writerow(registro)

    # Backup opcional do JSON do relato no GitHub e Webhook
    enviar_arquivo_github_api(
        f"reports/logs/{report_id}.json",
        json.dumps(registro, indent=2, ensure_ascii=False).encode("utf-8"),
        f"Bug report {report_id}",
    )
    enviar_webhook_relato(registro)

    return report_id, nomes_salvos


def ler_resumo_telemetria():
    if not os.path.exists(METRICS_CSV_PATH):
        return 0, 0, 0, 0.0, []
    rows = []
    with open(METRICS_CSV_PATH, "r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            rows.append(r)
    total_acessos = len(rows)
    total_proc = sum(int(r.get("processamentos", 0) or 0) for r in rows)
    total_dl = sum(int(r.get("downloads_dxf", 0) or 0) for r in rows)
    total_seg = sum(float(r.get("tempo_uso_seg", 0.0) or 0.0) for r in rows)
    return total_acessos, total_proc, total_dl, total_seg, rows


def gerar_pacote_admin_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if os.path.exists(METRICS_CSV_PATH):
            zf.write(METRICS_CSV_PATH, arcname="usage_metrics.csv")
        if os.path.exists(REPORTS_CSV_PATH):
            zf.write(REPORTS_CSV_PATH, arcname="bug_reports.csv")
        if os.path.exists(REPORTED_FILES_DIR):
            for fname in os.listdir(REPORTED_FILES_DIR):
                fpath = os.path.join(REPORTED_FILES_DIR, fname)
                if os.path.isfile(fpath):
                    zf.write(fpath, arcname=f"reported_files/{fname}")
    return buf.getvalue()


garantir_tema_claro_streamlit()

PRESETS_CHAPA = {
    # ISO & Expandidos (SRA / +)
    "A4": ("A4 (297 × 210 mm)", 297.0, 210.0, "ISO"),
    "A4+": ("A4+ / SRA4 (320 × 225 mm)", 320.0, 225.0, "ISO"),
    "A3": ("A3 (420 × 297 mm)", 420.0, 297.0, "ISO"),
    "A3+": ("A3+ / SRA3 (450 × 320 mm)", 450.0, 320.0, "ISO"),
    "A2": ("A2 (594 × 420 mm)", 594.0, 420.0, "ISO"),
    "A2+": ("A2+ / SRA2 (640 × 450 mm)", 640.0, 450.0, "ISO"),
    "A1": ("A1 (841 × 594 mm)", 841.0, 594.0, "ISO"),
    "A1+": ("A1+ / SRA1 (900 × 640 mm)", 900.0, 640.0, "ISO"),
    "A0": ("A0 (1189 × 841 mm)", 1189.0, 841.0, "ISO"),
    # Americanos (US & Arch)
    "LETTER": ("US Letter (279.4 × 215.9 mm)", 279.4, 215.9, "US"),
    "LEGAL": ("US Legal (355.6 × 215.9 mm)", 355.6, 215.9, "US"),
    "TABLOID": ("US Tabloid / Ledger (431.8 × 279.4 mm)", 431.8, 279.4, "US"),
    "ARCH_A": ("Arch A (304.8 × 228.6 mm)", 304.8, 228.6, "US"),
    "ARCH_B": ("Arch B (457.2 × 304.8 mm)", 457.2, 304.8, "US"),
    "ARCH_C": ("Arch C (609.6 × 457.2 mm)", 609.6, 457.2, "US"),
    "ARCH_D": ("Arch D (914.4 × 609.6 mm)", 914.4, 609.6, "US"),
    "ARCH_E": ("Arch E (1219.2 × 914.4 mm)", 1219.2, 914.4, "US"),
}

TEXTOS = {
    "EN": {
        "cover_badge": "ECO-FABRICATION & ZERO-WASTE NESTING",
        "cover_title": "ScrapLess Lab",
        "cover_lead": "Slice 3D terrains and 2D topographic CAD drawings—or pack any arbitrary 2D parts—to minimize sheet waste, merge double cuts, and generate reusable offcut grids.",
        "cover_cta": "Open Workspace →",
        "cover_f1_t": "Topographic Slicing & Site Markings",
        "cover_f1_d": "Extracts visible contour bands with glue flanges, resolves vertical retaining walls into continuous strips, and projects urban markings onto visible steps.",
        "cover_f2_t": "High-Density Rotated Nesting",
        "cover_f2_d": "Packs any arbitrary shapes using 360° minimum-footprint rotations, hollow cutout nesting, common-line single cuts, and automatic mixed-sheet selection.",
        "cover_f3_t": "Reusable Offcuts & Support Feet",
        "cover_f3_d": "Slices leftover sheet regions into labeled reusable rectangles and calculates foldable triangular support feet or stackable pads for elevated terrain.",
        "cover_steps": "1. Upload .DXF / .OBJ / .STL   •   2. Categorize layers & scale   •   3. Export laser-ready DXF",
        "btn_back_cover": "← Cover",
        "subtitle": "Zero-waste topographic contour slicing, multi-angle part nesting, automated mixed sheets, and laser-ready DXF.",
        "sec_mode": "0. Operation Mode",
        "app_mode": "Workflow mode",
        "mode_opts": {
            "TOPO": "Topographic Model Slicing (3D / Contours)",
            "NEST": "Free Part Nesting (Any DXF Pieces)",
        },
        "fine_rotation": "Optimize piece rotation angles (15° steps + auto-align)",
        "label_free_parts": "Engrave part ID labels (P01, P02... in blue)",
        "sec_sheet": "1. Laser Sheet, Presets & Offcuts (mm)",
        "sheet_preset": "Sheet size preset",
        "preset_auto": "Auto (Best Fit / Mixed Sheets to Minimize Waste)",
        "preset_custom": "Custom Dimensions (mm)",
        "auto_family": "Allowed sheet standards (Auto)",
        "auto_family_opts": {
            "ALL": "All (ISO, Expanded & US)",
            "ISO": "ISO & Expanded (A4–A0, SRA)",
            "US": "US / American (Letter, Tabloid, Arch)",
        },
        "max_bed_w": "Max laser bed width X (mm)",
        "max_bed_h": "Max laser bed height Y (mm)",
        "sheet_w": "Sheet width X (mm)",
        "sheet_h": "Sheet height Y (mm)",
        "edge_margin": "Sheet edge margin (mm)",
        "part_gap": "Spacing between parts (mm)",
        "kerf": "Laser beam thickness / kerf (mm)",
        "reuse_cuts": "Generate through-cuts for reusable rectangles",
        "min_reuse": "Minimum reusable rectangle side (mm)",
        "sec_terrain": "2. Contour & Glue Flange Settings",
        "thickness": "Material thickness (mm)",
        "glue_flange": "Glue flange / riser strip width (mm)",
        "score_guide": "Score upper-layer alignment line (blue)",
        "sec_supports": "3. Elevated Support Feet",
        "gen_supports": "Generate support feet for elevated corners & spans",
        "support_side": "Support square side length (mm)",
        "extra_supports": "Extra interior span supports",
        "support_label": "support",
        "support_side_info": "Square pad: **{s:.1f} × {s:.1f} mm** ({area:.0f} mm²) | Detected: **{targets}**",
        "support_none_info": "All perimeter edges rest on the ground plane (0 elevated layers).",
        "sec_scale": "Input Unit & Output Scale",
        "unit_in": "Original file unit",
        "unit_opts": {1.0: "Millimeters (mm)", 10.0: "Centimeters (cm)", 1000.0: "Meters (m)"},
        "scale_preset": "Output scale",
        "scale_custom": "Custom scale denominator (1 : X)",
        "up_axis": "Vertical axis (3D only)",
        "model_info": "Scaled model: **{w:.0f} × {d:.0f} × {h:.0f} mm** ({n} levels)",
        "parts_info": "Extracted **{n}** independent cut part(s) with holes & markings.",
        "uploader_topo": "Upload a 3D terrain mesh (.obj, .stl) or 2D topographic contours (.dxf)",
        "uploader_nest": "Upload one or more 2D CAD files (.dxf) containing any pieces to organize",
        "active_file_badge": "Active file(s) in memory: **{name}**",
        "nest_box_title": "DXF Layer Mapping & Reading Categorization (Free Parts)",
        "nest_cut_layers": "Cut layers (shapes to cut and pack)",
        "nest_engrave_layers": "Engraving / marking layers (kept inside each piece)",
        "nest_read_mode": "File reading categorization",
        "nest_read_opts": {
            "auto": "Auto (Closed polylines + polygonize open loops)",
            "closed_only": "Closed polylines/circles only (ignore open lines)",
            "polygonize_all": "Join/polygonize all segments into closed parts",
        },
        "nest_ignore_frame": "Auto-exclude outer sheet/frame border if present",
        "dxf_box_title": "DXF Layer Mapping & Reading Categorization (Topography, Markings & Boundary)",
        "dxf_contour_layers": "Topographic contour layers (cut pieces)",
        "dxf_drawing_layers": "Drawing / site marking layers (engraved on visible surfaces)",
        "dxf_boundary_layer": "Terrain boundary / perimeter DXF layer",
        "dxf_boundary_auto": "Auto-detect (outer closed frame or bounding box)",
        "dxf_boundary_none": "None (all contours are already closed rings)",
        "dxf_order_mode": "File reading categorization (2D / Z / Layer order)",
        "dxf_order_opts": {
            "auto": "Auto (2D Flat Inclusion / Retaining-wall safe -> Z -> Layer)",
            "inclusion": "2D Flat DXF — By area inclusion & retaining walls",
            "z": "3D / Elevation CAD — By drawing Z coordinate",
            "layer": "By CAD Layer Order — 1 DXF layer = 1 elevation level",
        },
        "dxf_gap_tol": "Max gap to stitch broken contour lines (mm)",
        "dxf_invert": "Invert elevation order (Base <-> Top)",
        "topo_preview_title": "Topographic Plan & Markings",
        "topo_preview_caption": "L01 = base; higher numbers climb toward peaks.",
        "spinner": "Slicing contours and rotating pieces for maximum sheet economy...",
        "err_empty": "Could not extract valid parts/layers. Check the layer categorization above, ensure shapes are closed, and verify the input unit/scale.",
        "err_read": "Error reading file: {err}",
        "warn_oversize": "⚠️ {count} part(s) exceed the usable sheet area. Select a larger preset, increase max bed dimensions, or use a smaller output scale.",
        "warn_3d_slices": "⚠️ Model height generated more than 150 slices at the current scale (capped at 150). Adjust the Input Unit (e.g., Meters) or Output Scale (e.g., 1:500) on the sidebar.",
        "m_layers": "Active layers",
        "m_risers": "Riser strips",
        "m_supports": "Support pieces",
        "m_total_parts": "Total parts",
        "m_holes": "Inner cutouts",
        "m_saved_cut": "Double-cut saved",
        "m_sheets": "Sheets",
        "m_yield": "Utilization",
        "m_reusable": "Reusable offcuts",
        "preview_title": "Laser Cutting Sheet Layout",
        "preview_caption": "Red (01_CUT): Unified cuts & offcut grid | Green (02_DRAWING): Engraved markings | Blue (03_GUIDE): Guides & labels",
        "sheet_card": "Sheet {idx} [{fmt}] — {w:.0f}×{h:.0f} mm ({count} parts)",
        "dl_btn": "Download Laser-Ready DXF",
        "rep_title": "Report an Issue or Send Feedback",
        "rep_desc": "Found a slicing bug, nesting glitch, or unexpected error? Send a report below so we can improve the system.",
        "rep_cat": "Issue category",
        "rep_cats": [
            "Contour / 3D slicing issue",
            "Nesting / rotation / support feet issue",
            "DXF / 3D file reading error",
            "Improvement suggestion / Other",
        ],
        "rep_contact": "Your name or email (optional)",
        "rep_msg": "Describe what happened",
        "rep_msg_ph": "E.g., Layer L04 created a triangle instead of following the contour curve...",
        "rep_auth_active": "I authorize sending the active file(s) ({files}) with this report for technical diagnosis",
        "rep_extra_file": "Or attach a specific problem file (.dxf, .obj, .stl — optional)",
        "rep_auth_extra": "I authorize sending the attached file above for technical diagnosis",
        "rep_submit": "Send Error Report",
        "rep_err_empty": "Please write a brief description of the issue before submitting.",
        "rep_ok": "✅ Report **{rid}** submitted successfully! Thank you for helping improve ScrapLess Lab.",
        "admin_title": "🔒 Admin & Usage Logs",
        "admin_pin": "Admin PIN",
        "admin_acessos": "Unique sessions",
        "admin_usos": "Files processed",
        "admin_tempo": "Total usage time",
        "admin_dl_csv": "Download usage_metrics.csv",
        "admin_dl_zip": "Download Reports + Files (.ZIP)",
        "ad_header": "SPONSORED",
        "ad_slot_1_title": "Ad Space 1",
        "ad_slot_1_desc": "Vertical banner slot (300 × 250 / 300 × 600 px)",
        "ad_slot_2_title": "Ad Space 2",
        "ad_slot_2_desc": "Partner / Sustainable materials banner",
        "footer": "ScrapLess Lab — Built to minimize sheet waste and maximize reusable offcuts in digital fabrication labs.",
    },
    "PT": {
        "cover_badge": "FABRICAÇÃO DIGITAL SUSTENTÁVEL & NESTING INTELIGENTE",
        "cover_title": "ScrapLess Lab",
        "cover_lead": "Fatie malhas 3D e plantas topográficas DXF — ou organize qualquer conjunto de peças 2D na melhor disposição possível — reduzindo o descarte de chapas e criando retalhos úteis.",
        "cover_cta": "Abrir Ferramenta →",
        "cover_f1_t": "Fatiamento Topográfico & Marcações",
        "cover_f1_d": "Extrai faixas visíveis com margem de colagem, resolve muros de arrimo verticais e projeta ruas, quadras e desenhos nas superfícies visíveis.",
        "cover_f2_t": "Organização Rotacionada de Alta Economia",
        "cover_f2_d": "Encaixa peças de qualquer geometria com rotações otimizadas em 360°, aproveitamento de furos internos, corte em linha única e folhas mistas automáticas.",
        "cover_f3_t": "Retalhos Úteis & Pés de Apoio",
        "cover_f3_d": "Divide as sobras da folha em retângulos cotados prontos para reuso e calcula pés de apoio dobráveis ou calços para maquetes elevadas.",
        "cover_steps": "1. Envie .DXF / .OBJ / .STL   •   2. Categorize layers e leitura   •   3. Baixe o DXF pronto",
        "btn_back_cover": "← Capa",
        "subtitle": "Fatiamento topográfico sem desperdício, rotação inteligente de peças, folhas mistas e DXF pronto para laser.",
        "sec_mode": "0. Modo de Operação",
        "app_mode": "Tipo de projeto",
        "mode_opts": {
            "TOPO": "Fatiamento Topográfico (3D / Curvas)",
            "NEST": "Organizar Peças Livres (Qualquer DXF)",
        },
        "fine_rotation": "Otimizar rotação das peças (passos de 15° + alinhamento automático)",
        "label_free_parts": "Gravar numeração das peças (P01, P02... em azul)",
        "sec_sheet": "1. Chapa, Presets e Cortes de Reuso (mm)",
        "sheet_preset": "Formato / preset da folha",
        "preset_auto": "Automático (Menor desperdício / Folhas mistas)",
        "preset_custom": "Personalizado (digitar medidas em mm)",
        "auto_family": "Padrões permitidos no Automático",
        "auto_family_opts": {
            "ALL": "Todos (ISO, Expandidos e Americanos)",
            "ISO": "ISO e Expandidos (A4–A0, SRA)",
            "US": "Americanos (Letter, Tabloid, Arch)",
        },
        "max_bed_w": "Largura máx. da mesa laser X (mm)",
        "max_bed_h": "Altura máx. da mesa laser Y (mm)",
        "sheet_w": "Largura da chapa X (mm)",
        "sheet_h": "Altura da chapa Y (mm)",
        "edge_margin": "Margem da borda (mm)",
        "part_gap": "Distância entre peças (mm)",
        "kerf": "Espessura do laser / kerf (mm)",
        "reuse_cuts": "Gerar cortes de fora a fora para retângulos de reuso",
        "min_reuse": "Lado mínimo do retângulo de reuso (mm)",
        "sec_terrain": "2. Camadas e Margem de Colagem",
        "thickness": "Espessura do material (mm)",
        "glue_flange": "Largura do flange / tira de cola (mm)",
        "score_guide": "Riscar linha guia da camada superior (azul)",
        "sec_supports": "3. Pés de Apoio (Cantos e Vãos Elevados)",
        "gen_supports": "Gerar pés de apoio sob cantos e vãos elevados",
        "support_side": "Lateral do quadrado do suporte (mm)",
        "extra_supports": "Apoios extras para vãos internos",
        "support_label": "suporte",
        "support_side_info": "Base: **{s:.1f} × {s:.1f} mm** ({area:.0f} mm²) | Detectados: **{targets}**",
        "support_none_info": "Todas as bordas apoiam diretamente na mesa (0 camadas elevadas).",
        "sec_scale": "Unidade Original e Escala de Saída",
        "unit_in": "Unidade original do arquivo",
        "unit_opts": {1.0: "Milímetros (mm)", 10.0: "Centímetros (cm)", 1000.0: "Metros (m)"},
        "scale_preset": "Escala de saída",
        "scale_custom": "Denominador personalizado (1 : X)",
        "up_axis": "Eixo vertical (apenas 3D)",
        "model_info": "Maquete na escala: **{w:.0f} × {d:.0f} × {h:.0f} mm** ({n} níveis)",
        "parts_info": "Extraídas **{n}** peça(s) independentes com furos e gravações.",
        "uploader_topo": "Envie uma malha 3D (.obj, .stl) ou curvas de nível 2D (.dxf)",
        "uploader_nest": "Envie um ou mais arquivos CAD (.dxf) com quaisquer peças para organizar",
        "active_file_badge": "Arquivo(s) carregado(s) em memória: **{name}**",
        "nest_box_title": "Mapeamento e Categorização de Leitura DXF (Peças Livres)",
        "nest_cut_layers": "Layers de corte (contornos das peças)",
        "nest_engrave_layers": "Layers de gravação / desenho (mantidas dentro de cada peça)",
        "nest_read_mode": "Categorização da leitura do arquivo",
        "nest_read_opts": {
            "auto": "Automático (Polilinhas fechadas + unir segmentos abertos)",
            "closed_only": "Apenas contornos já fechados (ignorar linhas soltas)",
            "polygonize_all": "Unir e fechar todos os segmentos em peças",
        },
        "nest_ignore_frame": "Ignorar moldura/borda externa da folha se existir no DXF",
        "dxf_box_title": "Mapeamento e Categorização de Leitura DXF (Topografia, Marcações e Limite)",
        "dxf_contour_layers": "Layers de curvas de nível (corte das camadas)",
        "dxf_drawing_layers": "Layers de marcação de desenho (gravadas nas superfícies visíveis)",
        "dxf_boundary_layer": "Layer do limite / borda externa do terreno",
        "dxf_boundary_auto": "Detectar automaticamente (borda fechada externa ou retângulo envolvente)",
        "dxf_boundary_none": "Nenhuma (todas as curvas já são polígonos fechados)",
        "dxf_order_mode": "Categorização da leitura do arquivo (2D / Z / Layer)",
        "dxf_order_opts": {
            "auto": "Automático (Leitura 2D plana / Muros de arrimo -> Cota Z -> Layer)",
            "inclusion": "Leitura 2D plana — Por inclusão de áreas e muros de arrimo",
            "z": "Leitura CAD 3D — Pela elevação Z do desenho",
            "layer": "Leitura por Layers — Ordem das layers do DXF (1 layer = 1 nível)",
        },
        "dxf_gap_tol": "Tolerância para unir curvas quebradas na mesma layer (mm)",
        "dxf_invert": "Inverter ordem dos níveis (Base <-> Topo)",
        "topo_preview_title": "Planta Topográfica e Marcações",
        "topo_preview_caption": "L01 = base; números maiores sobem para o topo.",
        "spinner": "Fatiando curvas e rotacionando peças para maior economia...",
        "err_empty": "Não foi possível extrair peças/camadas válidas. Verifique a categorização das layers acima, se os contornos estão fechados e a unidade/escala.",
        "err_read": "Erro ao ler o arquivo: {err}",
        "warn_oversize": "⚠️ {count} peça(s) ultrapassam a área útil da folha. Escolha um preset maior, aumente o limite da mesa ou reduza a escala.",
        "warn_3d_slices": "⚠️ A altura do modelo gerou mais de 150 fatias na escala atual (limitado a 150). Ajuste a Unidade Original (ex.: Metros) ou Escala de Saída (ex.: 1:500) na barra lateral.",
        "m_layers": "Camadas ativas",
        "m_risers": "Tiras de arrimo",
        "m_supports": "Peças de apoio",
        "m_total_parts": "Peças organizadas",
        "m_holes": "Vazados internos",
        "m_saved_cut": "Corte duplo evitado",
        "m_sheets": "Chapas",
        "m_yield": "Aproveitamento",
        "m_reusable": "Retângulos de reuso",
        "preview_title": "Pranchas de Corte a Laser",
        "preview_caption": "Vermelho (01_CUT): Cortes unificados e reuso | Verde (02_DRAWING): Marcações de desenho | Azul (03_GUIDE): Guias e cotas",
        "sheet_card": "Chapa {idx} [{fmt}] — {w:.0f}×{h:.0f} mm ({count} peças)",
        "dl_btn": "Baixar DXF Pronto para Laser",
        "rep_title": "Reportar Erro ou Enviar Feedback",
        "rep_desc": "Encontrou alguma falha no fatiamento, encaixe ou leitura do arquivo? Envie seu relato abaixo para ajustarmos o sistema.",
        "rep_cat": "Tipo de ocorrência",
        "rep_cats": [
            "Erro no fatiamento topográfico / 3D",
            "Erro no encaixe / rotação / pés de apoio",
            "Erro ao ler arquivo DXF / 3D",
            "Sugestão de melhoria / Outro",
        ],
        "rep_contact": "Seu nome ou e-mail (opcional)",
        "rep_msg": "Descreva o que aconteceu",
        "rep_msg_ph": "Ex.: A camada L04 gerou um recorte reto em vez de acompanhar a curva...",
        "rep_auth_active": "Autorizo enviar o(s) arquivo(s) carregado(s) atualmente ({files}) junto com o relato para análise",
        "rep_extra_file": "Ou anexe outro arquivo com problema (.dxf, .obj, .stl — opcional)",
        "rep_auth_extra": "Autorizo enviar o arquivo anexado acima junto com este relato",
        "rep_submit": "Enviar Relato de Erro",
        "rep_err_empty": "Por favor, descreva brevemente o erro antes de enviar.",
        "rep_ok": "✅ Relato **{rid}** registrado com sucesso! Obrigado por ajudar a aprimorar o ScrapLess Lab.",
        "admin_title": "🔒 Admin & Métricas de Uso",
        "admin_pin": "Senha Admin",
        "admin_acessos": "Acessos (sessões)",
        "admin_usos": "Usos (processamentos)",
        "admin_tempo": "Tempo total de uso",
        "admin_dl_csv": "Baixar usage_metrics.csv",
        "admin_dl_zip": "Baixar Relatos + Arquivos (.ZIP)",
        "ad_header": "PUBLICIDADE",
        "ad_slot_1_title": "Espaço para Anúncio 1",
        "ad_slot_1_desc": "Banner vertical (300 × 250 / 300 × 600 px)",
        "ad_slot_2_title": "Espaço para Anúncio 2",
        "ad_slot_2_desc": "Espaço para parceiros / materiais sustentáveis",
        "footer": "ScrapLess Lab — Criado para reduzir o desperdício de chapas e ampliar o reuso de sobras em laboratórios de fabricação digital.",
    },
}


# ==============================================================================
# 1. LEITURA RÁPIDA DE 3D (OBJ/STL) E 2D (DXF)
# ==============================================================================

def chave_ordenacao_natural(texto: str):
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", str(texto))]


@st.cache_data(show_spinner=False)
def extrair_camadas_3d(file_bytes: bytes, ext: str, espessura: float, fator_escala: float, eixo_vertical: str):
    mesh = trimesh.load(io.BytesIO(file_bytes), file_type=ext, force="mesh")
    if isinstance(mesh, trimesh.Scene):
        mesh = trimesh.util.concatenate(tuple(mesh.geometry.values()))

    if fator_escala != 1.0:
        mesh.apply_scale(fator_escala)

    if eixo_vertical == "Y":
        rot = trimesh.transformations.rotation_matrix(math.radians(90), [1, 0, 0])
        mesh.apply_transform(rot)

    bounds = mesh.bounds
    dim_x = float(bounds[1, 0] - bounds[0, 0])
    dim_y = float(bounds[1, 1] - bounds[0, 1])
    z_min, z_max = float(bounds[0, 2]), float(bounds[1, 2])
    altura_total = z_max - z_min

    if altura_total < espessura:
        return [], (dim_x, dim_y, altura_total), False

    niveis_z = np.arange(z_min + (espessura / 2.0), z_max, espessura)
    truncado = False
    if len(niveis_z) > 150:
        niveis_z = niveis_z[:150]
        truncado = True

    linhas_por_nivel, _, _ = trimesh.intersections.mesh_multiplane(
        mesh,
        plane_origin=[0.0, 0.0, 0.0],
        plane_normal=[0.0, 0.0, 1.0],
        heights=niveis_z,
    )

    camadas = []

    for segs in linhas_por_nivel:
        if segs is None or len(segs) == 0:
            continue

        segs_r = np.round(segs, 3)
        linhas_2d = [
            LineString([(float(s[0, 0]), float(s[0, 1])), (float(s[1, 0]), float(s[1, 1]))])
            for s in segs_r
            if (s[0, 0] != s[1, 0] or s[0, 1] != s[1, 1])
        ]
        if not linhas_2d:
            continue

        aneis = [p.buffer(0) for p in polygonize(unary_union(linhas_2d)) if p.area > 1.0]

        if not aneis:
            try:
                path_dict = trimesh.path.exchange.misc.lines_to_path(segs)
                p2d = trimesh.path.Path2D(**path_dict)
                aneis = [p.buffer(0) for p in p2d.polygons_full if p.area > 1.0]
            except Exception:
                aneis = []

        if not aneis:
            continue

        aneis_ord = sorted(aneis, key=lambda g: g.area, reverse=True)
        n_a = len(aneis_ord)
        if n_a == 1:
            uniao = aneis_ord[0]
        else:
            profs = []
            pais = []
            for i in range(n_a):
                pt = aneis_ord[i].representative_point()
                contido = [
                    j for j in range(n_a)
                    if i != j and aneis_ord[j].area > aneis_ord[i].area + 0.5 and aneis_ord[j].contains(pt)
                ]
                profs.append(len(contido))
                pais.append(min(contido, key=lambda j: aneis_ord[j].area) if contido else None)

            pecas_nivel = []
            for i in range(n_a):
                if profs[i] % 2 == 0:
                    furos = [aneis_ord[j] for j in range(n_a) if pais[j] == i and profs[j] == profs[i] + 1]
                    g_i = aneis_ord[i].difference(unary_union(furos)).buffer(0) if furos else aneis_ord[i]
                    if not g_i.is_empty:
                        pecas_nivel.append(g_i)
            uniao = unary_union(pecas_nivel).buffer(0) if pecas_nivel else Polygon()

        if not uniao.is_empty:
            uniao_simp = uniao.simplify(0.12, preserve_topology=True).buffer(0)
            camadas.append(uniao_simp if not uniao_simp.is_empty else uniao)

    if len(camadas) > 1:
        camadas_limpas = []
        for idx in range(len(camadas)):
            u_sup = unary_union(camadas[idx:]).buffer(0)
            if not u_sup.is_empty:
                camadas_limpas.append(u_sup)
        camadas = camadas_limpas

    return camadas, (dim_x, dim_y, altura_total), truncado


def abrir_dxf_robusto(file_bytes: bytes):
    bio = io.BytesIO(file_bytes)
    try:
        return ezdxf.read(bio)
    except Exception:
        bio.seek(0)
        doc, _ = recover.read(bio)
        return doc


def iterar_entidades_dxf(msp):
    for ent in msp:
        if ent.dxftype() == "INSERT":
            try:
                for sub in ent.virtual_entities():
                    yield sub
            except Exception:
                continue
        else:
            yield ent


def extrair_geometria_entidade_dxf(ent, fator_escala: float):
    dxftype = ent.dxftype()
    pts = []
    z_val = 0.0
    forcado_fechado = False

    if dxftype == "LWPOLYLINE":
        pts = [(p[0] * fator_escala, p[1] * fator_escala) for p in ent.get_points("xy")]
        z_val = float(getattr(ent.dxf, "elevation", 0.0)) * fator_escala
        forcado_fechado = bool(ent.closed)
    elif dxftype == "POLYLINE":
        verts = list(ent.vertices)
        pts = [(v.dxf.location.x * fator_escala, v.dxf.location.y * fator_escala) for v in verts]
        z_val = float(verts[0].dxf.location.z) * fator_escala if verts else 0.0
        forcado_fechado = bool(ent.is_closed)
    elif dxftype in ("SPLINE", "ARC", "ELLIPSE"):
        try:
            pts_3d = list(ent.flattening(0.5))
            pts = [(p.x * fator_escala, p.y * fator_escala) for p in pts_3d]
            z_val = float(pts_3d[0].z) * fator_escala if pts_3d else 0.0
            forcado_fechado = bool(getattr(ent, "closed", dxftype == "ELLIPSE"))
        except Exception:
            return None
    elif dxftype == "LINE":
        p1, p2 = ent.dxf.start, ent.dxf.end
        pts = [(p1.x * fator_escala, p1.y * fator_escala), (p2.x * fator_escala, p2.y * fator_escala)]
        z_val = float(p1.z) * fator_escala
    elif dxftype == "CIRCLE":
        cx, cy = ent.dxf.center.x * fator_escala, ent.dxf.center.y * fator_escala
        r = float(ent.dxf.radius) * fator_escala
        z_val = float(ent.dxf.center.z) * fator_escala
        if r > 0.1:
            angles = np.linspace(0, 2 * math.pi, 64, endpoint=False)
            pts = [(cx + r * math.cos(a), cy + r * math.sin(a)) for a in angles]
            forcado_fechado = True

    if len(pts) < 2:
        return None

    pts_limpos = [pts[0]]
    for pt in pts[1:]:
        if math.hypot(pt[0] - pts_limpos[-1][0], pt[1] - pts_limpos[-1][1]) > 1e-4:
            pts_limpos.append(pt)

    if len(pts_limpos) < 2:
        return None

    dist_pontas = math.hypot(pts_limpos[0][0] - pts_limpos[-1][0], pts_limpos[0][1] - pts_limpos[-1][1])
    eh_fechado = (forcado_fechado or dist_pontas <= 0.15) and len(pts_limpos) >= 3

    if eh_fechado:
        poly = Polygon(pts_limpos).buffer(0)
        if not poly.is_empty and poly.area > 0.5:
            return {"tipo": "poly", "geom": poly, "z": round(z_val, 3)}
    else:
        linha = LineString(pts_limpos)
        if linha.length > 0.2:
            return {"tipo": "line", "geom": linha, "z": round(z_val, 3)}

    return None


@st.cache_data(show_spinner=False)
def inspecionar_layers_multi_dxf(files_tuple: tuple):
    contagem = {}
    polys_unicos_por_layer = {}
    g_minx, g_miny = float("inf"), float("inf")
    g_maxx, g_maxy = float("-inf"), float("-inf")

    for _, file_bytes in files_tuple:
        doc = abrir_dxf_robusto(file_bytes)
        msp = doc.modelspace()
        for ent in iterar_entidades_dxf(msp):
            dxftype = ent.dxftype()
            if dxftype in ("LWPOLYLINE", "POLYLINE", "SPLINE", "LINE", "ARC", "CIRCLE", "ELLIPSE"):
                layer = str(getattr(ent.dxf, "layer", "0"))
                contagem[layer] = contagem.get(layer, 0) + 1
                dado = extrair_geometria_entidade_dxf(ent, 1.0)
                if dado is not None:
                    bx0, by0, bx1, by1 = dado["geom"].bounds
                    g_minx = min(g_minx, bx0)
                    g_miny = min(g_miny, by0)
                    g_maxx = max(g_maxx, bx1)
                    g_maxy = max(g_maxy, by1)
                    if dado["tipo"] == "poly" and contagem[layer] <= 3:
                        polys_unicos_por_layer.setdefault(layer, []).append(dado["geom"])

    layers_ordenadas = sorted(contagem.keys(), key=chave_ordenacao_natural)
    if not layers_ordenadas:
        return [], {}, [], [], "__AUTO__"

    padrao_desenho = re.compile(
        r"(via|rua|avenida|cal[cç]ada|passeio|quadra|lote|edif|casa|predio|constru|urban|street|road|block|lot|build|"
        r"desenho|marca[cç][aã]o|engrave|grav|vinco|dobra|score|hidro|rio|c[oó]rrego|[aá]gua|praca|pra[cç]a|parque|piso)",
        re.IGNORECASE,
    )
    padrao_meta = re.compile(
        r"(texto|text|cota|dim|hatch|hachura|grid|malha|eixo|axis|defpoints|viewport|carimbo|legenda|arvore|tree|sheet|folha|bounds)",
        re.IGNORECASE,
    )
    padrao_borda = re.compile(
        r"(borda|limite|perimetro|per[ií]metro|boundary|border|frame|recorte|clip|moldura|sheet|folha)",
        re.IGNORECASE,
    )

    borda_sugerida = "__AUTO__"
    for lyr in layers_ordenadas:
        if padrao_borda.search(lyr):
            borda_sugerida = lyr
            break

    if borda_sugerida == "__AUTO__" and len(layers_ordenadas) > 1 and g_maxx > g_minx and g_maxy > g_miny:
        area_total = max(1.0, (g_maxx - g_minx) * (g_maxy - g_miny))
        for lyr in layers_ordenadas:
            if contagem.get(lyr, 0) == 1 and len(polys_unicos_por_layer.get(lyr, [])) == 1:
                if polys_unicos_por_layer[lyr][0].area >= 0.85 * area_total:
                    borda_sugerida = lyr
                    break

    desenho_sugeridas = [
        lyr for lyr in layers_ordenadas
        if lyr != borda_sugerida and padrao_desenho.search(lyr) and not padrao_meta.search(lyr)
    ]

    curvas_sugeridas = [
        lyr for lyr in layers_ordenadas
        if lyr != borda_sugerida and lyr not in desenho_sugeridas and not padrao_meta.search(lyr)
    ]
    if not curvas_sugeridas:
        curvas_sugeridas = [lyr for lyr in layers_ordenadas if lyr != borda_sugerida] or layers_ordenadas

    return layers_ordenadas, contagem, curvas_sugeridas, desenho_sugeridas, borda_sugerida


# ==============================================================================
# 1B. EXTRAÇÃO PARA MODO ORGANIZAÇÃO LIVRE DE PEÇAS (QUALQUER DXF)
# ==============================================================================

@st.cache_data(show_spinner=False)
def extrair_pecas_livres_dxf(
    files_tuple: tuple,
    fator_escala: float,
    layers_corte: tuple,
    layers_gravacao: tuple,
    modo_leitura: str,
    ignorar_moldura: bool,
    kerf: float,
    gravar_id: bool,
):
    set_corte = set(layers_corte)
    set_grav = set(layers_gravacao)

    todas_pecas = []
    contador_id = 1
    total_vazados = 0

    for _, file_bytes in files_tuple:
        doc = abrir_dxf_robusto(file_bytes)
        msp = doc.modelspace()

        polys_corte = []
        linhas_corte_abertas = []
        linhas_grav = []

        for ent in iterar_entidades_dxf(msp):
            layer = str(getattr(ent.dxf, "layer", "0"))
            if layer not in set_corte and layer not in set_grav:
                continue

            dado = extrair_geometria_entidade_dxf(ent, fator_escala)
            if dado is None:
                continue

            if layer in set_corte:
                if dado["tipo"] == "poly":
                    polys_corte.append(dado["geom"])
                else:
                    linhas_corte_abertas.append(dado["geom"])
            elif layer in set_grav:
                g = dado["geom"]
                if dado["tipo"] == "line":
                    linhas_grav.append(g)
                elif dado["tipo"] == "poly":
                    linhas_grav.append(LineString(g.exterior.coords))
                    for interior in g.interiors:
                        linhas_grav.append(LineString(interior.coords))

        if modo_leitura == "polygonize_all":
            segs_todos = list(linhas_corte_abertas)
            for p in polys_corte:
                segs_todos.append(LineString(p.exterior.coords))
                for inter in p.interiors:
                    segs_todos.append(LineString(inter.coords))
            polys_corte = []
            for p_loop in polygonize(unary_union(segs_todos)):
                p_clean = p_loop.buffer(0)
                if not p_clean.is_empty and p_clean.area > 1.0:
                    polys_corte.append(p_clean)
        elif modo_leitura == "auto" and linhas_corte_abertas:
            for p_loop in polygonize(unary_union(linhas_corte_abertas)):
                p_clean = p_loop.buffer(0)
                if not p_clean.is_empty and p_clean.area > 1.0:
                    polys_corte.append(p_clean)

        if not polys_corte:
            continue

        if ignorar_moldura and len(polys_corte) > 1:
            idx_maior = max(range(len(polys_corte)), key=lambda i: polys_corte[i].area)
            maior_p = polys_corte[idx_maior]
            outras = [polys_corte[i] for i in range(len(polys_corte)) if i != idx_maior]
            uniao_outras = unary_union(outras)
            minx, miny, maxx, maxy = maior_p.bounds
            area_bbox = max(1.0, (maxx - minx) * (maxy - miny))
            eh_retangulo = (maior_p.area >= 0.96 * area_bbox)
            if eh_retangulo and maior_p.buffer(0.5).contains(uniao_outras):
                polys_corte = outras

        aneis = []
        for p in polys_corte:
            sub = list(p.geoms) if isinstance(p, MultiPolygon) else [p]
            for sp in sub:
                if not sp.is_empty and sp.area > 1.0:
                    aneis.append(Polygon(sp.exterior.coords).buffer(0))
                    for inter in sp.interiors:
                        p_int = Polygon(inter).buffer(0)
                        if not p_int.is_empty and p_int.area > 1.0:
                            aneis.append(p_int)

        aneis_unicos = []
        for a in sorted(aneis, key=lambda g: g.area, reverse=True):
            if any(abs(a.area - u.area) < 0.5 and a.symmetric_difference(u).area < 1.0 for u in aneis_unicos):
                continue
            aneis_unicos.append(a)

        n_a = len(aneis_unicos)
        profundidades = []
        pais = []
        for i in range(n_a):
            pt = aneis_unicos[i].representative_point()
            contido_em = [
                j for j in range(n_a)
                if i != j and aneis_unicos[j].area > aneis_unicos[i].area + 0.5 and aneis_unicos[j].contains(pt)
            ]
            profundidades.append(len(contido_em))
            pai_imediato = min(contido_em, key=lambda j: aneis_unicos[j].area) if contido_em else None
            pais.append(pai_imediato)

        grav_itens = [(ln.bounds, ln) for ln in linhas_grav]

        for i in range(n_a):
            if profundidades[i] % 2 != 0:
                continue

            furos = [aneis_unicos[j] for j in range(n_a) if pais[j] == i and profundidades[j] == profundidades[i] + 1]
            peca_geom = aneis_unicos[i]
            if furos:
                peca_geom = peca_geom.difference(unary_union(furos)).buffer(0)

            sub_pecas = list(peca_geom.geoms) if isinstance(peca_geom, MultiPolygon) else [peca_geom]
            for pc_raw in sub_pecas:
                if pc_raw.is_empty or pc_raw.area < 1.0:
                    continue

                total_vazados += len(pc_raw.interiors)
                label_str = f"P{contador_id:02d}" if gravar_id else ""
                contador_id += 1

                marcacoes_peca = []
                if grav_itens:
                    px0, py0, px1, py1 = pc_raw.bounds
                    cand_grav = [
                        ln for (gx0, gy0, gx1, gy1), ln in grav_itens
                        if not (gx1 < px0 or gx0 > px1 or gy1 < py0 or gy0 > py1)
                    ]
                    if cand_grav:
                        inter_g = MultiLineString(cand_grav).intersection(pc_raw.buffer(-0.05))
                        marcacoes_peca = filtrar_linhas(inter_g, min_len=0.2)

                pt_texto, ang_texto, alt_texto = calcular_texto_no_flange(
                    pc_raw, None, [], 25.0, label_str if label_str else "P01"
                )

                if kerf > 0.0:
                    pc_corte = pc_raw.buffer(kerf / 2.0, join_style=2, mitre_limit=2.0).buffer(0)
                    if pc_corte.is_empty:
                        pc_corte = pc_raw
                else:
                    pc_corte = pc_raw

                final_list = list(pc_corte.geoms) if isinstance(pc_corte, MultiPolygon) else [pc_corte]
                for pc in final_list:
                    if pc.is_empty or pc.area < 1.0:
                        continue
                    todas_pecas.append({
                        "camada": 1,
                        "label": label_str,
                        "geom": pc,
                        "guias": [],
                        "marcacoes": marcacoes_peca,
                        "pt_texto": pt_texto,
                        "texto_angulo": ang_texto,
                        "texto_altura": alt_texto,
                        "area_bbox": (pc.bounds[2] - pc.bounds[0]) * (pc.bounds[3] - pc.bounds[1]),
                    })

    return todas_pecas, total_vazados


# ==============================================================================
# 1C. RECONSTRUÇÃO TOPOGRÁFICA 2D DXF
# ==============================================================================

def estender_extremidades_linha(linha: LineString, extensao: float) -> LineString:
    if linha.is_ring or len(linha.coords) < 2:
        return linha

    coords = list(linha.coords)
    p0, p1 = coords[0], coords[1]
    dx0, dy0 = p0[0] - p1[0], p0[1] - p1[1]
    norm0 = math.hypot(dx0, dy0)
    if norm0 > 1e-6:
        coords[0] = (p0[0] + (dx0 / norm0) * extensao, p0[1] + (dy0 / norm0) * extensao)

    pn_1, pn = coords[-2], coords[-1]
    dx1, dy1 = pn[0] - pn_1[0], pn[1] - pn_1[1]
    norm1 = math.hypot(dx1, dy1)
    if norm1 > 1e-6:
        coords[-1] = (pn[0] + (dx1 / norm1) * extensao, pn[1] + (dy1 / norm1) * extensao)

    return LineString(coords)


def ajustar_pontas_a_borda(linha: LineString, boundary_ring: LineString, tol_snap: float) -> LineString:
    if linha.is_ring or len(linha.coords) < 2:
        return linha

    coords = list(linha.coords)
    pt_ini = Point(coords[0])
    if boundary_ring.distance(pt_ini) <= tol_snap:
        p_snap = nearest_points(boundary_ring, pt_ini)[0]
        coords[0] = (p_snap.x, p_snap.y)

    pt_fim = Point(coords[-1])
    if boundary_ring.distance(pt_fim) <= tol_snap:
        p_snap = nearest_points(boundary_ring, pt_fim)[0]
        coords[-1] = (p_snap.x, p_snap.y)

    return LineString(coords)


def costurar_curvas_quebradas(linhas: list, boundary_ring: LineString, tol_bridge: float, tol_borda: float):
    ativas = [ln for ln in linhas if isinstance(ln, LineString) and ln.length > 0.2]
    fechadas = []

    if len(ativas) > 1:
        try:
            mescl = linemerge(unary_union(ativas))
            if isinstance(mescl, LineString):
                ativas = [mescl]
            elif hasattr(mescl, "geoms"):
                ativas = [g for g in mescl.geoms if isinstance(g, LineString) and g.length > 0.2]
        except Exception:
            pass

    while True:
        melhor_par = None
        menor_dist = tol_bridge

        endpoints = []
        for idx, ln in enumerate(ativas):
            if ln.is_ring:
                continue
            coords = list(ln.coords)
            pt_ini = Point(coords[0])
            pt_fim = Point(coords[-1])
            if boundary_ring is None or boundary_ring.distance(pt_ini) > tol_borda:
                endpoints.append((idx, 0, pt_ini))
            if boundary_ring is None or boundary_ring.distance(pt_fim) > tol_borda:
                endpoints.append((idx, -1, pt_fim))

        for a in range(len(endpoints)):
            idx_a, end_a, pt_a = endpoints[a]
            for b in range(a + 1, len(endpoints)):
                idx_b, end_b, pt_b = endpoints[b]
                d = pt_a.distance(pt_b)
                if d <= menor_dist:
                    if idx_a == idx_b and len(ativas[idx_a].coords) < 4:
                        continue
                    menor_dist = d
                    melhor_par = (idx_a, end_a, idx_b, end_b)

        if melhor_par is None:
            break

        idx_a, end_a, idx_b, end_b = melhor_par
        if idx_a == idx_b:
            coords_loop = list(ativas[idx_a].coords)
            coords_loop.append(coords_loop[0])
            poly_loop = Polygon(coords_loop).buffer(0)
            if not poly_loop.is_empty and poly_loop.area > 4.0:
                fechadas.append(poly_loop)
            ativas.pop(idx_a)
        else:
            coords_a = list(ativas[idx_a].coords)
            coords_b = list(ativas[idx_b].coords)
            if end_a == 0:
                coords_a.reverse()
            if end_b == -1:
                coords_b.reverse()
            nova_linha = LineString(coords_a + coords_b)
            for rem in sorted([idx_a, idx_b], reverse=True):
                ativas.pop(rem)
            ativas.append(nova_linha)

    linhas_finais = []
    for ln in ativas:
        if ln.is_ring and len(ln.coords) >= 4:
            p_ring = Polygon(ln.coords).buffer(0)
            if not p_ring.is_empty and p_ring.area > 4.0:
                fechadas.append(p_ring)
                continue
        if boundary_ring is not None:
            ln_snap = ajustar_pontas_a_borda(ln, boundary_ring, tol_snap=tol_borda)
            ln_ext = estender_extremidades_linha(ln_snap, extensao=1.5)
            linhas_finais.append(ln_ext)
        else:
            linhas_finais.append(ln)

    return linhas_finais, fechadas


def dividir_terreno_por_conjunto_curvas(boundary_poly: Polygon, linhas_nivel: list, min_area_sliver: float):
    if not linhas_nivel:
        return None, None

    corte = unary_union([boundary_poly.boundary] + linhas_nivel)
    faces_brutas = [
        f.buffer(0) for f in polygonize(corte)
        if f.area > 1.0 and f.representative_point().within(boundary_poly.buffer(0.2))
    ]
    if len(faces_brutas) < 2:
        return None, None

    faces_reais = [f for f in faces_brutas if f.area >= min_area_sliver]
    if len(faces_reais) < 2:
        return None, None

    face_principal = max(faces_reais, key=lambda f: f.area)
    lado_a = face_principal.intersection(boundary_poly).buffer(0)
    lado_b = boundary_poly.difference(lado_a).buffer(0)

    if lado_a.is_empty or lado_b.is_empty or lado_a.area < min_area_sliver or lado_b.area < min_area_sliver:
        return None, None

    return lado_a, lado_b


@st.cache_data(show_spinner=False)
def extrair_camadas_2d_dxf(
    file_bytes: bytes,
    fator_escala: float,
    layers_curvas: tuple,
    layers_desenho: tuple,
    layer_borda: str,
    modo_ordem: str,
    inverter_ordem: bool,
    tol_gap_mm: float = 25.0,
):
    doc = abrir_dxf_robusto(file_bytes)
    msp = doc.modelspace()

    set_curvas = set(layers_curvas)
    set_desenho = set(layers_desenho)
    itens_curvas = []
    itens_borda = []
    linhas_desenho_brutas = []

    for ent in iterar_entidades_dxf(msp):
        layer = str(getattr(ent.dxf, "layer", "0"))
        if layer not in set_curvas and layer not in set_desenho and layer != layer_borda:
            continue

        dado = extrair_geometria_entidade_dxf(ent, fator_escala)
        if dado is None:
            continue
        dado["layer"] = layer

        if layer == layer_borda:
            itens_borda.append(dado)
        if layer in set_curvas:
            itens_curvas.append(dado)
        if layer in set_desenho:
            g = dado["geom"]
            if dado["tipo"] == "line":
                linhas_desenho_brutas.append(g)
            elif dado["tipo"] == "poly":
                linhas_desenho_brutas.append(LineString(g.exterior.coords))
                for interior in g.interiors:
                    linhas_desenho_brutas.append(LineString(interior.coords))

    if not itens_curvas:
        return [], (0.0, 0.0, 0.0), []

    boundary_poly = None
    if layer_borda == "__NONE__":
        for it in itens_curvas:
            if it["tipo"] == "line" and len(it["geom"].coords) >= 3:
                it["geom"] = Polygon(it["geom"].coords).buffer(0)
                it["tipo"] = "poly"
    elif layer_borda != "__AUTO__" and itens_borda:
        polys_b = [it["geom"] for it in itens_borda if it["tipo"] == "poly"]
        lns_b = [it["geom"] for it in itens_borda if it["tipo"] == "line"]
        if lns_b:
            polys_b.extend([p.buffer(0) for p in polygonize(unary_union(lns_b)) if p.area > 1.0])
        if polys_b:
            boundary_poly = max(polys_b, key=lambda g: g.area)
    else:
        tem_abertas = any(it["tipo"] == "line" for it in itens_curvas)
        polys_existentes = [it for it in itens_curvas if it["tipo"] == "poly"]

        if tem_abertas:
            linhas_abertas_union = unary_union([it["geom"] for it in itens_curvas if it["tipo"] == "line"])
            candidatos_borda = [
                it for it in polys_existentes
                if it["geom"].buffer(1.0).contains(linhas_abertas_union)
            ]
            if candidatos_borda:
                melhor_b = max(candidatos_borda, key=lambda it: it["geom"].area)
                boundary_poly = melhor_b["geom"]
                itens_curvas = [it for it in itens_curvas if it is not melhor_b]
            else:
                todas_geoms = unary_union([it["geom"] for it in itens_curvas])
                minx, miny, maxx, maxy = todas_geoms.bounds
                boundary_poly = box(minx, miny, maxx, maxy)

    if boundary_poly is None:
        polys_validos = [it for it in itens_curvas if it["tipo"] == "poly" and not it["geom"].is_empty]
        if not polys_validos:
            return [], (0.0, 0.0, 0.0), []

        cotas_z = sorted(set(it["z"] for it in polys_validos))
        layers_unicas = sorted(set(it["layer"] for it in polys_validos), key=chave_ordenacao_natural)

        modo_efetivo = modo_ordem
        if modo_efetivo == "auto":
            if len(cotas_z) > 1:
                modo_efetivo = "z"
            elif len(layers_unicas) > 1:
                modo_efetivo = "layer"
            else:
                modo_efetivo = "inclusion"

        if modo_efetivo == "z" and len(cotas_z) > 1:
            camadas = [
                unary_union([it["geom"] for it in polys_validos if it["z"] == z]).buffer(0)
                for z in cotas_z
            ]
            altura_z = max(cotas_z) - min(cotas_z)
        elif modo_efetivo == "layer" and len(layers_unicas) > 1:
            camadas = [
                unary_union([it["geom"] for it in polys_validos if it["layer"] == lyr]).buffer(0)
                for lyr in layers_unicas
            ]
            altura_z = 0.0
        else:
            polys = [it["geom"] for it in polys_validos]
            niveis = {}
            for i, p in enumerate(polys):
                pt = p.representative_point()
                prof = sum(1 for j, outro in enumerate(polys) if i != j and outro.area > p.area and outro.contains(pt))
                niveis.setdefault(prof, []).append(p)
            camadas = [unary_union(niveis[k]).buffer(0) for k in sorted(niveis.keys())]
            altura_z = 0.0

        if inverter_ordem:
            camadas = list(reversed(camadas))

        camadas_acumuladas = []
        for idx in range(len(camadas)):
            uniao_sup = unary_union(camadas[idx:]).buffer(0)
            if not uniao_sup.is_empty:
                camadas_acumuladas.append(uniao_sup)

        geral = camadas_acumuladas[0]
        minx, miny, maxx, maxy = geral.bounds

        desenho_clip = []
        if linhas_desenho_brutas:
            inter_d = MultiLineString(linhas_desenho_brutas).intersection(geral)
            desenho_clip = filtrar_linhas(inter_d, min_len=0.3)

        return camadas_acumuladas, (maxx - minx, maxy - miny, altura_z), desenho_clip

    minx, miny, maxx, maxy = boundary_poly.bounds
    diag = math.hypot(maxx - minx, maxy - miny)
    min_area_sliver = max(80.0, boundary_poly.area * 0.004)
    tol_borda = max(8.0, diag * 0.025)

    cotas_z = sorted(set(it["z"] for it in itens_curvas))
    layers_unicas = sorted(set(it["layer"] for it in itens_curvas), key=chave_ordenacao_natural)
    altura_z = (max(cotas_z) - min(cotas_z)) if len(cotas_z) > 1 else 0.0

    agrupar_por_grupo = (len(cotas_z) > 1) or (len(layers_unicas) > 1)
    grupos_curvas = {}
    if agrupar_por_grupo:
        for it in itens_curvas:
            chave = (it["layer"], it["z"]) if len(layers_unicas) > 1 else ("Z", it["z"])
            grupos_curvas.setdefault(chave, []).append(it)
    else:
        linhas_todas = [it["geom"] for it in itens_curvas if it["tipo"] == "line"]
        polys_todas = [it["geom"] for it in itens_curvas if it["tipo"] == "poly"]
        linhas_costuradas, polys_fechadas = costurar_curvas_quebradas(
            linhas_todas, boundary_poly.boundary, tol_bridge=tol_gap_mm, tol_borda=tol_borda
        )
        for idx_l, ln in enumerate(linhas_costuradas):
            grupos_curvas[("SEG", idx_l)] = [{"tipo": "line", "geom": ln, "z": 0.0, "layer": layers_unicas[0]}]
        for idx_p, pl in enumerate(polys_todas + polys_fechadas):
            grupos_curvas[("POLY", idx_p)] = [{"tipo": "poly", "geom": pl, "z": 0.0, "layer": layers_unicas[0]}]

    curvas_abertas = []
    ilhas_fechadas = []

    for _, lista_itens in grupos_curvas.items():
        z_grp = lista_itens[0]["z"]
        lyr_grp = lista_itens[0]["layer"]
        lns = [it["geom"] for it in lista_itens if it["tipo"] == "line"]
        pls = [it["geom"] for it in lista_itens if it["tipo"] == "poly"]

        if lns:
            lns_costuradas, pls_extra = costurar_curvas_quebradas(
                lns, boundary_poly.boundary, tol_bridge=tol_gap_mm, tol_borda=tol_borda
            )
            pls.extend(pls_extra)
            if lns_costuradas:
                lado_a, lado_b = dividir_terreno_por_conjunto_curvas(boundary_poly, lns_costuradas, min_area_sliver)
                if lado_a is not None and lado_b is not None:
                    curvas_abertas.append({
                        "lado_a": lado_a,
                        "lado_b": lado_b,
                        "z": z_grp,
                        "layer": lyr_grp,
                    })

        for pl in pls:
            p_clip = pl.intersection(boundary_poly).buffer(0)
            if not p_clip.is_empty and p_clip.area >= min_area_sliver and p_clip.area < boundary_poly.area * 0.98:
                ilhas_fechadas.append({
                    "poly": p_clip,
                    "z": z_grp,
                    "layer": lyr_grp,
                })

    poligonos_subida = []
    if curvas_abertas:
        idx_ancora = min(
            range(len(curvas_abertas)),
            key=lambda i: abs(curvas_abertas[i]["lado_a"].area - 0.5 * boundary_poly.area),
        )
        p_ancora = curvas_abertas[idx_ancora]["lado_a"]

        for i, c in enumerate(curvas_abertas):
            if i == idx_ancora:
                p_escolhido = p_ancora
            else:
                sa, sb = c["lado_a"], c["lado_b"]
                err_a = min(sa.difference(p_ancora).area, p_ancora.difference(sa).area)
                err_b = min(sb.difference(p_ancora).area, p_ancora.difference(sb).area)
                p_escolhido = sa if err_a <= err_b else sb

            poligonos_subida.append({
                "poly": p_escolhido,
                "z": c["z"],
                "layer": c["layer"],
            })

    for ilha in ilhas_fechadas:
        poligonos_subida.append({
            "poly": ilha["poly"],
            "z": ilha["z"],
            "layer": ilha["layer"],
        })

    desenho_clip = []
    if linhas_desenho_brutas:
        inter_d = MultiLineString(linhas_desenho_brutas).intersection(boundary_poly)
        desenho_clip = filtrar_linhas(inter_d, min_len=0.3)

    if not poligonos_subida:
        return [boundary_poly], (maxx - minx, maxy - miny, altura_z), desenho_clip

    if curvas_abertas:
        if len(cotas_z) > 1:
            correl = sum(
                (p["z"] - np.mean(cotas_z)) * (p["poly"].area - boundary_poly.area * 0.5)
                for p in poligonos_subida
            )
            if correl > 0:
                for p in poligonos_subida:
                    p["poly"] = boundary_poly.difference(p["poly"]).buffer(0)
        elif len(layers_unicas) > 1 and modo_ordem == "layer":
            mapa_lyr = {lyr: idx for idx, lyr in enumerate(layers_unicas)}
            correl = sum(
                (mapa_lyr[p["layer"]] - len(layers_unicas) / 2.0) * (p["poly"].area - boundary_poly.area * 0.5)
                for p in poligonos_subida
            )
            if correl > 0:
                for p in poligonos_subida:
                    p["poly"] = boundary_poly.difference(p["poly"]).buffer(0)

    if inverter_ordem:
        for p in poligonos_subida:
            p["poly"] = boundary_poly.difference(p["poly"]).buffer(0)

    modo_efetivo = modo_ordem
    if modo_efetivo == "auto":
        if len(cotas_z) > 1:
            modo_efetivo = "z"
        elif len(layers_unicas) > 1:
            modo_efetivo = "layer"
        else:
            modo_efetivo = "inclusion"

    if modo_efetivo == "z" and len(cotas_z) > 1:
        grupos_z = {}
        for p in poligonos_subida:
            grupos_z.setdefault(p["z"], []).append(p["poly"])
        chaves_ord = sorted(grupos_z.keys(), reverse=inverter_ordem)
        camadas_brutas = [unary_union(grupos_z[k]).buffer(0) for k in chaves_ord]
    elif modo_efetivo == "layer" and len(layers_unicas) > 1:
        grupos_l = {}
        for p in poligonos_subida:
            grupos_l.setdefault(p["layer"], []).append(p["poly"])
        chaves_ord = sorted(grupos_l.keys(), key=chave_ordenacao_natural, reverse=inverter_ordem)
        camadas_brutas = [unary_union(grupos_l[k]).buffer(0) for k in chaves_ord]
    else:
        n_p = len(poligonos_subida)
        niveis_poly = {}
        for i in range(n_p):
            pi = poligonos_subida[i]["poly"]
            area_i = pi.area
            tol_wall = max(5.0, area_i * 0.025)
            contido_em = 0
            for j in range(n_p):
                if i == j:
                    continue
                pj = poligonos_subida[j]["poly"]
                if pj.area > area_i + 2.0 and pi.difference(pj).area <= tol_wall:
                    contido_em += 1
            niveis_poly.setdefault(contido_em, []).append(pi)

        camadas_brutas = [unary_union(niveis_poly[k]).buffer(0) for k in sorted(niveis_poly.keys())]

    camadas = [boundary_poly]
    for idx in range(len(camadas_brutas)):
        uniao_nivel = unary_union(camadas_brutas[idx:]).intersection(camadas[-1]).buffer(0)
        if not uniao_nivel.is_empty and uniao_nivel.area >= min_area_sliver:
            if camadas[-1].difference(uniao_nivel).area >= min_area_sliver:
                camadas.append(uniao_nivel)

    return camadas, (maxx - minx, maxy - miny, altura_z), desenho_clip


# ==============================================================================
# 2. FAIXA VISÍVEL, MARCAÇÕES DE DESENHO, TIRAS DE ARRIMO E TEXTO NO FLANGE
# ==============================================================================

def extrair_interiores(geom):
    vazados = []
    polys = list(geom.geoms) if isinstance(geom, MultiPolygon) else [geom]
    for poly in polys:
        for interior in poly.interiors:
            p_int = Polygon(interior).buffer(0)
            if not p_int.is_empty and p_int.area > 25.0:
                vazados.append(p_int)
    return vazados


def filtrar_linhas(geom, min_len: float = 1.5):
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom] if geom.length >= min_len else []
    if isinstance(geom, MultiLineString):
        return [g for g in geom.geoms if g.length >= min_len]
    if hasattr(geom, "geoms"):
        linhas = []
        for g in geom.geoms:
            linhas.extend(filtrar_linhas(g, min_len))
        return linhas
    return []


def mesclar_linhas_seguro(geom, min_len: float = 0.01) -> list:
    linhas = filtrar_linhas(geom, min_len=min_len)
    if len(linhas) <= 1 or len(linhas) > 150:
        return linhas
    try:
        mesclada = linemerge(linhas)
        return filtrar_linhas(mesclada, min_len=min_len)
    except Exception:
        return linhas


def extrair_linhas_guia(boundary_geom, clip_poly):
    inter = boundary_geom.intersection(clip_poly.buffer(-0.2))
    return filtrar_linhas(inter, min_len=1.5)


def normalizar_angulo_leitura(angulo: float) -> float:
    angulo = angulo % 360.0
    if angulo > 180.0:
        angulo -= 360.0
    if angulo > 90.0:
        angulo -= 180.0
    elif angulo <= -90.0:
        angulo += 180.0
    return angulo


def calcular_texto_no_flange(poly: Polygon, superior_geom, guias: list, aba_cola: float, label: str):
    regiao = poly
    if superior_geom is not None:
        zona_oculta = poly.intersection(superior_geom).buffer(0)
        if not zona_oculta.is_empty and zona_oculta.area > 4.0:
            if isinstance(zona_oculta, MultiPolygon):
                regiao = max(zona_oculta.geoms, key=lambda g: g.area)
            else:
                regiao = zona_oculta

    minx, miny, maxx, maxy = regiao.bounds
    max_raio = min(maxx - minx, maxy - miny) / 2.0
    pt_centro = regiao.representative_point()
    raio_local = max(0.5, max_raio * 0.5)

    if max_raio > 0.4:
        for r in np.linspace(max_raio, 0.3, 8):
            buf = regiao.buffer(-float(r))
            if not buf.is_empty:
                pt_centro = buf.representative_point()
                raio_local = float(r)
                break

    linhas_ref = guias if guias else [regiao.exterior]
    melhor_linha = None
    menor_dist = float("inf")
    for ln in linhas_ref:
        if isinstance(ln, LineString) and ln.length > 0.5:
            d = ln.distance(pt_centro)
            if d < menor_dist:
                menor_dist = d
                melhor_linha = ln

    angulo = 0.0
    if melhor_linha is not None:
        pt_proj = nearest_points(melhor_linha, pt_centro)[0]
        dist_along = melhor_linha.project(pt_proj)
        delta = max(2.0, raio_local)
        p1 = melhor_linha.interpolate(max(0.0, dist_along - delta))
        p2 = melhor_linha.interpolate(min(melhor_linha.length, dist_along + delta))
        if p1.distance(p2) > 0.1:
            angulo = math.degrees(math.atan2(p2.y - p1.y, p2.x - p1.x))
            angulo = normalizar_angulo_leitura(angulo)

    altura_max = min(raio_local * 0.90, aba_cola * 0.45, 16.0)
    altura_final = max(1.2, altura_max)
    fator_largura_texto = max(1.8, len(label) * 0.85)

    candidato_h = altura_final
    for _ in range(7):
        w_txt = candidato_h * fator_largura_texto
        h_txt = candidato_h * 1.15
        caixa = box(-w_txt / 2.0, -h_txt / 2.0, w_txt / 2.0, h_txt / 2.0)
        caixa_rot = translate(rotate(caixa, angulo, origin=(0, 0)), xoff=pt_centro.x, yoff=pt_centro.y)
        if regiao.contains(caixa_rot):
            altura_final = candidato_h
            break
        candidato_h *= 0.80
        if candidato_h < 1.1:
            altura_final = 1.1
            break

    return pt_centro, angulo, altura_final


def gerar_pecas_visiveis(camadas, aba_cola: float, riscar_guia: bool, kerf: float, desenho_linhas: list = None):
    n = len(camadas)
    if n == 0:
        return [], 0, 0, {}

    pecas = []
    camadas_ativas = 0
    tiras_arrimo = 0
    base_interna = camadas[0].buffer(-0.25)
    geoms_cortadas_por_camada = {}
    desenho_itens = [(ln.bounds, ln) for ln in (desenho_linhas or [])]

    for i in range(n):
        atual = camadas[i]
        eh_tira_pura = False
        superior = camadas[i + 1] if i < n - 1 else None

        if superior is not None:
            visivel = atual.difference(superior).buffer(0)
            visivel_limpo = visivel.buffer(-0.2, join_style=2).buffer(0.2, join_style=2).buffer(0)

            partes_peca = []
            if not visivel_limpo.is_empty and visivel_limpo.area >= 4.0:
                peca_talude = visivel_limpo.buffer(aba_cola, join_style=2).intersection(atual).buffer(0)
                if not peca_talude.is_empty:
                    partes_peca.append(peca_talude)

            if i > 0 and not base_interna.is_empty:
                parede_bruta = superior.boundary.intersection(atual.boundary.buffer(0.25)).intersection(base_interna)
                linhas_parede = filtrar_linhas(parede_bruta, min_len=2.0)
                if linhas_parede:
                    lista_linhas = mesclar_linhas_seguro(unary_union(linhas_parede), min_len=1.5)
                    if not lista_linhas:
                        lista_linhas = linhas_parede

                    linhas_estendidas = [estender_extremidades_linha(ln, aba_cola * 2.5) for ln in lista_linhas]
                    uniao_parede = unary_union(linhas_estendidas)
                    tira_parede = (
                        uniao_parede.buffer(aba_cola, cap_style=2, join_style=2)
                        .intersection(superior)
                        .intersection(atual)
                        .buffer(0)
                    )
                    if not tira_parede.is_empty and tira_parede.area >= 4.0:
                        partes_peca.append(tira_parede)
                        if len(partes_peca) == 1:
                            eh_tira_pura = True

            if not partes_peca:
                continue

            peca_geom = unary_union(partes_peca).buffer(0)
            zona_visivel_camada = visivel
        else:
            peca_geom = atual
            zona_visivel_camada = atual

        if peca_geom.is_empty or peca_geom.area < 4.0:
            continue

        camadas_ativas += 1
        if eh_tira_pura:
            tiras_arrimo += 1

        geoms_cortadas_por_camada[i + 1] = peca_geom
        sub_poligonos = list(peca_geom.geoms) if isinstance(peca_geom, MultiPolygon) else [peca_geom]

        for poly in sub_poligonos:
            if poly.is_empty or poly.area < 4.0:
                continue

            label_str = f"L{i + 1:02d}"
            guias = []
            if superior is not None and riscar_guia and not eh_tira_pura:
                guias = extrair_linhas_guia(superior.boundary, poly)

            marcacoes_peca = []
            if desenho_itens and not eh_tira_pura:
                sup_visivel_peca = poly.intersection(zona_visivel_camada).buffer(-0.15)
                if not sup_visivel_peca.is_empty:
                    sx0, sy0, sx1, sy1 = sup_visivel_peca.bounds
                    cand_d = [
                        ln for (dx0, dy0, dx1, dy1), ln in desenho_itens
                        if not (dx1 < sx0 or dx0 > sx1 or dy1 < sy0 or dy0 > sy1)
                    ]
                    if cand_d:
                        inter_desenho = MultiLineString(cand_d).intersection(sup_visivel_peca)
                        marcacoes_peca = filtrar_linhas(inter_desenho, min_len=0.3)

            pt_texto, ang_texto, alt_texto = calcular_texto_no_flange(
                poly, superior, guias, aba_cola, label_str
            )

            if kerf > 0.0:
                poly_corte = poly.buffer(kerf / 2.0, join_style=2, mitre_limit=2.0).buffer(0)
                if poly_corte.is_empty:
                    poly_corte = poly
            else:
                poly_corte = poly

            pecas_corte_lista = list(poly_corte.geoms) if isinstance(poly_corte, MultiPolygon) else [poly_corte]
            for pc in pecas_corte_lista:
                if pc.is_empty or pc.area < 4.0:
                    continue
                pecas.append({
                    "camada": i + 1,
                    "label": label_str,
                    "geom": pc,
                    "guias": guias,
                    "marcacoes": marcacoes_peca,
                    "pt_texto": pt_texto,
                    "texto_angulo": ang_texto,
                    "texto_altura": alt_texto,
                    "area_bbox": (pc.bounds[2] - pc.bounds[0]) * (pc.bounds[3] - pc.bounds[1]),
                })

    return pecas, camadas_ativas, tiras_arrimo, geoms_cortadas_por_camada


# ==============================================================================
# 2B. PÉS DE APOIO (PRÉ-PREPARADOS PARA EXECUÇÃO INSTANTÂNEA)
# ==============================================================================

def avaliar_ponto_suporte_fast(pt: Point, camadas_prep: list, camadas_ord: list, geoms_prep_map: dict):
    for m in camadas_ord:
        if geoms_prep_map[m].contains(pt):
            return m, m - 1

    for idx, g_prep in enumerate(camadas_prep):
        if g_prep.contains(pt):
            k_teto = idx + 1
            return k_teto, k_teto - 1

    return 1, 0


def gerar_pecas_suporte(
    camadas,
    geoms_cortadas_por_camada: dict,
    espessura: float,
    lado_s: float,
    apoios_extras_internos: int,
    kerf: float,
    label_suporte: str = "support",
):
    n = len(camadas)
    if n < 2 or lado_s <= 0 or not geoms_cortadas_por_camada:
        return [], []

    camadas_ord = sorted(geoms_cortadas_por_camada.keys())
    footprint = camadas[0]
    if footprint.is_empty:
        return [], []

    geoms_prep_map = {m: prep(geoms_cortadas_por_camada[m].buffer(0.1)) for m in camadas_ord}
    camadas_prep = [prep(g.buffer(0.1)) for g in camadas]

    inset = max(lado_s * 0.5 + 0.5, 2.0)
    footprint_inset = footprint.buffer(-inset, join_style=2).buffer(0)
    if footprint_inset.is_empty:
        footprint_inset = footprint.buffer(-1.0).buffer(0)
    if footprint_inset.is_empty:
        return [], []

    polys_base = list(footprint_inset.geoms) if isinstance(footprint_inset, MultiPolygon) else [footprint_inset]
    espacamento_min = max(lado_s * 2.2, 45.0)
    pontos_apoio = []

    for poly_b in polys_base:
        ring = poly_b.exterior
        if ring.length < 4.0:
            continue

        passo = max(6.0, min(lado_s * 0.35, ring.length / 55.0))
        dists = sorted(set(
            [ring.project(Point(c)) for c in ring.coords[:-1]] +
            list(np.arange(0.0, ring.length, passo))
        ))

        amostras = []
        for d in dists:
            pt = ring.interpolate(float(d))
            m_teto, gap_camadas = avaliar_ponto_suporte_fast(pt, camadas_prep, camadas_ord, geoms_prep_map)
            amostras.append({
                "d": float(d),
                "pt": pt,
                "camada_teto": m_teto,
                "camadas_vao": gap_camadas,
            })

        if not amostras:
            continue

        tem_chao = any(a["camadas_vao"] == 0 for a in amostras)

        runs = []
        if not tem_chao:
            runs.append(amostras)
        else:
            idx_zero = next(i for i, a in enumerate(amostras) if a["camadas_vao"] == 0)
            rotacionada = amostras[idx_zero:] + amostras[:idx_zero]
            run_atual = []
            for a in rotacionada:
                if a["camadas_vao"] >= 1:
                    run_atual.append(a)
                else:
                    if run_atual:
                        runs.append(run_atual)
                        run_atual = []
            if run_atual:
                runs.append(run_atual)

        for run in runs:
            blocos_nivel = []
            for a in run:
                if not blocos_nivel or blocos_nivel[-1]["camadas_vao"] != a["camadas_vao"]:
                    blocos_nivel.append({
                        "camadas_vao": a["camadas_vao"],
                        "camada_teto": a["camada_teto"],
                        "itens": [a],
                    })
                else:
                    blocos_nivel[-1]["itens"].append(a)

            blocos_ord = sorted(blocos_nivel, key=lambda b: b["camadas_vao"], reverse=True)

            for bloco in blocos_ord:
                itens_b = bloco["itens"]
                gap_c = bloco["camadas_vao"]
                m_teto = bloco["camada_teto"]

                melhor_item = itens_b[len(itens_b) // 2]
                for it_b in itens_b:
                    if any(it_b["pt"].distance(Point(c)) < 1.0 for c in ring.coords[:-1]):
                        melhor_item = it_b
                        break

                pt_cand = melhor_item["pt"]
                if all(pt_cand.distance(p_exist["pt"]) >= espacamento_min for p_exist in pontos_apoio):
                    pontos_apoio.append({
                        "pt": pt_cand,
                        "camada_teto": m_teto,
                        "camadas_vao": gap_c,
                    })

                if len(itens_b) > 2:
                    for it_b in itens_b:
                        if all(it_b["pt"].distance(p_exist["pt"]) >= max(lado_s * 4.5, 130.0) for p_exist in pontos_apoio):
                            pontos_apoio.append({
                                "pt": it_b["pt"],
                                "camada_teto": m_teto,
                                "camadas_vao": gap_c,
                            })

    if apoios_extras_internos > 0:
        ground_geom = geoms_cortadas_por_camada.get(1, Polygon())
        zona_interna = footprint_inset.difference(ground_geom.buffer(lado_s)).buffer(0)
        if not zona_interna.is_empty:
            minx, miny, maxx, maxy = zona_interna.bounds
            passo_int = max(lado_s * 1.5, 25.0)
            candidatos_int = []
            for y in np.arange(miny + lado_s * 0.5, maxy - lado_s * 0.5 + 0.1, passo_int):
                for x in np.arange(minx + lado_s * 0.5, maxx - lado_s * 0.5 + 0.1, passo_int):
                    pt = Point(float(x), float(y))
                    if zona_interna.contains(pt):
                        m_teto, gap_c = avaliar_ponto_suporte_fast(pt, camadas_prep, camadas_ord, geoms_prep_map)
                        if gap_c >= 1:
                            dist_apoios = min([pt.distance(p["pt"]) for p in pontos_apoio], default=999.0)
                            candidatos_int.append((dist_apoios, gap_c, m_teto, pt))

            candidatos_int.sort(key=lambda item: (item[0], item[1]), reverse=True)
            adicionados = 0
            for _, gap_c, m_teto, pt in candidatos_int:
                if adicionados >= apoios_extras_internos:
                    break
                if all(pt.distance(p["pt"]) >= espacamento_min for p in pontos_apoio):
                    pontos_apoio.append({
                        "pt": pt,
                        "camada_teto": m_teto,
                        "camadas_vao": gap_c,
                    })
                    adicionados += 1

    if not pontos_apoio:
        return [], []

    pontos_apoio.sort(key=lambda item: item["camadas_vao"], reverse=True)

    resumo_alvos = [
        f"{item['camadas_vao']} camadas (H={item['camadas_vao'] * espessura:.1f}mm)"
        for item in pontos_apoio
    ]

    pecas_suporte = []

    for item in pontos_apoio:
        camada_k = item["camada_teto"]
        camadas_abaixo = item["camadas_vao"]
        altura_h = camadas_abaixo * espessura
        eh_triangulo = (camadas_abaixo >= 4)

        if eh_triangulo:
            h_tri = max(espessura, altura_h - 2.5 * espessura)
            l_perna = math.hypot(lado_s / 2.0, h_tri)

            seg1_base_interna = max(2.0, lado_s - espessura)
            seg2_perna_esq = l_perna
            seg3_perna_dir = l_perna
            seg4_aba_superior = lado_s + 0.5 * espessura

            x_dobra1 = seg1_base_interna
            x_dobra2 = x_dobra1 + seg2_perna_esq
            x_dobra3 = x_dobra2 + seg3_perna_dir
            comp_total = x_dobra3 + seg4_aba_superior

            retangulo = box(0.0, 0.0, comp_total, lado_s)
            if kerf > 0.0:
                ret_corte = retangulo.buffer(kerf / 2.0, join_style=2).buffer(0)
            else:
                ret_corte = retangulo

            vincos = [
                LineString([(x_dobra1, 0.0), (x_dobra1, lado_s)]),
                LineString([(x_dobra2, 0.0), (x_dobra2, lado_s)]),
                LineString([(x_dobra3, 0.0), (x_dobra3, lado_s)]),
            ]

            pt_centro = box(x_dobra3, 0.0, comp_total, lado_s).representative_point()
            if seg4_aba_superior >= lado_s:
                ang_txt = 0.0
                dim_larg, dim_alt = seg4_aba_superior, lado_s
            else:
                ang_txt = 90.0
                dim_larg, dim_alt = lado_s, seg4_aba_superior

            alt_txt = min(dim_alt * 0.42, (dim_larg * 0.72) / max(1.0, len(label_suporte) * 0.90), 3.6)
            alt_txt = max(1.0, alt_txt)

            pecas_suporte.append({
                "camada": camada_k,
                "label": label_suporte,
                "geom": ret_corte,
                "guias": vincos,
                "marcacoes": [],
                "pt_texto": pt_centro,
                "texto_angulo": ang_txt,
                "texto_altura": alt_txt,
                "area_bbox": comp_total * lado_s,
            })
        else:
            for _ in range(camadas_abaixo):
                quad = box(0.0, 0.0, lado_s, lado_s)
                if kerf > 0.0:
                    quad_corte = quad.buffer(kerf / 2.0, join_style=2).buffer(0)
                else:
                    quad_corte = quad

                pt_centro = quad.representative_point()
                alt_txt = min(lado_s * 0.35, (lado_s * 0.72) / max(1.0, len(label_suporte) * 0.90), 3.6)
                alt_txt = max(1.0, alt_txt)

                pecas_suporte.append({
                    "camada": camada_k,
                    "label": label_suporte,
                    "geom": quad_corte,
                    "guias": [],
                    "marcacoes": [],
                    "pt_texto": pt_centro,
                    "texto_angulo": 0.0,
                    "texto_altura": alt_txt,
                    "area_bbox": lado_s * lado_s,
                })

    return pecas_suporte, resumo_alvos


# ==============================================================================
# 3. MOTOR DE NESTING COM ROTAÇÃO DE MENOR ENVELOPE + UNIFICAÇÃO RÁPIDA
# ==============================================================================

def transformar_peca(peca, angulo: float, dx: float, dy: float):
    geom = peca["geom"] if angulo == 0 else rotate(peca["geom"], angulo, origin=(0, 0))
    geom = translate(geom, xoff=dx, yoff=dy)

    guias = [
        translate(g if angulo == 0 else rotate(g, angulo, origin=(0, 0)), xoff=dx, yoff=dy)
        for g in peca["guias"]
    ]
    marcacoes = [
        translate(m if angulo == 0 else rotate(m, angulo, origin=(0, 0)), xoff=dx, yoff=dy)
        for m in peca.get("marcacoes", [])
    ]
    pt_texto = peca["pt_texto"] if angulo == 0 else rotate(peca["pt_texto"], angulo, origin=(0, 0))
    pt_texto = translate(pt_texto, xoff=dx, yoff=dy)
    ang_texto_final = normalizar_angulo_leitura(peca["texto_angulo"] + angulo)

    return {
        "camada": peca["camada"],
        "label": peca["label"],
        "geom": geom,
        "guias": guias,
        "marcacoes": marcacoes,
        "pt_texto": pt_texto,
        "texto_angulo": ang_texto_final,
        "texto_altura": peca["texto_altura"],
    }


def unificar_linhas_corte_chapa(pecas_chapa, mesclar_linhas_comuns: bool, linhas_extras: list = None):
    aneis_corte = []
    comprimento_bruto = 0.0

    for p in pecas_chapa:
        geom = p["geom"]
        for anel in [geom.exterior] + list(geom.interiors):
            ln = LineString([(round(x, 3), round(y, 3)) for x, y in anel.coords])
            if ln.length > 0.01:
                aneis_corte.append(ln)
                comprimento_bruto += ln.length

    if not aneis_corte and not linhas_extras:
        return [], 0.0

    if not mesclar_linhas_comuns:
        linhas_simples = list(aneis_corte)
        if linhas_extras:
            linhas_simples.extend(linhas_extras)
        return linhas_simples, 0.0

    uniao_pecas = unary_union(aneis_corte) if aneis_corte else LineString()
    comprimento_pecas_final = uniao_pecas.length if not uniao_pecas.is_empty else 0.0
    economia_mm = max(0.0, comprimento_bruto - comprimento_pecas_final)

    todos = list(aneis_corte)
    if linhas_extras:
        todos.extend(linhas_extras)

    uniao_total = unary_union(todos)
    linhas_finais = mesclar_linhas_seguro(uniao_total, min_len=0.01)
    return linhas_finais, economia_mm


def gerar_cortes_reuso_chapa(pecas_chapa, chapa_w: float, chapa_h: float, folga_corte: float, min_lado: float):
    if not pecas_chapa:
        return [], [{"bbox": (0.0, 0.0, chapa_w, chapa_h), "w": chapa_w, "h": chapa_h, "area_cm2": (chapa_w * chapa_h) / 100.0}]

    margem_seg = max(folga_corte, 1.5)
    zona_ocupada = unary_union([p["geom"].buffer(margem_seg, join_style=2) for p in pecas_chapa])

    linhas_guilhotina = []
    retangulos_reuso = []

    def registrar_linha(p1, p2):
        if (abs(p1[0] - p2[0]) < 1e-3 and (abs(p1[0]) < 1e-3 or abs(p1[0] - chapa_w) < 1e-3)):
            return
        if (abs(p1[1] - p2[1]) < 1e-3 and (abs(p1[1]) < 1e-3 or abs(p1[1] - chapa_h) < 1e-3)):
            return
        linhas_guilhotina.append(LineString([p1, p2]))

    def subdividir(rx0: float, ry0: float, rx1: float, ry1: float, prof: int = 0):
        w = rx1 - rx0
        h = ry1 - ry0
        if w < min_lado or h < min_lado or prof > 20:
            return

        regiao = box(rx0, ry0, rx1, ry1)
        ocup = regiao.intersection(zona_ocupada)

        if ocup.is_empty or ocup.area < 0.5:
            retangulos_reuso.append({
                "bbox": (rx0, ry0, rx1, ry1),
                "w": w,
                "h": h,
                "area_cm2": (w * h) / 100.0,
            })
            return

        ux0, uy0, ux1, uy1 = ocup.bounds
        ux0 = max(rx0, ux0)
        uy0 = max(ry0, uy0)
        ux1 = min(rx1, ux1)
        uy1 = min(ry1, uy1)

        candidatos = []
        if (ry1 - uy1) >= min_lado and w >= min_lado:
            candidatos.append((
                w * (ry1 - uy1),
                ((rx0, uy1), (rx1, uy1)),
                (rx0, uy1, rx1, ry1),
                (rx0, ry0, rx1, uy1),
            ))
        if (uy0 - ry0) >= min_lado and w >= min_lado:
            candidatos.append((
                w * (uy0 - ry0),
                ((rx0, uy0), (rx1, uy0)),
                (rx0, ry0, rx1, uy0),
                (rx0, uy0, rx1, ry1),
            ))
        if (rx1 - ux1) >= min_lado and h >= min_lado:
            candidatos.append((
                (rx1 - ux1) * h,
                ((ux1, ry0), (ux1, ry1)),
                (ux1, ry0, rx1, ry1),
                (rx0, ry0, ux1, ry1),
            ))
        if (ux0 - rx0) >= min_lado and h >= min_lado:
            candidatos.append((
                (ux0 - rx0) * h,
                ((ux0, ry0), (ux0, ry1)),
                (rx0, ry0, ux0, ry1),
                (ux0, ry0, rx1, ry1),
            ))

        if candidatos:
            candidatos.sort(key=lambda item: item[0], reverse=True)
            _, linha_corte, rect_livre, rect_resto = candidatos[0]
            registrar_linha(linha_corte[0], linha_corte[1])
            retangulos_reuso.append({
                "bbox": rect_livre,
                "w": rect_livre[2] - rect_livre[0],
                "h": rect_livre[3] - rect_livre[1],
                "area_cm2": ((rect_livre[2] - rect_livre[0]) * (rect_livre[3] - rect_livre[1])) / 100.0,
            })
            subdividir(*rect_resto, prof + 1)
            return

        xs_cand = set()
        ys_cand = set()
        for p in pecas_chapa:
            px0, py0, px1, py1 = p["geom"].bounds
            for xc in (px0 - margem_seg, px1 + margem_seg):
                if rx0 + min_lado <= xc <= rx1 - min_lado:
                    xs_cand.add(round(xc, 2))
            for yc in (py0 - margem_seg, py1 + margem_seg):
                if ry0 + min_lado <= yc <= ry1 - min_lado:
                    ys_cand.add(round(yc, 2))

        for xc in sorted(xs_cand):
            ln = LineString([(xc, ry0), (xc, ry1)])
            if not ln.intersects(ocup):
                registrar_linha((xc, ry0), (xc, ry1))
                subdividir(rx0, ry0, xc, ry1, prof + 1)
                subdividir(xc, ry0, rx1, ry1, prof + 1)
                return

        for yc in sorted(ys_cand):
            ln = LineString([(rx0, yc), (rx1, yc)])
            if not ln.intersects(ocup):
                registrar_linha((rx0, yc), (rx1, yc))
                subdividir(rx0, ry0, rx1, yc, prof + 1)
                subdividir(rx0, yc, rx1, ry1, prof + 1)
                return

    subdividir(0.0, 0.0, chapa_w, chapa_h, 0)
    return linhas_guilhotina, retangulos_reuso


def obter_angulos_peca(peca: dict, rotacao_fina: bool) -> list:
    if not rotacao_fina:
        return [0.0, 90.0, 180.0, 270.0]

    angulos = [0.0, 90.0, 180.0, 270.0]
    try:
        mrr = peca["geom"].minimum_rotated_rectangle
        coords = list(mrr.exterior.coords)
        if len(coords) >= 3:
            ang_mrr = round(math.degrees(math.atan2(coords[1][1] - coords[0][1], coords[1][0] - coords[0][0])), 2)
            for delta in (0.0, 90.0, 180.0, 270.0):
                a = round((-ang_mrr + delta) % 360.0, 2)
                if all(abs(a - ex) > 1.0 for ex in angulos):
                    angulos.append(a)
    except Exception:
        pass

    for step_ang in (45.0, 135.0, 225.0, 315.0, 15.0, 30.0, 60.0, 75.0, 105.0, 120.0, 150.0, 165.0):
        if all(abs(step_ang - ex) > 1.5 for ex in angulos):
            angulos.append(step_ang)

    return angulos


def peca_cabe_em_folha(peca, chapa_w: float, chapa_h: float, margem_borda: float, rotacao_fina: bool = True) -> bool:
    usable_w = chapa_w - 2 * margem_borda
    usable_h = chapa_h - 2 * margem_borda
    if usable_w <= 0 or usable_h <= 0:
        return False
    for ang in obter_angulos_peca(peca, rotacao_fina):
        g_rot = peca["geom"] if ang == 0.0 else rotate(peca["geom"], ang, origin=(0, 0))
        w_r, h_r = g_rot.bounds[2] - g_rot.bounds[0], g_rot.bounds[3] - g_rot.bounds[1]
        if w_r <= usable_w and h_r <= usable_h:
            return True
    return False


def tentar_alocar_em_chapa(
    chapa: dict,
    peca: dict,
    folga_corte: float,
    margem_borda: float,
    rotacao_fina: bool = True,
) -> bool:
    chapa_w = chapa["w"]
    chapa_h = chapa["h"]
    usable_w = chapa_w - 2 * margem_borda
    usable_h = chapa_h - 2 * margem_borda
    if usable_w <= 0 or usable_h <= 0:
        return False

    folga_encaixe = folga_corte if folga_corte > 0.0 else 0.01
    angulos = obter_angulos_peca(peca, rotacao_fina)

    for idx_vazio, vazio in enumerate(chapa["vazados"]):
        vazio_seguro = vazio.buffer(-folga_encaixe)
        if vazio_seguro.is_empty or vazio_seguro.area < peca["geom"].area:
            continue
        vazio_prep = prep(vazio_seguro)
        vx0, vy0, vx1, vy1 = vazio_seguro.bounds

        for ang in angulos:
            g_rot = peca["geom"] if ang == 0.0 else rotate(peca["geom"], ang, origin=(0, 0))
            gx0, gy0, gx1, gy1 = g_rot.bounds
            if (gx1 - gx0) > (vx1 - vx0) or (gy1 - gy0) > (vy1 - vy0):
                continue

            candidatos_offset = [
                (vazio_seguro.centroid.x - g_rot.centroid.x, vazio_seguro.centroid.y - g_rot.centroid.y),
                (vx0 - gx0, vy0 - gy0),
                (vx1 - gx1, vy0 - gy0),
                (vx0 - gx0, vy1 - gy1),
                (vx1 - gx1, vy1 - gy1),
            ]
            for dx, dy in candidatos_offset:
                g_cand = translate(g_rot, xoff=dx, yoff=dy)
                if vazio_prep.contains(g_cand):
                    nova_peca = transformar_peca(peca, ang, dx, dy)
                    chapa["pecas"].append(nova_peca)
                    chapa["bboxes"].append(g_cand.bounds)
                    chapa["geoms_ocupados"].append(g_cand)
                    resto_vazio = vazio.difference(g_cand.buffer(folga_encaixe))
                    chapa["vazados"].pop(idx_vazio)
                    if not resto_vazio.is_empty:
                        sub_v = list(resto_vazio.geoms) if isinstance(resto_vazio, MultiPolygon) else [resto_vazio]
                        chapa["vazados"].extend([v for v in sub_v if v.area > 25.0])
                    chapa["vazados"].extend(extrair_interiores(g_cand))
                    return True

    bboxes_exist = chapa["bboxes"]
    geoms_exist = chapa["geoms_ocupados"]
    occ_x1 = max((b[2] for b in bboxes_exist), default=margem_borda)
    occ_y1 = max((b[3] for b in bboxes_exist), default=margem_borda)

    passo = max(14.0, min(usable_w, usable_h) / 24.0)
    folga_colisao = folga_corte - 0.02 if folga_corte > 0.02 else 0.0
    melhor_escolha = None

    for ang in angulos:
        g_rot = peca["geom"] if ang == 0.0 else rotate(peca["geom"], ang, origin=(0, 0))
        minx, miny, maxx, maxy = g_rot.bounds
        w_p, h_p = maxx - minx, maxy - miny
        if w_p > usable_w or h_p > usable_h:
            continue

        xs_set = {margem_borda}
        ys_set = {margem_borda}
        for bx0, by0, bx1, by1 in bboxes_exist:
            if bx1 + folga_corte + w_p <= chapa_w - margem_borda:
                xs_set.add(round(bx1 + folga_corte, 2))
            if bx0 - folga_corte - w_p >= margem_borda:
                xs_set.add(round(bx0 - folga_corte - w_p, 2))
            if by1 + folga_corte + h_p <= chapa_h - margem_borda:
                ys_set.add(round(by1 + folga_corte, 2))
            if by0 - folga_corte - h_p >= margem_borda:
                ys_set.add(round(by0 - folga_corte - h_p, 2))

        xs_set.update(np.round(np.arange(margem_borda, chapa_w - margem_borda - w_p + 0.1, passo), 2))
        ys_set.update(np.round(np.arange(margem_borda, chapa_h - margem_borda - h_p + 0.1, passo), 2))

        xs = sorted(xs_set)
        ys = sorted(ys_set)

        for y in ys:
            y_top = y + h_p
            if y_top > chapa_h - margem_borda + 1e-4:
                continue
            for x in xs:
                x_right = x + w_p
                if x_right > chapa_w - margem_borda + 1e-4:
                    continue

                colisoes_idx = [
                    idx_b for idx_b, (bx0, by0, bx1, by1) in enumerate(bboxes_exist)
                    if not (
                        x_right + folga_colisao <= bx0
                        or x - folga_colisao >= bx1
                        or y_top + folga_colisao <= by0
                        or y - folga_colisao >= by1
                    )
                ]

                dx, dy = x - minx, y - miny
                if not colisoes_idx:
                    new_x1 = max(occ_x1, x_right)
                    new_y1 = max(occ_y1, y_top)
                    env_area = (new_x1 - margem_borda) * (new_y1 - margem_borda)
                    custo = env_area + 0.28 * (y_top * usable_w) + 0.10 * (x_right * usable_h)
                    if melhor_escolha is None or custo < melhor_escolha[0]:
                        g_cand = translate(g_rot, xoff=dx, yoff=dy)
                        melhor_escolha = (custo, ang, dx, dy, g_cand)
                    break

                g_cand = translate(g_rot, xoff=dx, yoff=dy)
                g_teste = g_cand.buffer(-0.02) if folga_corte == 0.0 else g_cand.buffer(folga_corte * 0.5)
                bateu = False
                for idx_b in colisoes_idx:
                    if g_teste.intersects(geoms_exist[idx_b]):
                        bateu = True
                        break

                if not bateu:
                    new_x1 = max(occ_x1, x_right)
                    new_y1 = max(occ_y1, y_top)
                    env_area = (new_x1 - margem_borda) * (new_y1 - margem_borda)
                    custo = env_area + 0.28 * (y_top * usable_w) + 0.10 * (x_right * usable_h)
                    if melhor_escolha is None or custo < melhor_escolha[0]:
                        melhor_escolha = (custo, ang, dx, dy, g_cand)
                    break

    if melhor_escolha is not None:
        _, best_ang, best_dx, best_dy, best_geom = melhor_escolha
        nova_peca = transformar_peca(peca, best_ang, best_dx, best_dy)
        chapa["pecas"].append(nova_peca)
        chapa["bboxes"].append(best_geom.bounds)
        chapa["geoms_ocupados"].append(best_geom)
        chapa["vazados"].extend(extrair_interiores(best_geom))
        return True

    return False


def criar_chapa_com_primeira_peca(
    peca: dict,
    chapa_w: float,
    chapa_h: float,
    fmt_nome: str,
    folga_corte: float,
    margem_borda: float,
    rotacao_fina: bool = True,
):
    usable_w = chapa_w - 2 * margem_borda
    usable_h = chapa_h - 2 * margem_borda

    melhor_ang = 0.0
    melhor_rot = peca["geom"]
    melhor_custo = float("inf")
    cabe_algum = False

    for ang in obter_angulos_peca(peca, rotacao_fina):
        g_rot = peca["geom"] if ang == 0.0 else rotate(peca["geom"], ang, origin=(0, 0))
        w_r, h_r = g_rot.bounds[2] - g_rot.bounds[0], g_rot.bounds[3] - g_rot.bounds[1]
        if w_r <= usable_w and h_r <= usable_h:
            cabe_algum = True
            custo = (w_r * h_r) + 0.12 * (h_r * usable_w)
            if custo < melhor_custo:
                melhor_custo = custo
                melhor_ang = ang
                melhor_rot = g_rot

    estourou = not cabe_algum
    if estourou:
        g0 = peca["geom"]
        w0, h0 = g0.bounds[2] - g0.bounds[0], g0.bounds[3] - g0.bounds[1]
        if (w0 > h0) != (usable_w > usable_h):
            melhor_ang = 90.0
            melhor_rot = rotate(g0, 90.0, origin=(0, 0))
        else:
            melhor_ang = 0.0
            melhor_rot = g0

    dx = margem_borda - melhor_rot.bounds[0]
    dy = margem_borda - melhor_rot.bounds[1]
    nova_peca = transformar_peca(peca, melhor_ang, dx, dy)
    g_cand = nova_peca["geom"]

    chapa = {
        "w": float(chapa_w),
        "h": float(chapa_h),
        "fmt": fmt_nome,
        "pecas": [nova_peca],
        "bboxes": [g_cand.bounds],
        "geoms_ocupados": [g_cand],
        "vazados": extrair_interiores(g_cand),
    }
    return chapa, estourou


def empacotar_subconjunto_em_folha(
    pecas_lista: list,
    chapa_w: float,
    chapa_h: float,
    fmt_nome: str,
    folga_corte: float,
    margem_borda: float,
    rotacao_fina: bool = True,
):
    chapa, estourou = criar_chapa_com_primeira_peca(
        pecas_lista[0], chapa_w, chapa_h, fmt_nome, folga_corte, margem_borda, rotacao_fina
    )
    nao_alocadas = []
    for p in pecas_lista[1:]:
        if not tentar_alocar_em_chapa(chapa, p, folga_corte, margem_borda, rotacao_fina):
            nao_alocadas.append(p)
    return chapa, nao_alocadas, estourou


def diagramar_chapas(
    pecas,
    modo_chapa: str,
    chapa_w: float,
    chapa_h: float,
    fmt_nome_fixo: str,
    candidatos_auto: tuple,
    folga_corte: float,
    margem_borda: float,
    gerar_reuso: bool,
    min_lado_reuso: float,
    rotacao_fina: bool = True,
):
    if not pecas:
        return [], 0, 0.0

    pecas_ordenadas = sorted(pecas, key=lambda x: x["area_bbox"], reverse=True)
    chapas = []
    pecas_gigantes = 0

    if modo_chapa != "AUTO" or not candidatos_auto:
        for peca in pecas_ordenadas:
            alocada = False
            for chapa in chapas:
                if tentar_alocar_em_chapa(chapa, peca, folga_corte, margem_borda, rotacao_fina):
                    alocada = True
                    break
            if not alocada:
                nova_chapa, estourou = criar_chapa_com_primeira_peca(
                    peca, chapa_w, chapa_h, fmt_nome_fixo, folga_corte, margem_borda, rotacao_fina
                )
                if estourou:
                    pecas_gigantes += 1
                chapas.append(nova_chapa)
    else:
        candidatos_ord = sorted(candidatos_auto, key=lambda item: item[1] * item[2])
        restantes = list(pecas_ordenadas)

        while restantes:
            maior_peca = restantes[0]
            area_restante_pecas = sum(p["geom"].area for p in restantes)
            area_min_estimada = area_restante_pecas * 0.92

            cands_validos = [
                c for c in candidatos_ord
                if peca_cabe_em_folha(maior_peca, c[1], c[2], margem_borda, rotacao_fina)
            ]
            if not cands_validos:
                cands_validos = [candidatos_ord[-1]]

            cands_viaveis = [
                c for c in cands_validos
                if max(1.0, (c[1] - 2 * margem_borda) * (c[2] - 2 * margem_borda)) >= area_min_estimada
            ][:2]

            chapa_escolhida = None
            sobra_escolhida = None
            estourou_escolhida = False

            for cod, cw, ch in cands_viaveis:
                ch_teste, sobra_teste, est_teste = empacotar_subconjunto_em_folha(
                    restantes, cw, ch, cod, folga_corte, margem_borda, rotacao_fina
                )
                if len(sobra_teste) == 0:
                    chapa_escolhida = ch_teste
                    sobra_escolhida = []
                    estourou_escolhida = est_teste
                    break

            if chapa_escolhida is None:
                cod_max, cw_max, ch_max = cands_validos[-1]
                chapa_escolhida, sobra_escolhida, estourou_escolhida = empacotar_subconjunto_em_folha(
                    restantes, cw_max, ch_max, cod_max, folga_corte, margem_borda, rotacao_fina
                )

            if estourou_escolhida:
                pecas_gigantes += 1
            chapas.append(chapa_escolhida)
            restantes = sobra_escolhida

    economia_total_mm = 0.0
    mesclar_comuns = (folga_corte <= 0.05)

    for chapa in chapas:
        cw, ch = chapa["w"], chapa["h"]
        if gerar_reuso:
            linhas_reuso, retangulos_reuso = gerar_cortes_reuso_chapa(
                chapa["pecas"], cw, ch, folga_corte, min_lado_reuso
            )
        else:
            linhas_reuso, retangulos_reuso = [], []

        linhas_corte, econ_mm = unificar_linhas_corte_chapa(chapa["pecas"], mesclar_comuns, linhas_reuso)
        chapa["linhas_corte"] = linhas_corte
        chapa["retangulos_reuso"] = retangulos_reuso
        economia_total_mm += econ_mm

    return chapas, pecas_gigantes, economia_total_mm


# ==============================================================================
# 4. EXPORTAÇÃO DXF E PRÉ-VISUALIZAÇÕES 2D RÁPIDAS (LINECOLLECTION)
# ==============================================================================

def gerar_dxf_bytes(chapas):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()

    doc.layers.add("01_CUT", color=1)
    doc.layers.add("02_DRAWING_MARKINGS", color=3)
    doc.layers.add("03_GLUE_GUIDE_LABEL", color=5)
    doc.layers.add("04_SHEET_BOUNDS", color=8)

    cursor_x = 0.0

    for idx, chapa in enumerate(chapas):
        cw, ch = chapa["w"], chapa["h"]
        fmt = chapa.get("fmt", "CUSTOM")
        offset_x = cursor_x

        borda = [(offset_x, 0), (offset_x + cw, 0), (offset_x + cw, ch), (offset_x, ch)]
        msp.add_lwpolyline(borda, close=True, dxfattribs={"layer": "04_SHEET_BOUNDS"})

        tag_folha = msp.add_text(
            f"SHEET {idx + 1}: {fmt} ({cw:.0f}x{ch:.0f}mm)",
            dxfattribs={"layer": "04_SHEET_BOUNDS", "height": 4.0},
        )
        tag_folha.set_placement((offset_x, ch + 4.0), align=TextEntityAlignment.BOTTOM_LEFT)

        for linha in chapa["linhas_corte"]:
            coords = [(x + offset_x, y) for x, y in linha.coords]
            if len(coords) >= 4 and coords[0] == coords[-1]:
                msp.add_lwpolyline(coords[:-1], close=True, dxfattribs={"layer": "01_CUT"})
            else:
                msp.add_lwpolyline(coords, close=False, dxfattribs={"layer": "01_CUT"})

        for p in chapa["pecas"]:
            for marc in p.get("marcacoes", []):
                marc_pts = [(x + offset_x, y) for x, y in marc.coords]
                if len(marc_pts) >= 4 and marc_pts[0] == marc_pts[-1]:
                    msp.add_lwpolyline(marc_pts[:-1], close=True, dxfattribs={"layer": "02_DRAWING_MARKINGS"})
                else:
                    msp.add_lwpolyline(marc_pts, close=False, dxfattribs={"layer": "02_DRAWING_MARKINGS"})

            for guia in p["guias"]:
                guia_pts = [(x + offset_x, y) for x, y in guia.coords]
                msp.add_lwpolyline(guia_pts, close=False, dxfattribs={"layer": "03_GLUE_GUIDE_LABEL"})

            if p.get("label"):
                pt = p["pt_texto"]
                txt = msp.add_text(
                    p["label"],
                    dxfattribs={
                        "layer": "03_GLUE_GUIDE_LABEL",
                        "height": p["texto_altura"],
                        "rotation": p["texto_angulo"],
                    },
                )
                txt.set_placement((pt.x + offset_x, pt.y), align=TextEntityAlignment.MIDDLE_CENTER)

        for rect in chapa["retangulos_reuso"]:
            rx0, ry0, _, _ = rect["bbox"]
            rw, rh = rect["w"], rect["h"]
            cota_txt = f"{rw:.0f}x{rh:.0f}mm"
            alt_cota = min(3.0, max(1.8, (rw - 4.0) / max(1.0, len(cota_txt) * 0.72), (rh - 4.0) * 0.4))
            txt_r = msp.add_text(
                cota_txt,
                dxfattribs={
                    "layer": "03_GLUE_GUIDE_LABEL",
                    "height": alt_cota,
                    "rotation": 0.0,
                },
            )
            txt_r.set_placement((rx0 + 2.0 + offset_x, ry0 + 2.0), align=TextEntityAlignment.BOTTOM_LEFT)

        cursor_x += cw + 40.0

    stream = io.StringIO()
    doc.write(stream)
    return stream.getvalue().encode("utf-8")


def desenhar_preview_topografia(camadas, desenho_linhas=None):
    fig, ax = plt.subplots(figsize=(4.2, 3.8))
    fig.patch.set_alpha(0.0)
    minx, miny, maxx, maxy = camadas[0].bounds
    margem = max(maxx - minx, maxy - miny) * 0.03
    ax.set_xlim(minx - margem, maxx + margem)
    ax.set_ylim(miny - margem, maxy + margem)
    ax.set_aspect("equal")
    ax.axis("off")

    n = len(camadas)
    cmap = plt.get_cmap("YlGn")

    for i, geom in enumerate(camadas):
        cor_fill = cmap(0.18 + 0.68 * (i / max(1, n - 1)))
        polys = list(geom.geoms) if isinstance(geom, MultiPolygon) else [geom]
        for poly in polys:
            if poly.is_empty:
                continue
            xe, ye = poly.exterior.xy
            ax.fill(xe, ye, facecolor=cor_fill, edgecolor="#244730", linewidth=0.9, zorder=i + 1)
            for interior in poly.interiors:
                xi, yi = interior.xy
                ax.fill(xi, yi, facecolor="#FCFBF7", edgecolor="#244730", linewidth=0.8, zorder=i + 1)

        visivel = geom.difference(camadas[i + 1]) if i < n - 1 else geom
        if not visivel.is_empty and visivel.area > 15.0:
            pt = visivel.representative_point()
            ax.text(
                pt.x,
                pt.y,
                f"L{i + 1:02d}",
                fontsize=6.5,
                fontweight="bold",
                color="#16261C",
                ha="center",
                va="center",
                zorder=n + 10,
            )

    if desenho_linhas:
        segs_d = [list(ln.coords) for ln in desenho_linhas if len(ln.coords) >= 2]
        if segs_d:
            ax.add_collection(LineCollection(segs_d, colors="#1B5E3A", linewidths=0.65, alpha=0.8, zorder=n + 5))

    plt.tight_layout()
    return fig


def desenhar_preview(chapas, titulo_tpl: str):
    n_chapas = len(chapas)
    larguras = [c["w"] for c in chapas]
    alturas = [c["h"] for c in chapas]
    soma_w = sum(larguras)
    max_h = max(alturas)

    fig_w = min(13.0, max(6.0, 5.4 * n_chapas))
    fig_h = max(3.8, min(5.6, fig_w * (max_h / max(1.0, soma_w)) * 1.25))
    fig, axes = plt.subplots(
        1,
        n_chapas,
        figsize=(fig_w, fig_h),
        squeeze=False,
        gridspec_kw={"width_ratios": larguras},
    )
    fig.patch.set_alpha(0.0)
    pts_por_mm = min((fig_w * 72.0) / (soma_w + 12.0 * n_chapas), (fig_h * 72.0) / (max_h + 12.0))

    for idx, chapa in enumerate(chapas):
        cw, ch = chapa["w"], chapa["h"]
        fmt = chapa.get("fmt", "CUSTOM")
        ax = axes[0][idx]
        ax.set_xlim(-2, cw + 2)
        ax.set_ylim(-2, max_h + 2)
        ax.set_aspect("equal")
        ax.axis("off")
        ax.set_title(
            titulo_tpl.format(idx=idx + 1, fmt=fmt, w=cw, h=ch, count=len(chapa["pecas"])),
            fontsize=9.2,
            fontweight="bold",
            color="#16261C",
            pad=6,
        )

        ax.fill([0, cw, cw, 0], [0, 0, ch, ch], color="#FCFBF7", zorder=0)
        ax.plot([0, cw, cw, 0, 0], [0, 0, ch, ch, 0], color="#4D6355", linewidth=1.0, zorder=1)

        for p in chapa["pecas"]:
            geom = p["geom"]
            x_ext, y_ext = geom.exterior.xy
            ax.fill(x_ext, y_ext, color="#EFECE2", zorder=2)
            for interior in geom.interiors:
                x_int, y_int = interior.xy
                ax.fill(x_int, y_int, color="#FCFBF7", zorder=3)

        for rect in chapa["retangulos_reuso"]:
            rx0, ry0, rx1, ry1 = rect["bbox"]
            rw, rh = rect["w"], rect["h"]
            ax.fill([rx0, rx1, rx1, rx0], [ry0, ry0, ry1, ry1], color="#2E6F40", alpha=0.11, zorder=2)
            cota_txt = f"{rw:.0f}x{rh:.0f}mm"
            alt_cota = min(3.0, max(1.8, (rw - 4.0) / max(1.0, len(cota_txt) * 0.72)))
            fontsize_cota = max(4.2, alt_cota * pts_por_mm * 0.85)
            ax.text(
                rx0 + 2.0,
                ry0 + 2.0,
                cota_txt,
                color="#2E6F40",
                fontsize=fontsize_cota,
                fontweight="bold",
                ha="left",
                va="bottom",
                zorder=6,
            )

        segs_corte = [list(ln.coords) for ln in chapa["linhas_corte"] if len(ln.coords) >= 2]
        if segs_corte:
            ax.add_collection(LineCollection(segs_corte, colors="#C93B2B", linewidths=1.05, zorder=4))

        segs_marc = []
        segs_guia = []
        for p in chapa["pecas"]:
            for marc in p.get("marcacoes", []):
                if len(marc.coords) >= 2:
                    segs_marc.append(list(marc.coords))
            for guia in p["guias"]:
                if len(guia.coords) >= 2:
                    segs_guia.append(list(guia.coords))

            if p.get("label"):
                fontsize_pt = max(3.5, p["texto_altura"] * pts_por_mm * 0.75)
                ax.text(
                    p["pt_texto"].x,
                    p["pt_texto"].y,
                    p["label"],
                    color="#2563A6",
                    fontsize=fontsize_pt,
                    rotation=p["texto_angulo"],
                    rotation_mode="anchor",
                    ha="center",
                    va="center",
                    zorder=6,
                )

        if segs_marc:
            ax.add_collection(LineCollection(segs_marc, colors="#2E6F40", linewidths=0.80, zorder=5))
        if segs_guia:
            ax.add_collection(LineCollection(segs_guia, colors="#2563A6", linestyles="--", linewidths=0.85, zorder=5))

    plt.tight_layout()
    return fig


# ==============================================================================
# 5. IDENTIDADE VISUAL BEGE & VERDE SÁLVIA + CAPA + WORKSPACE + RELATO DE ERROS
# ==============================================================================

st.set_page_config(page_title="ScrapLess Lab", layout="wide")

if "ui_lang" not in st.session_state:
    st.session_state["ui_lang"] = "PT"
if "show_cover" not in st.session_state:
    st.session_state["show_cover"] = True

registrar_telemetria(evento="view", modo="COVER" if st.session_state["show_cover"] else st.session_state.get("cfg_app_mode", "TOPO"))

st.markdown(
    """
    <style>
        :root, html, body, .stApp {
            color-scheme: light !important;
        }

        .stApp, [data-testid="stAppViewContainer"] {
            background-color: #F7F4EB !important;
            color: #16261C !important;
        }
        [data-testid="stHeader"] {
            background-color: rgba(247, 244, 235, 0.94) !important;
            color: #16261C !important;
        }
        .block-container {
            padding-top: 1.5rem;
            padding-bottom: 1.8rem;
            max-width: 100%;
        }

        h1, h2, h3, h4, p, label, span, li, small,
        [data-testid="stMarkdownContainer"] p,
        [data-testid="stMarkdownContainer"] li,
        [data-testid="stWidgetLabel"] p,
        [data-testid="stWidgetLabel"] label,
        [data-testid="stRadio"] label p,
        [data-testid="stCheckbox"] label p {
            color: #16261C !important;
        }
        [data-testid="stCaptionContainer"] p,
        [data-testid="stCaptionContainer"] {
            color: #2F4938 !important;
            opacity: 1 !important;
        }

        [data-testid="stSidebar"] {
            background-color: #EAE4D3 !important;
            border-right: 1px solid #CFC6B0 !important;
        }
        [data-testid="stSidebar"] h1,
        [data-testid="stSidebar"] h2,
        [data-testid="stSidebar"] h3,
        [data-testid="stSidebar"] p,
        [data-testid="stSidebar"] label,
        [data-testid="stSidebar"] span,
        [data-testid="stSidebar"] small {
            color: #16261C !important;
        }

        div[data-baseweb="input"] > div,
        div[data-baseweb="base-input"],
        div[data-baseweb="textarea"] > div,
        div[data-baseweb="select"],
        div[data-baseweb="select"] > div,
        div[data-baseweb="select"] > div > div {
            background-color: #DCECE0 !important;
            border-color: #82AB8E !important;
            color: #16261C !important;
        }
        div[data-baseweb="select"] > div {
            border: 1.2px solid #82AB8E !important;
            border-radius: 8px !important;
        }
        div[data-baseweb="select"] span,
        div[data-baseweb="select"] input,
        div[data-baseweb="input"] input,
        div[data-baseweb="textarea"] textarea {
            background-color: transparent !important;
            color: #16261C !important;
            -webkit-text-fill-color: #16261C !important;
        }
        div[data-baseweb="select"] svg {
            fill: #2E6F40 !important;
            color: #2E6F40 !important;
        }

        div[data-baseweb="popover"],
        div[data-baseweb="popover"] > div,
        div[data-baseweb="menu"],
        ul[data-baseweb="menu"],
        ul[role="listbox"],
        div[role="listbox"] {
            background-color: #EBF4EC !important;
            border: 1px solid #82AB8E !important;
            color: #16261C !important;
        }
        li[role="option"],
        li[role="option"] > div,
        li[role="option"] span {
            background-color: #EBF4EC !important;
            color: #16261C !important;
        }
        li[role="option"]:hover,
        li[role="option"]:hover > div,
        li[role="option"]:hover span,
        li[role="option"][aria-selected="true"],
        li[role="option"][aria-selected="true"] > div,
        li[role="option"][aria-selected="true"] span {
            background-color: #C7DFCD !important;
            color: #0E2115 !important;
            font-weight: 600 !important;
        }

        button[data-testid="stNumberInputStepDown"],
        button[data-testid="stNumberInputStepUp"] {
            background-color: #C7DFCD !important;
            color: #16261C !important;
            border-left: 1px solid #8FB89A !important;
        }
        button[data-testid="stNumberInputStepDown"]:hover,
        button[data-testid="stNumberInputStepUp"]:hover {
            background-color: #B4D3BC !important;
        }
        button[data-testid="stNumberInputStepDown"] svg,
        button[data-testid="stNumberInputStepUp"] svg {
            fill: #16261C !important;
        }

        span[data-baseweb="tag"] {
            background-color: #C5DFCC !important;
            color: #112619 !important;
            border: 1px solid #82AB8E !important;
        }
        span[data-baseweb="tag"] span,
        span[data-baseweb="tag"] svg {
            color: #112619 !important;
            fill: #112619 !important;
        }

        div[data-baseweb="checkbox"] > div:first-child,
        div[data-baseweb="radio"] > div:first-child {
            border-color: #2E6F40 !important;
            background-color: #FCFBF7 !important;
        }
        div[data-baseweb="checkbox"] input:checked + div,
        div[data-baseweb="radio"] input:checked + div {
            background-color: #2E6F40 !important;
            border-color: #2E6F40 !important;
        }

        [data-testid="stFileUploaderDropzone"] {
            background-color: #E6F1E8 !important;
            border: 1.5px dashed #5B946B !important;
            border-radius: 12px !important;
            color: #16261C !important;
        }
        [data-testid="stFileUploaderDropzone"] *,
        [data-testid="stFileUploaderDropzoneInstructions"] *,
        [data-testid="stFileUploaderFile"] * {
            color: #16261C !important;
        }
        [data-testid="stFileUploaderDropzone"] button {
            background-color: #C7DFCD !important;
            color: #12291B !important;
            border: 1px solid #82AB8E !important;
            font-weight: 600 !important;
        }
        [data-testid="stFileUploaderDropzone"] button:hover {
            background-color: #B4D3BC !important;
        }

        [data-testid="stExpander"],
        [data-testid="stForm"] {
            background-color: #FCFBF7 !important;
            border: 1px solid #B5CEBB !important;
            border-radius: 12px !important;
        }
        [data-testid="stExpander"] summary,
        [data-testid="stExpander"] summary * {
            background-color: #E2EFE5 !important;
            color: #16261C !important;
            font-weight: 600 !important;
            border-radius: 9px 9px 0 0 !important;
        }

        button[kind="primary"],
        button[kind="primary"] *,
        [data-testid="baseButton-primary"],
        [data-testid="baseButton-primary"] *,
        [data-testid="stFormSubmitButton"] button,
        [data-testid="stFormSubmitButton"] button *,
        [data-testid="stDownloadButton"] button,
        [data-testid="stDownloadButton"] button * {
            background-color: #2E6F40 !important;
            color: #FFFFFF !important;
            border: none !important;
            border-radius: 8px !important;
            font-weight: 600 !important;
        }
        button[kind="primary"]:hover,
        [data-testid="baseButton-primary"]:hover,
        [data-testid="stFormSubmitButton"] button:hover,
        [data-testid="stDownloadButton"] button:hover {
            background-color: #235631 !important;
        }

        button[kind="secondary"],
        button[kind="secondary"] *,
        [data-testid="baseButton-secondary"],
        [data-testid="baseButton-secondary"] * {
            background-color: #DCECE0 !important;
            color: #142B1D !important;
            border: 1px solid #8EB89A !important;
            border-radius: 8px !important;
            font-weight: 600 !important;
        }
        button[kind="secondary"]:hover,
        [data-testid="baseButton-secondary"]:hover {
            background-color: #C7DFCD !important;
        }

        div[data-testid="stMetric"] {
            background-color: #E6F1E8 !important;
            border: 1px solid #B5CEBB !important;
            border-radius: 10px !important;
            padding: 10px 14px !important;
        }
        div[data-testid="stMetricLabel"] * {
            color: #2F4938 !important;
            font-weight: 600 !important;
        }
        div[data-testid="stMetricValue"] * {
            color: #142B1D !important;
        }

        [data-testid="stAlert"] {
            background-color: #E2EFE5 !important;
            border: 1px solid #96BDA0 !important;
            color: #16261C !important;
        }
        [data-testid="stAlert"] * {
            color: #16261C !important;
        }

        .cover-hero {
            background: linear-gradient(135deg, #E2EFE5 0%, #F7F4EB 65%, #EAE4D3 100%);
            border: 1px solid #B5CEBB;
            border-radius: 18px;
            padding: 2.6rem 2.8rem;
            margin-top: 0.5rem;
            margin-bottom: 1.5rem;
            box-shadow: 0 6px 24px rgba(46, 111, 64, 0.07);
        }
        .cover-badge {
            display: inline-block;
            background-color: #CFE5D5;
            color: #1A4726 !important;
            font-size: 0.74rem;
            font-weight: 700;
            letter-spacing: 0.08em;
            padding: 5px 12px;
            border-radius: 999px;
            border: 1px solid #96BDA0;
            margin-bottom: 0.9rem;
        }
        .cover-title {
            font-size: 2.75rem;
            font-weight: 800;
            color: #12291B !important;
            line-height: 1.12;
            margin-bottom: 0.75rem;
        }
        .cover-lead {
            font-size: 1.08rem;
            color: #263D2F !important;
            max-width: 780px;
            line-height: 1.55;
            margin-bottom: 0.4rem;
        }
        .cover-card {
            background-color: #FCFBF7;
            border: 1px solid #CFC6B0;
            border-top: 4px solid #2E6F40;
            border-radius: 12px;
            padding: 1.35rem 1.3rem;
            height: 100%;
            min-height: 185px;
        }
        .cover-card-title {
            font-size: 1.02rem;
            font-weight: 700;
            color: #142B1D !important;
            margin-bottom: 0.5rem;
        }
        .cover-card-desc {
            font-size: 0.90rem;
            color: #2F4938 !important;
            line-height: 1.48;
        }
        .cover-steps-bar {
            background-color: #E6F1E8;
            border: 1px solid #B5CEBB;
            border-radius: 10px;
            padding: 0.85rem 1.2rem;
            text-align: center;
            color: #142B1D !important;
            font-weight: 600;
            font-size: 0.90rem;
            margin-top: 1.3rem;
            margin-bottom: 1.2rem;
        }

        .ad-rail-label {
            font-size: 0.68rem;
            letter-spacing: 0.08em;
            text-transform: uppercase;
            color: #3D5746 !important;
            font-weight: 700;
            text-align: center;
            margin-bottom: 6px;
        }
        .ad-slot-card {
            border: 1.5px dashed #8EB89A;
            background-color: #E9F3EB;
            border-radius: 10px;
            padding: 16px 12px;
            text-align: center;
            color: #263D2F !important;
            display: flex;
            flex-direction: column;
            justify-content: center;
            align-items: center;
            margin-bottom: 14px;
        }
    </style>
    """,
    unsafe_allow_html=True,
)


def renderizar_caixa_relato_erro(t: dict, contexto_atual: dict):
    st.divider()
    st.subheader(f"🛠️ {t['rep_title']}")
    st.caption(t["rep_desc"])

    files_ativos = st.session_state.get("saved_files_list", [])
    nomes_ativos = [n for n, _ in files_ativos]

    with st.form("form_report_bug", clear_on_submit=True):
        c_rep1, c_rep2 = st.columns([1.2, 1.0])
        with c_rep1:
            cat_sel = st.selectbox(t["rep_cat"], options=t["rep_cats"], key="rep_cat_input")
        with c_rep2:
            contato_val = st.text_input(t["rep_contact"], key="rep_contact_input")

        msg_val = st.text_area(t["rep_msg"], placeholder=t["rep_msg_ph"], height=95, key="rep_msg_input")

        auth_ativos = False
        if nomes_ativos:
            auth_ativos = st.checkbox(
                t["rep_auth_active"].format(files=", ".join(nomes_ativos)),
                value=True,
                key="rep_auth_active_chk",
            )

        up_extra = st.file_uploader(
            t["rep_extra_file"],
            type=["dxf", "obj", "stl"],
            key="rep_extra_uploader",
        )
        auth_extra = st.checkbox(t["rep_auth_extra"], value=True, key="rep_auth_extra_chk")

        enviado = st.form_submit_button(t["rep_submit"], type="primary")

        if enviado:
            if not msg_val.strip():
                st.warning(t["rep_err_empty"])
            else:
                arquivos_enviar = []
                if auth_ativos and files_ativos:
                    arquivos_enviar.extend(files_ativos)
                if up_extra is not None and auth_extra:
                    arquivos_enviar.append((up_extra.name, up_extra.getvalue()))

                rid, _ = salvar_relato_erro(
                    categoria=cat_sel,
                    descricao=msg_val.strip(),
                    contato=contato_val.strip(),
                    arquivos_autorizados=arquivos_enviar,
                    contexto_tecnico=contexto_atual,
                )
                st.success(t["rep_ok"].format(rid=rid))


# ==============================================================================
# ROTA 1: TELA DE CAPA (ANTES DO PROGRAMA)
# ==============================================================================

if st.session_state["show_cover"]:
    _, col_cover_main, _ = st.columns([0.6, 5.0, 0.6])
    with col_cover_main:
        c_top_l, c_top_r = st.columns([5.5, 1.0])
        with c_top_r:
            lang = st.radio(
                "Language",
                options=["EN", "PT"],
                horizontal=True,
                label_visibility="collapsed",
                key="ui_lang",
            )
        t = TEXTOS[lang]

        st.markdown(
            f"""
            <div class="cover-hero">
                <div class="cover-badge">🌿 {t["cover_badge"]}</div>
                <div class="cover-title">{t["cover_title"]}</div>
                <div class="cover-lead">{t["cover_lead"]}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        col_btn_start, _ = st.columns([1.6, 3.4])
        with col_btn_start:
            if st.button(t["cover_cta"], type="primary", use_container_width=True, key="btn_enter_app"):
                st.session_state["show_cover"] = False
                st.rerun()

        st.write("")
        cc1, cc2, cc3 = st.columns(3, gap="medium")
        with cc1:
            st.markdown(
                f"""
                <div class="cover-card">
                    <div class="cover-card-title">⛰️ {t["cover_f1_t"]}</div>
                    <div class="cover-card-desc">{t["cover_f1_d"]}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with cc2:
            st.markdown(
                f"""
                <div class="cover-card">
                    <div class="cover-card-title">🧩 {t["cover_f2_t"]}</div>
                    <div class="cover-card-desc">{t["cover_f2_d"]}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with cc3:
            st.markdown(
                f"""
                <div class="cover-card">
                    <div class="cover-card-title">♻️ {t["cover_f3_t"]}</div>
                    <div class="cover-card-desc">{t["cover_f3_d"]}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )

        st.markdown(f'<div class="cover-steps-bar">{t["cover_steps"]}</div>', unsafe_allow_html=True)
        renderizar_caixa_relato_erro(t, {"tela": "COVER"})
        st.caption(t["footer"])


# ==============================================================================
# ROTA 2: ÁREA DE TRABALHO DO PROGRAMA + BARRA VERTICAL DE ANÚNCIOS
# ==============================================================================

else:
    with st.sidebar:
        lang_curr = st.session_state["ui_lang"]
        t_side = TEXTOS[lang_curr]

        st.header(t_side["sec_mode"])
        app_mode = st.radio(
            t_side["app_mode"],
            options=["TOPO", "NEST"],
            index=0,
            format_func=lambda k: TEXTOS[st.session_state["ui_lang"]]["mode_opts"][k],
            key="cfg_app_mode",
        )
        rotacao_fina = st.checkbox(t_side["fine_rotation"], value=True, key="cfg_fine_rotation")
        if app_mode == "NEST":
            gravar_id_livre = st.checkbox(t_side["label_free_parts"], value=False, key="cfg_label_free_parts")
        else:
            gravar_id_livre = False

        st.header(t_side["sec_sheet"])
        opcoes_preset = ["AUTO", "CUSTOM"] + list(PRESETS_CHAPA.keys())
        preset_sel = st.selectbox(
            t_side["sheet_preset"],
            options=opcoes_preset,
            index=0,
            format_func=lambda k: (
                TEXTOS[st.session_state["ui_lang"]]["preset_auto"] if k == "AUTO"
                else (TEXTOS[st.session_state["ui_lang"]]["preset_custom"] if k == "CUSTOM" else PRESETS_CHAPA[k][0])
            ),
            key="cfg_sheet_preset",
        )

        candidatos_auto = []
        if preset_sel == "AUTO":
            familia_sel = st.selectbox(
                t_side["auto_family"],
                options=["ALL", "ISO", "US"],
                format_func=lambda k: TEXTOS[st.session_state["ui_lang"]]["auto_family_opts"][k],
                key="cfg_auto_family",
            )
            c_bed1, c_bed2 = st.columns(2)
            with c_bed1:
                max_bed_w = st.number_input(t_side["max_bed_w"], min_value=150.0, max_value=3000.0, value=900.0, step=10.0, key="cfg_max_bed_w")
            with c_bed2:
                max_bed_h = st.number_input(t_side["max_bed_h"], min_value=150.0, max_value=3000.0, value=650.0, step=10.0, key="cfg_max_bed_h")

            for cod, (_, pw, ph, fam) in PRESETS_CHAPA.items():
                if familia_sel != "ALL" and fam != familia_sel:
                    continue
                if (pw <= max_bed_w and ph <= max_bed_h) or (ph <= max_bed_w and pw <= max_bed_h):
                    candidatos_auto.append((cod, pw, ph))
            if not candidatos_auto:
                candidatos_auto = [("CUSTOM", max_bed_w, max_bed_h)]

            chapa_w, chapa_h, fmt_nome_fixo = max_bed_w, max_bed_h, "AUTO"
        elif preset_sel == "CUSTOM":
            chapa_w = st.number_input(t_side["sheet_w"], min_value=50.0, max_value=3000.0, value=600.0, step=10.0, key="cfg_sheet_w")
            chapa_h = st.number_input(t_side["sheet_h"], min_value=50.0, max_value=3000.0, value=400.0, step=10.0, key="cfg_sheet_h")
            fmt_nome_fixo = "CUSTOM"
        else:
            _, chapa_w, chapa_h, _ = PRESETS_CHAPA[preset_sel]
            fmt_nome_fixo = preset_sel

        margem_borda = st.number_input(t_side["edge_margin"], min_value=0.0, max_value=50.0, value=5.0, step=1.0, key="cfg_edge_margin")
        folga_corte = st.number_input(t_side["part_gap"], min_value=0.0, max_value=20.0, value=0.0, step=0.5, key="cfg_part_gap")
        kerf = st.number_input(t_side["kerf"], min_value=0.0, max_value=2.0, value=0.15, step=0.01, format="%.2f", key="cfg_kerf")
        gerar_reuso = st.checkbox(t_side["reuse_cuts"], value=True, key="cfg_reuse_cuts")
        min_lado_reuso = st.number_input(
            t_side["min_reuse"], min_value=10.0, max_value=500.0, value=30.0, step=5.0, disabled=not gerar_reuso, key="cfg_min_reuse"
        )

        if app_mode == "TOPO":
            st.header(t_side["sec_terrain"])
            espessura = st.number_input(t_side["thickness"], min_value=0.5, max_value=20.0, value=2.0, step=0.5, key="cfg_thickness")
            aba_cola = st.number_input(t_side["glue_flange"], min_value=2.0, max_value=150.0, value=30.0, step=1.0, key="cfg_glue_flange")
            riscar_guia = st.checkbox(t_side["score_guide"], value=True, key="cfg_score_guide")

            st.header(t_side["sec_supports"])
            gerar_suportes = st.checkbox(t_side["gen_supports"], value=True, key="cfg_gen_supports")
            lado_suporte = st.number_input(
                t_side["support_side"], min_value=5.0, max_value=200.0, value=30.0, step=2.0, disabled=not gerar_suportes, key="cfg_support_side"
            )
            apoios_extras = st.number_input(
                t_side["extra_supports"], min_value=0, max_value=15, value=0, step=1, disabled=not gerar_suportes, key="cfg_extra_supports"
            )
            placeholder_info_suporte = st.empty()
        else:
            espessura = 2.0
            aba_cola = 30.0
            riscar_guia = False
            gerar_suportes = False
            lado_suporte = 30.0
            apoios_extras = 0
            placeholder_info_suporte = st.empty()

        st.header(t_side["sec_scale"])
        unidade_mm = st.selectbox(
            t_side["unit_in"],
            options=[1.0, 10.0, 1000.0],
            format_func=lambda x: TEXTOS[st.session_state["ui_lang"]]["unit_opts"][x],
            key="cfg_unit_in",
        )

        escalas_padrao = ["1:1", "1:2", "1:5", "1:10", "1:20", "1:25", "1:50", "1:75", "1:100", "1:200", "1:250", "1:500", "1:1000", "Custom"]
        escala_sel = st.selectbox(t_side["scale_preset"], options=escalas_padrao, index=0, key="cfg_scale_preset")
        if escala_sel == "Custom":
            denom_escala = st.number_input(t_side["scale_custom"], min_value=0.01, max_value=100000.0, value=150.0, step=10.0, key="cfg_scale_custom")
        else:
            denom_escala = float(escala_sel.split(":")[1])

        fator_escala = unidade_mm / denom_escala
        if app_mode == "TOPO":
            eixo_vertical = st.radio(t_side["up_axis"], options=["Z", "Y"], horizontal=True, key="cfg_up_axis")
        else:
            eixo_vertical = "Z"

        # Painel discreto de Administração / Download de Métricas e Relatos
        st.divider()
        with st.expander(t_side["admin_title"], expanded=False):
            pin_correto = obter_segredo("ADMIN_PIN", "scrapless2026")
            pin_digitado = st.text_input(t_side["admin_pin"], type="password", key="admin_pin_box")
            if pin_digitado == pin_correto:
                tot_ac, tot_pr, tot_dl, tot_seg, _ = ler_resumo_telemetria()
                st.metric(t_side["admin_acessos"], f"{tot_ac}")
                st.metric(t_side["admin_usos"], f"{tot_pr} ({tot_dl} DXFs)")
                mins_tot = tot_seg / 60.0
                st.metric(t_side["admin_tempo"], f"{mins_tot:.1f} min")

                if os.path.exists(METRICS_CSV_PATH):
                    with open(METRICS_CSV_PATH, "rb") as f_csv:
                        st.download_button(
                            label=t_side["admin_dl_csv"],
                            data=f_csv.read(),
                            file_name="usage_metrics.csv",
                            mime="text/csv",
                            key="btn_admin_dl_csv",
                        )
                st.download_button(
                    label=t_side["admin_dl_zip"],
                    data=gerar_pacote_admin_zip(),
                    file_name="scrapless_logs_e_relatos.zip",
                    mime="application/zip",
                    key="btn_admin_dl_zip",
                )

    col_workspace, col_ad_rail = st.columns([4.6, 1.0], gap="large")

    with col_workspace:
        col_title, col_back, col_lang = st.columns([4.8, 0.85, 0.95])
        with col_lang:
            lang = st.radio(
                "Language",
                options=["EN", "PT"],
                horizontal=True,
                label_visibility="collapsed",
                key="ui_lang",
            )
        t = TEXTOS[lang]

        with col_back:
            if st.button(t["btn_back_cover"], type="secondary", use_container_width=True, key="btn_back_to_cover"):
                st.session_state["show_cover"] = True
                st.rerun()

        with col_title:
            st.title("🌿 ScrapLess Lab")
            st.caption(t["subtitle"])

        if app_mode == "TOPO":
            arquivo_topo = st.file_uploader(
                t["uploader_topo"], type=["obj", "stl", "dxf"], key="uploader_topo_single"
            )
            if arquivo_topo is not None:
                st.session_state["saved_files_list"] = [(arquivo_topo.name, arquivo_topo.getvalue())]
        else:
            arquivos_up = st.file_uploader(
                t["uploader_nest"], type=["dxf"], accept_multiple_files=True, key="uploader_nest_multi"
            )
            if arquivos_up:
                st.session_state["saved_files_list"] = [(f.name, f.getvalue()) for f in arquivos_up]

        files_list = st.session_state.get("saved_files_list", [])
        contexto_sessao = {
            "modo": app_mode,
            "preset_chapa": preset_sel,
            "escala": escala_sel,
            "unidade_mm": unidade_mm,
            "espessura": espessura,
            "aba_cola": aba_cola,
            "lado_suporte": lado_suporte,
            "ultimo_erro": st.session_state.get("last_error_trace", ""),
        }

        if files_list:
            nomes_ativos = ", ".join(item[0] for item in files_list)
            st.caption(t["active_file_badge"].format(name=nomes_ativos))

            file_sig = "_".join(f"{n}_{len(b)}" for n, b in files_list)
            if st.session_state.get("last_processed_sig") != f"{app_mode}_{file_sig}":
                st.session_state["last_processed_sig"] = f"{app_mode}_{file_sig}"
                registrar_telemetria(evento="process", modo=app_mode, arquivo_nome=nomes_ativos)

            # ==================================================================
            # FLUXO A: FATIAMENTO TOPOGRÁFICO (3D OBJ/STL OU CURVAS DXF)
            # ==================================================================
            if app_mode == "TOPO":
                nome_arquivo, bytes_arquivo = files_list[0]
                ext = nome_arquivo.split(".")[-1].lower()

                layers_selecionadas = ()
                layers_desenho_sel = ()
                layer_borda_sel = "__AUTO__"
                modo_ordem_sel = "auto"
                inverter_ordem_sel = False
                tol_gap_sel = 25.0

                if ext == "dxf":
                    try:
                        layers_disp, contagem_layers, curvas_sug, desenho_sug, borda_sug = inspecionar_layers_multi_dxf(
                            ((nome_arquivo, bytes_arquivo),)
                        )
                    except Exception as exc:
                        st.session_state["last_error_trace"] = traceback.format_exc()
                        st.error(t["err_read"].format(err=exc))
                        layers_disp, contagem_layers, curvas_sug, desenho_sug, borda_sug = [], {}, [], [], "__AUTO__"

                    if layers_disp:
                        with st.expander(t["dxf_box_title"], expanded=True):
                            c_dxf1, c_dxf2 = st.columns(2)
                            with c_dxf1:
                                layers_selecionadas = tuple(
                                    st.multiselect(
                                        t["dxf_contour_layers"],
                                        options=layers_disp,
                                        default=curvas_sug,
                                        format_func=lambda lyr: f"{lyr} ({contagem_layers.get(lyr, 0)})",
                                        key=f"dxf_contours_{file_sig}",
                                    )
                                )
                            with c_dxf2:
                                layers_desenho_sel = tuple(
                                    st.multiselect(
                                        t["dxf_drawing_layers"],
                                        options=layers_disp,
                                        default=desenho_sug,
                                        format_func=lambda lyr: f"{lyr} ({contagem_layers.get(lyr, 0)})",
                                        key=f"dxf_markings_{file_sig}",
                                    )
                                )

                            c_dxf3, c_dxf4, c_dxf5, c_dxf6 = st.columns([1.3, 1.35, 0.85, 0.8])
                            with c_dxf3:
                                opcoes_borda = ["__AUTO__", "__NONE__"] + layers_disp
                                idx_borda_default = opcoes_borda.index(borda_sug) if borda_sug in opcoes_borda else 0
                                layer_borda_sel = st.selectbox(
                                    t["dxf_boundary_layer"],
                                    options=opcoes_borda,
                                    index=idx_borda_default,
                                    format_func=lambda x: (
                                        TEXTOS[st.session_state["ui_lang"]]["dxf_boundary_auto"] if x == "__AUTO__"
                                        else (TEXTOS[st.session_state["ui_lang"]]["dxf_boundary_none"] if x == "__NONE__" else f"{x} ({contagem_layers.get(x, 0)})")
                                    ),
                                    key=f"dxf_boundary_{file_sig}",
                                )
                            with c_dxf4:
                                modo_ordem_sel = st.selectbox(
                                    t["dxf_order_mode"],
                                    options=["auto", "inclusion", "z", "layer"],
                                    format_func=lambda k: TEXTOS[st.session_state["ui_lang"]]["dxf_order_opts"][k],
                                    key=f"dxf_order_{file_sig}",
                                )
                            with c_dxf5:
                                tol_gap_sel = st.number_input(
                                    t["dxf_gap_tol"], min_value=0.0, max_value=200.0, value=25.0, step=5.0, key=f"dxf_gap_{file_sig}"
                                )
                            with c_dxf6:
                                st.write("")
                                st.write("")
                                inverter_ordem_sel = st.checkbox(t["dxf_invert"], value=False, key=f"dxf_invert_{file_sig}")

                with st.spinner(t["spinner"]):
                    desenho_linhas = []
                    truncado_3d = False
                    try:
                        if ext in ("obj", "stl"):
                            camadas, dims, truncado_3d = extrair_camadas_3d(
                                bytes_arquivo, ext, espessura, fator_escala, eixo_vertical
                            )
                        else:
                            camadas, dims, desenho_linhas = extrair_camadas_2d_dxf(
                                bytes_arquivo,
                                fator_escala,
                                layers_selecionadas,
                                layers_desenho_sel,
                                layer_borda_sel,
                                modo_ordem_sel,
                                inverter_ordem_sel,
                                tol_gap_sel,
                            )
                    except Exception as exc:
                        st.session_state["last_error_trace"] = traceback.format_exc()
                        st.error(t["err_read"].format(err=exc))
                        camadas = []

                    if truncado_3d:
                        st.warning(t["warn_3d_slices"])

                    if not camadas:
                        st.error(t["err_empty"])
                    else:
                        st.sidebar.info(t["model_info"].format(w=dims[0], d=dims[1], h=dims[2], n=len(camadas)))

                        pecas_terreno, camadas_ativas, tiras_arrimo, geoms_por_camada = gerar_pecas_visiveis(
                            camadas, aba_cola, riscar_guia, kerf, desenho_linhas=desenho_linhas
                        )

                        if gerar_suportes:
                            pecas_suporte, resumo_alvos = gerar_pecas_suporte(
                                camadas,
                                geoms_por_camada,
                                espessura,
                                lado_suporte,
                                int(apoios_extras),
                                kerf,
                                label_suporte=t["support_label"],
                            )
                            if resumo_alvos:
                                placeholder_info_suporte.caption(
                                    t["support_side_info"].format(
                                        s=lado_suporte,
                                        area=lado_suporte ** 2,
                                        targets=" • ".join(resumo_alvos),
                                    )
                                )
                            else:
                                placeholder_info_suporte.caption(t["support_none_info"])
                        else:
                            pecas_suporte = []

                        todas_pecas = pecas_terreno + pecas_suporte
                        chapas, pecas_gigantes, _ = diagramar_chapas(
                            todas_pecas,
                            preset_sel,
                            chapa_w,
                            chapa_h,
                            fmt_nome_fixo,
                            tuple(candidatos_auto),
                            folga_corte,
                            margem_borda,
                            gerar_reuso,
                            min_lado_reuso,
                            rotacao_fina=rotacao_fina,
                        )
                        dxf_final = gerar_dxf_bytes(chapas)

                        if pecas_gigantes > 0:
                            st.warning(t["warn_oversize"].format(count=pecas_gigantes))

                        area_total_chapas = sum(c["w"] * c["h"] for c in chapas)
                        area_pecas = sum(p["geom"].area for p in todas_pecas)
                        aproveitamento = (area_pecas / max(1.0, area_total_chapas)) * 100.0

                        todos_retangulos = [r for c in chapas for r in c["retangulos_reuso"]]
                        area_reuso_cm2 = sum(r["area_cm2"] for r in todos_retangulos)
                        resumo_chapas = " + ".join(c["fmt"] for c in chapas)

                        c1, c2, c3, c4, c5, c6 = st.columns(6)
                        c1.metric(t["m_layers"], f"{camadas_ativas}")
                        c2.metric(t["m_risers"], f"{tiras_arrimo}")
                        c3.metric(t["m_supports"], f"{len(pecas_suporte)}")
                        c4.metric(t["m_sheets"], f"{len(chapas)} ({resumo_chapas})")
                        c5.metric(t["m_yield"], f"{aproveitamento:.1f}%")
                        c6.metric(t["m_reusable"], f"{len(todos_retangulos)} ({area_reuso_cm2:.0f} cm²)")

                        st.write("")
                        col_sheets, col_topo = st.columns([2.25, 1.0], gap="medium")

                        with col_sheets:
                            st.subheader(t["preview_title"])
                            st.caption(t["preview_caption"])
                            fig = desenhar_preview(chapas, t["sheet_card"])
                            st.pyplot(fig, width="stretch")
                            plt.close(fig)

                            nome_saida = nome_arquivo.rsplit(".", 1)[0] + "_scrapless.dxf"
                            if st.download_button(
                                label=t["dl_btn"],
                                data=dxf_final,
                                file_name=nome_saida,
                                mime="application/dxf",
                                type="primary",
                            ):
                                registrar_telemetria(evento="download", modo="TOPO", arquivo_nome=nome_arquivo)

                        with col_topo:
                            st.subheader(t["topo_preview_title"])
                            st.caption(t["topo_preview_caption"])
                            fig_topo = desenhar_preview_topografia(camadas, desenho_linhas=desenho_linhas)
                            st.pyplot(fig_topo, width="stretch")
                            plt.close(fig_topo)

            # ==================================================================
            # FLUXO B: ORGANIZAÇÃO LIVRE DE PEÇAS (QUALQUER DXF)
            # ==================================================================
            else:
                dxf_files = tuple((n, b) for n, b in files_list if n.lower().endswith(".dxf"))
                if not dxf_files:
                    st.error(t["err_empty"])
                else:
                    try:
                        layers_disp, contagem_layers, curvas_sug, desenho_sug, _ = inspecionar_layers_multi_dxf(dxf_files)
                    except Exception as exc:
                        st.session_state["last_error_trace"] = traceback.format_exc()
                        st.error(t["err_read"].format(err=exc))
                        layers_disp, contagem_layers, curvas_sug, desenho_sug = [], {}, [], []

                    layers_corte_sel = tuple(layers_disp)
                    layers_grav_sel = ()
                    modo_leitura_nest = "auto"
                    ignorar_moldura_sel = True

                    if layers_disp:
                        with st.expander(t["nest_box_title"], expanded=True):
                            cn1, cn2 = st.columns(2)
                            with cn1:
                                layers_corte_sel = tuple(
                                    st.multiselect(
                                        t["nest_cut_layers"],
                                        options=layers_disp,
                                        default=curvas_sug,
                                        format_func=lambda lyr: f"{lyr} ({contagem_layers.get(lyr, 0)})",
                                        key=f"nest_cut_{file_sig}",
                                    )
                                )
                            with cn2:
                                layers_grav_sel = tuple(
                                    st.multiselect(
                                        t["nest_engrave_layers"],
                                        options=layers_disp,
                                        default=desenho_sug,
                                        format_func=lambda lyr: f"{lyr} ({contagem_layers.get(lyr, 0)})",
                                        key=f"nest_grav_{file_sig}",
                                    )
                                )
                            cn3, cn4 = st.columns([1.4, 1.2])
                            with cn3:
                                modo_leitura_nest = st.selectbox(
                                    t["nest_read_mode"],
                                    options=["auto", "closed_only", "polygonize_all"],
                                    format_func=lambda k: TEXTOS[st.session_state["ui_lang"]]["nest_read_opts"][k],
                                    key=f"nest_read_{file_sig}",
                                )
                            with cn4:
                                st.write("")
                                st.write("")
                                ignorar_moldura_sel = st.checkbox(
                                    t["nest_ignore_frame"], value=True, key=f"nest_frame_{file_sig}"
                                )

                    with st.spinner(t["spinner"]):
                        try:
                            todas_pecas, total_vazados = extrair_pecas_livres_dxf(
                                dxf_files,
                                fator_escala,
                                layers_corte_sel,
                                layers_grav_sel,
                                modo_leitura_nest,
                                ignorar_moldura_sel,
                                kerf,
                                gravar_id_livre,
                            )
                        except Exception as exc:
                            st.session_state["last_error_trace"] = traceback.format_exc()
                            st.error(t["err_read"].format(err=exc))
                            todas_pecas, total_vazados = [], 0

                        if not todas_pecas:
                            st.error(t["err_empty"])
                        else:
                            st.sidebar.info(t["parts_info"].format(n=len(todas_pecas)))

                            chapas, pecas_gigantes, economia_mm = diagramar_chapas(
                                todas_pecas,
                                preset_sel,
                                chapa_w,
                                chapa_h,
                                fmt_nome_fixo,
                                tuple(candidatos_auto),
                                folga_corte,
                                margem_borda,
                                gerar_reuso,
                                min_lado_reuso,
                                rotacao_fina=rotacao_fina,
                            )
                            dxf_final = gerar_dxf_bytes(chapas)

                            if pecas_gigantes > 0:
                                st.warning(t["warn_oversize"].format(count=pecas_gigantes))

                            area_total_chapas = sum(c["w"] * c["h"] for c in chapas)
                            area_pecas = sum(p["geom"].area for p in todas_pecas)
                            aproveitamento = (area_pecas / max(1.0, area_total_chapas)) * 100.0

                            todos_retangulos = [r for c in chapas for r in c["retangulos_reuso"]]
                            area_reuso_cm2 = sum(r["area_cm2"] for r in todos_retangulos)
                            resumo_chapas = " + ".join(c["fmt"] for c in chapas)

                            c1, c2, c3, c4, c5, c6 = st.columns(6)
                            c1.metric(t["m_total_parts"], f"{len(todas_pecas)}")
                            c2.metric(t["m_holes"], f"{total_vazados}")
                            c3.metric(t["m_saved_cut"], f"{economia_mm:.0f} mm")
                            c4.metric(t["m_sheets"], f"{len(chapas)} ({resumo_chapas})")
                            c5.metric(t["m_yield"], f"{aproveitamento:.1f}%")
                            c6.metric(t["m_reusable"], f"{len(todos_retangulos)} ({area_reuso_cm2:.0f} cm²)")

                            st.write("")
                            st.subheader(t["preview_title"])
                            st.caption(t["preview_caption"])
                            fig = desenhar_preview(chapas, t["sheet_card"])
                            st.pyplot(fig, width="stretch")
                            plt.close(fig)

                            base_nome = files_list[0][0].rsplit(".", 1)[0]
                            nome_saida = f"{base_nome}_nested_scrapless.dxf"
                            if st.download_button(
                                label=t["dl_btn"],
                                data=dxf_final,
                                file_name=nome_saida,
                                mime="application/dxf",
                                type="primary",
                            ):
                                registrar_telemetria(evento="download", modo="NEST", arquivo_nome=nomes_ativos)

        # Caixa de relato de erros / envio de arquivo com autorização na parte inferior
        renderizar_caixa_relato_erro(t, contexto_sessao)

        st.divider()
        st.caption(t["footer"])

    # Barra vertical direita reservada para futuros anúncios
    with col_ad_rail:
        st.markdown(f'<div class="ad-rail-label">{t["ad_header"]}</div>', unsafe_allow_html=True)

        st.markdown(
            f"""
            <div class="ad-slot-card" style="min-height: 290px;">
                <div style="font-weight: 600; font-size: 0.85rem; margin-bottom: 6px;">{t["ad_slot_1_title"]}</div>
                <div style="font-size: 0.74rem; line-height: 1.35;">{t["ad_slot_1_desc"]}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        st.markdown(
            f"""
            <div class="ad-slot-card" style="min-height: 290px;">
                <div style="font-weight: 600; font-size: 0.85rem; margin-bottom: 6px;">{t["ad_slot_2_title"]}</div>
                <div style="font-size: 0.74rem; line-height: 1.35;">{t["ad_slot_2_desc"]}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )