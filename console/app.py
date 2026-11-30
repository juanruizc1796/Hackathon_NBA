"""
console/app.py — Consola de negocio para el motor NBA Claro.

Funcionalidades:
  1. Panel de configuración actual (campañas, reglas, parámetros)
  2. Intérprete de lenguaje natural → propuesta de cambio + diff visual
  3. Confirmación o rechazo del cambio (con historial)
  4. Ejecución del motor y visualización de resultados
  5. Comparativa antes/después del cambio

Arrancar:  streamlit run console/app.py -- --config config/ --clientes data/clientes.csv
"""

import sys
import json
import time
import hashlib
from pathlib import Path
from datetime import datetime

import pandas as pd
import streamlit as st

# Para el simulador de impacto
try:
    from engine.simulator import simular, ResultadoSimulacion, FunnelCapa
    _SIMULATOR_OK = True
except Exception:
    _SIMULATOR_OK = False

# Ajustar path para importar desde el raíz del proyecto
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from console.nl_interpreter import NLInterpreter, MockAdapter, OpenAIAdapter, AnthropicAdapter, _auto_adapter, InterpretacionNL

# ---------------------------------------------------------------------------
# Configuración global de la página
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="NBA Console — Claro",
    page_icon="📡",
    layout="wide",
    initial_sidebar_state="expanded",
)

# CSS — identidad visual Claro (fondo blanco/gris claro)
st.markdown("""
<style>
    /* Fondo general blanco */
    .stApp { background-color: #f5f5f5; }
    [data-testid="stSidebar"] { background-color: #ffffff; border-right: 1px solid #e0e0e0; }
    [data-testid="stSidebar"] * { color: #1a1a1a !important; }

    /* Header principal */
    .main-header {
        background: linear-gradient(90deg, #E40520 0%, #9B0016 100%);
        padding: 1.4rem 2rem;
        border-radius: 10px;
        margin-bottom: 1.5rem;
        color: white;
        box-shadow: 0 2px 8px rgba(228,5,32,0.25);
    }
    .main-header h1 { margin: 0; font-size: 1.6rem; font-weight: 700; letter-spacing: -0.3px; }
    .main-header p  { margin: 0.3rem 0 0; opacity: 0.88; font-size: 0.9rem; }

    /* Tarjetas de diff */
    .diff-add { background: #e8f5e9; border-left: 3px solid #22c55e; padding: 0.4rem 0.8rem; border-radius: 4px; margin: 3px 0; color: #166534; font-family: monospace; }
    .diff-rem { background: #fef2f2; border-left: 3px solid #ef4444; padding: 0.4rem 0.8rem; border-radius: 4px; margin: 3px 0; color: #991b1b; font-family: monospace; }
    .diff-nul { background: #f3f4f6; border-left: 3px solid #9ca3af; padding: 0.4rem 0.8rem; border-radius: 4px; margin: 3px 0; color: #6b7280; font-family: monospace; }

    /* Historial */
    .hist-entry {
        background: #ffffff;
        border: 1px solid #e5e7eb;
        border-radius: 8px;
        padding: 0.7rem 1rem;
        margin-bottom: 0.5rem;
        font-size: 0.85rem;
        box-shadow: 0 1px 3px rgba(0,0,0,0.05);
    }
    .hist-entry .ts { color: #9ca3af; font-size: 0.75rem; }

    /* Badges de confianza */
    .badge-alta  { background: #dcfce7; color: #166534; padding: 2px 10px; border-radius: 12px; font-size: 0.75rem; font-weight: 600; }
    .badge-media { background: #fef9c3; color: #854d0e; padding: 2px 10px; border-radius: 12px; font-size: 0.75rem; font-weight: 600; }
    .badge-baja  { background: #fee2e2; color: #991b1b; padding: 2px 10px; border-radius: 12px; font-size: 0.75rem; font-weight: 600; }

    /* Botón primario con rojo Claro */
    .stButton > button[kind="primary"] {
        background-color: #E40520 !important;
        border-color: #E40520 !important;
        color: white !important;
    }
    .stButton > button[kind="primary"]:hover {
        background-color: #c0001a !important;
        border-color: #c0001a !important;
    }

    /* Tabs */
    [data-testid="stTabs"] [data-baseweb="tab"] { font-weight: 500; }
    [data-testid="stTabs"] [aria-selected="true"] { color: #E40520 !important; border-bottom-color: #E40520 !important; }
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Helpers de path / estado de sesión
# ---------------------------------------------------------------------------

def _init_state():
    defaults = {
        "config_dir":       str(ROOT / "config"),
        "clientes_path":    str(ROOT / "config" / "clientes.csv"),
        "output_path":      str(ROOT / "output" / "parrilla.csv"),
        "historial":        [],          # lista de dicts {ts, instruccion, cambios, estado}
        "ultimo_resultado": None,        # dict con métricas del último run
        "pendiente":        None,        # InterpretacionNL pendiente de confirmación
        "parrilla_df":          None,        # resultado del último run
        "usar_llm":             False,
        "sim_base":             None,        # ResultadoSimulacion config actual
        "sim_propuesta":        None,        # ResultadoSimulacion config propuesta
        "resultado_antes":      None,        # snapshot run ANTES de aplicar cambio
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v

_init_state()

def _interpreter() -> NLInterpreter:
    adapter = _auto_adapter()
    return NLInterpreter(config_dir=st.session_state.config_dir, adapter=adapter)

def _leer_campanas() -> pd.DataFrame:
    p = Path(st.session_state.config_dir) / "config_campanas.csv"
    return pd.read_csv(p) if p.exists() else pd.DataFrame()

def _leer_reglas() -> pd.DataFrame:
    p = Path(st.session_state.config_dir) / "config_reglas.csv"
    return pd.read_csv(p) if p.exists() else pd.DataFrame()

def _leer_parametros() -> pd.DataFrame:
    p = Path(st.session_state.config_dir) / "config_parametros.csv"
    return pd.read_csv(p) if p.exists() else pd.DataFrame()

def _badge_confianza(c: str) -> str:
    return f'<span class="badge-{c}">{c.upper()}</span>'

def _cambios_a_dict(cambios) -> list[dict]:
    """Convierte objetos CambioConfig a dicts compatibles con el simulador."""
    result = []
    for c in cambios:
        d = {}
        for attr in ["archivo", "operacion", "clave", "campo", "valor_nuevo", "valor_actual"]:
            if hasattr(c, attr):
                d[attr] = getattr(c, attr)
        result.append(d)
    return result


def _render_funnel_comparison(sim_base: "ResultadoSimulacion", sim_prop: "ResultadoSimulacion"):
    """Renderiza el funnel antes/después como tabla + gráfico."""
    import streamlit as st

    etapas = ["Total clientes", "Pasan elegibilidad", "Con score válido", "Asignados (con cupo)"]

    # Tabla comparativa
    filas = []
    for base_capa, prop_capa in zip(sim_base.funnel, sim_prop.funnel):
        delta = prop_capa.clientes_salen - base_capa.clientes_salen
        signo = "▲" if delta > 0 else ("▼" if delta < 0 else "—")
        color = "#22c55e" if delta > 0 else ("#ef4444" if delta < 0 else "#9ca3af")
        filas.append({
            "Etapa":        base_capa.nombre,
            "Actual":       f"{base_capa.clientes_salen:,}",
            "Propuesto":    f"{prop_capa.clientes_salen:,}",
            "Δ":            f"{signo} {abs(delta):,}",
            "_color_delta": color,
        })

    # Renderizar como HTML minimalista
    html_rows = ""
    for f in filas:
        html_rows += f"""
        <tr>
            <td style='padding:6px 12px;border-bottom:1px solid #e5e7eb;font-weight:500'>{f['Etapa']}</td>
            <td style='padding:6px 12px;border-bottom:1px solid #e5e7eb;text-align:right'>{f['Actual']}</td>
            <td style='padding:6px 12px;border-bottom:1px solid #e5e7eb;text-align:right'>{f['Propuesto']}</td>
            <td style='padding:6px 12px;border-bottom:1px solid #e5e7eb;text-align:right;color:{f['_color_delta']};font-weight:600'>{f['Δ']}</td>
        </tr>"""

    st.markdown(f"""
<table style='width:100%;border-collapse:collapse;font-size:0.9rem;background:#fff;border-radius:8px;overflow:hidden;box-shadow:0 1px 4px rgba(0,0,0,0.08)'>
<thead>
  <tr style='background:#f9fafb'>
    <th style='padding:8px 12px;text-align:left;color:#374151;font-weight:600'>Etapa</th>
    <th style='padding:8px 12px;text-align:right;color:#374151;font-weight:600'>Actual</th>
    <th style='padding:8px 12px;text-align:right;color:#374151;font-weight:600'>Propuesto</th>
    <th style='padding:8px 12px;text-align:right;color:#374151;font-weight:600'>Δ</th>
  </tr>
</thead>
<tbody>{html_rows}</tbody>
</table>
""", unsafe_allow_html=True)

    # Métricas resumen
    st.markdown("<br>", unsafe_allow_html=True)
    col1, col2, col3 = st.columns(3)
    delta_asig = sim_prop.asignados - sim_base.asignados
    delta_cob  = sim_prop.cobertura_pct - sim_base.cobertura_pct
    delta_ve   = sim_prop.valor_esperado_total - sim_base.valor_esperado_total

    col1.metric("Asignados",        f"{sim_prop.asignados:,}",         delta=f"{delta_asig:+,}")
    col2.metric("Cobertura",        f"{sim_prop.cobertura_pct:.1f}%",  delta=f"{delta_cob:+.1f}%")
    col3.metric("Valor esperado",   f"{sim_prop.valor_esperado_total:,.1f}", delta=f"{delta_ve:+,.1f}")


def _render_motivos_exclusion(sim_base: "ResultadoSimulacion", sim_prop: "ResultadoSimulacion"):
    """Tabla de motivos de exclusión en la capa de elegibilidad."""
    # Unir motivos de ambas simulaciones
    todos_motivos: set[str] = set()
    capa_eleg_base = sim_base.funnel[1] if len(sim_base.funnel) > 1 else None
    capa_eleg_prop = sim_prop.funnel[1] if len(sim_prop.funnel) > 1 else None

    if capa_eleg_base:
        todos_motivos.update(capa_eleg_base.motivos.keys())
    if capa_eleg_prop:
        todos_motivos.update(capa_eleg_prop.motivos.keys())

    if not todos_motivos:
        st.caption("No se detectaron exclusiones en la capa de elegibilidad.")
        return

    filas = []
    for motivo in sorted(todos_motivos):
        n_base = capa_eleg_base.motivos.get(motivo, 0) if capa_eleg_base else 0
        n_prop = capa_eleg_prop.motivos.get(motivo, 0) if capa_eleg_prop else 0
        delta  = n_prop - n_base
        total  = sim_base.total_clientes
        filas.append({
            "Regla / motivo": motivo,
            "Actual":    n_base,
            "Propuesto": n_prop,
            "Δ":         delta,
            "% base":    f"{n_base/total*100:.1f}%" if total > 0 else "—",
        })

    filas.sort(key=lambda x: x["Propuesto"], reverse=True)

    df_motivos = pd.DataFrame(filas)

    def _color_delta(val):
        if isinstance(val, (int, float)):
            if val > 0:   return "color: #ef4444; font-weight: 600"
            if val < 0:   return "color: #22c55e; font-weight: 600"
        return ""

    styled = df_motivos.style.map(_color_delta, subset=["Δ"])
    st.dataframe(styled, use_container_width=True, hide_index=True)


def _registrar_historial(instruccion: str, cambios: list, estado: str):
    st.session_state.historial.insert(0, {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "instruccion": instruccion,
        "cambios": cambios,
        "estado": estado,
    })

# ---------------------------------------------------------------------------
# Encabezado principal
# ---------------------------------------------------------------------------

st.markdown("""
<div class="main-header">
    <h1>📡 NBA Console — Motor de Orquestación</h1>
    <p>Configura campañas, reglas y parámetros en lenguaje natural. Los cambios se aplican al motor sin tocar código.</p>
</div>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Sidebar — ajustes de paths y estado del motor
# ---------------------------------------------------------------------------

with st.sidebar:
    st.markdown("### ⚙️ Configuración")

    config_dir = st.text_input("Directorio de config", value=st.session_state.config_dir)
    st.session_state.config_dir = config_dir

    clientes_path = st.text_input("Archivo de clientes", value=st.session_state.clientes_path)
    st.session_state.clientes_path = clientes_path

    st.divider()
    st.markdown("### 📊 Estado rápido")

    df_camp = _leer_campanas()
    df_regl = _leer_reglas()
    df_parm = _leer_parametros()

    n_campanas_activas = int(df_camp["activa"].sum()) if not df_camp.empty else 0
    n_reglas_activas   = int(df_regl["activa"].sum()) if not df_regl.empty else 0
    n_params           = len(df_parm)

    col1, col2 = st.columns(2)
    col1.metric("Campañas activas", n_campanas_activas)
    col2.metric("Reglas activas",   n_reglas_activas)
    st.metric("Parámetros",        n_params)

    st.divider()
    st.caption("v1.0 · Hackathon Claro 2026")

# ---------------------------------------------------------------------------
# Tabs principales
# ---------------------------------------------------------------------------

tab_nl, tab_config, tab_motor, tab_historial = st.tabs([
    "💬 Lenguaje Natural",
    "🔧 Configuración actual",
    "🚀 Ejecutar motor",
    "📋 Historial de cambios",
])

# ============================================================
# TAB 1: Lenguaje Natural
# ============================================================

with tab_nl:
    st.markdown("### Instrucción en lenguaje de negocio")
    st.caption("Escribe qué quieres cambiar. El sistema traduce la instrucción, **simula el impacto** sobre la base de clientes y te pide confirmación antes de aplicar.")

    # Ejemplos rápidos
    ejemplos = [
        "Pausa la campaña de terminales",
        "Cambia el cupo de asesor a 3000",
        "El máximo de contactos por semana debe ser 2",
        "Activa la campaña de terminales",
        "Quiero lanzar una nueva campaña",
        "Sube el umbral de score de canal a 0.30",
    ]

    with st.expander("💡 Ejemplos de instrucciones"):
        cols = st.columns(2)
        for idx, ej in enumerate(ejemplos):
            if cols[idx % 2].button(ej, key=f"ej_{idx}", use_container_width=True):
                st.session_state["_input_nl"] = ej
                st.session_state["sim_base"]      = None
                st.session_state["sim_propuesta"] = None

    instruccion = st.text_area(
        "Instrucción",
        value=st.session_state.get("_input_nl", ""),
        placeholder="Ej: Pausa la campaña de terminales hasta fin de mes",
        height=100,
        label_visibility="collapsed",
    )

    col_btn1, col_btn2 = st.columns([1, 5])
    interpretar_btn = col_btn1.button("🔍 Interpretar", type="primary", use_container_width=True)

    if interpretar_btn and instruccion.strip():
        # Limpiar simulaciones anteriores al re-interpretar
        st.session_state["sim_base"]      = None
        st.session_state["sim_propuesta"] = None
        with st.spinner("Interpretando instrucción…"):
            try:
                interp = _interpreter()
                resultado: InterpretacionNL = interp.interpretar(instruccion.strip())
                st.session_state.pendiente = resultado
            except Exception as e:
                st.error(f"Error al interpretar: {e}")
                st.session_state.pendiente = None

    # ── Mostrar resultado de la interpretación ───────────────────────────
    pend: InterpretacionNL | None = st.session_state.get("pendiente")
    if pend:
        st.divider()
        st.markdown("#### Interpretación del motor")

        col_ent, col_conf = st.columns([4, 1])
        col_ent.markdown(f"**{pend.entendimiento}**")
        col_conf.markdown(_badge_confianza(pend.confianza), unsafe_allow_html=True)

        if pend.es_ambigua:
            st.warning("⚠️ La instrucción es ambigua. Aclara antes de aplicar.")
            if pend.advertencias:
                for adv in pend.advertencias:
                    st.info(f"ℹ️ {adv}")
        else:
            if pend.advertencias:
                for adv in pend.advertencias:
                    st.warning(f"⚠️ {adv}")

            if pend.cambios:
                # ── Diff de configuración ────────────────────────────────
                st.markdown("#### Cambios propuestos en configuración")
                for cambio in pend.cambios:
                    with st.container():
                        st.markdown(f"""
<div style='background:#fafafa;border:1px solid #e5e7eb;border-radius:8px;padding:1rem;margin-bottom:0.5rem'>
<b style='color:#E40520'>{cambio.archivo}</b> &nbsp;·&nbsp; <code>{cambio.clave}</code>
{f'&nbsp;·&nbsp; <code>{cambio.campo}</code>' if cambio.campo else ''}
<br><br>
<div class='diff-rem'>− {cambio.valor_actual}</div>
<div class='diff-add'>+ {cambio.valor_nuevo}</div>
<div style='margin-top:0.5rem;color:#6b7280;font-size:0.85rem'>{cambio.descripcion}</div>
</div>
""", unsafe_allow_html=True)

                # ── Simulación de impacto ────────────────────────────────
                st.divider()
                st.markdown("#### 🔬 Preview de impacto sobre clientes")

                clientes_ok_sim = Path(st.session_state.clientes_path).exists()
                config_ok_sim   = Path(st.session_state.config_dir).exists()

                if not _SIMULATOR_OK:
                    st.warning("⚠️ El simulador no pudo cargarse. Revisa que engine/simulator.py existe.")
                elif not clientes_ok_sim or not config_ok_sim:
                    st.warning("⚠️ Para ver el preview de impacto, verifica que el archivo de clientes y el directorio de config estén configurados correctamente en el sidebar.")
                else:
                    # Botón para correr la simulación
                    sim_base = st.session_state.get("sim_base")
                    sim_prop = st.session_state.get("sim_propuesta")
                    sim_listo = sim_base is not None and sim_prop is not None

                    if not sim_listo:
                        if st.button("⚡ Simular impacto antes de aplicar", use_container_width=True):
                            cambios_dict = _cambios_a_dict(pend.cambios)
                            with st.spinner("Simulando configuración actual…"):
                                try:
                                    sim_base = simular(
                                        config_dir=st.session_state.config_dir,
                                        clientes_path=st.session_state.clientes_path,
                                        cambios_config=None,
                                    )
                                    st.session_state["sim_base"] = sim_base
                                except Exception as e:
                                    st.error(f"Error en simulación base: {e}")

                            if sim_base is not None:
                                with st.spinner("Simulando configuración propuesta…"):
                                    try:
                                        sim_prop = simular(
                                            config_dir=st.session_state.config_dir,
                                            clientes_path=st.session_state.clientes_path,
                                            cambios_config=cambios_dict,
                                        )
                                        st.session_state["sim_propuesta"] = sim_prop
                                        sim_listo = True
                                    except Exception as e:
                                        st.error(f"Error en simulación propuesta: {e}")

                    if sim_listo:
                        sim_base = st.session_state["sim_base"]
                        sim_prop = st.session_state["sim_propuesta"]

                        # Funnel comparativo
                        st.markdown("##### Funnel de clientes: Actual vs Propuesto")
                        _render_funnel_comparison(sim_base, sim_prop)

                        # Motivos de exclusión
                        st.markdown("##### 🔎 Motivos de exclusión en Capa 1 (Elegibilidad)")
                        st.caption("Los valores en Δ positivos (rojo) indican más clientes excluidos con el cambio propuesto; negativos (verde) menos excluidos.")
                        _render_motivos_exclusion(sim_base, sim_prop)

                        # Distribución por canal
                        col_can_base, col_can_prop = st.columns(2)
                        with col_can_base:
                            st.markdown("**Por canal — Actual**")
                            if sim_base.por_canal:
                                df_can = pd.DataFrame.from_dict(sim_base.por_canal, orient="index", columns=["Clientes"])
                                st.bar_chart(df_can)
                            else:
                                st.caption("Sin datos")

                        with col_can_prop:
                            st.markdown("**Por canal — Propuesto**")
                            if sim_prop.por_canal:
                                df_can = pd.DataFrame.from_dict(sim_prop.por_canal, orient="index", columns=["Clientes"])
                                st.bar_chart(df_can)
                            else:
                                st.caption("Sin datos")

                # ── Botones de acción ────────────────────────────────────
                st.divider()
                col_ok, col_no, _ = st.columns([1, 1, 4])

                if col_ok.button("✅ Aplicar cambios", type="primary", use_container_width=True):
                    try:
                        # Capturar resultado actual antes del cambio (para comparativa post)
                        parrilla_df_actual = st.session_state.get("parrilla_df")
                        if parrilla_df_actual is not None:
                            asig_antes = parrilla_df_actual[parrilla_df_actual["estado"] == "asignado"]
                            st.session_state["resultado_antes"] = {
                                "asignados":   len(asig_antes),
                                "cobertura":   len(asig_antes) / len(parrilla_df_actual) * 100,
                                "ve_total":    asig_antes["valor_esperado_asignado"].sum() if "valor_esperado_asignado" in asig_antes.columns else 0,
                            }

                        interp = _interpreter()
                        aplicados = interp.aplicar(pend)
                        _registrar_historial(pend.instruccion_original, aplicados, "✅ Aplicado")
                        st.success(f"✅ Cambios aplicados: {len(aplicados)}")
                        for a in aplicados:
                            st.write(f"  → {a}")

                        # Re-ejecutar motor automáticamente
                        output_path = Path(st.session_state.output_path)
                        output_path.parent.mkdir(parents=True, exist_ok=True)

                        with st.spinner("Re-ejecutando motor con la nueva configuración…"):
                            t0 = time.time()
                            try:
                                from orchestrator import run
                                # run() retorna parrilla completa con valor_esperado_asignado
                                parrilla = run(
                                    config_dir=st.session_state.config_dir,
                                    clientes_path=st.session_state.clientes_path,
                                    output_path=str(output_path),
                                    verbose=False,
                                )
                                elapsed = time.time() - t0
                                st.session_state.parrilla_df = parrilla

                                asig_despues = parrilla[parrilla["estado"] == "asignado"]
                                res_despues = {
                                    "ts":            datetime.now().strftime("%H:%M:%S"),
                                    "total":         len(parrilla),
                                    "asignados":     len(asig_despues),
                                    "sin_accion":    len(parrilla) - len(asig_despues),
                                    "pct_cobertura": len(asig_despues) / len(parrilla) * 100,
                                    "ve_total":      asig_despues["valor_esperado_asignado"].sum() if "valor_esperado_asignado" in asig_despues.columns else 0,
                                    "runtime":       elapsed,
                                }
                                st.session_state.ultimo_resultado = res_despues

                                # Comparativa antes/después
                                res_antes = st.session_state.get("resultado_antes")
                                if res_antes:
                                    st.markdown("#### Comparativa antes / después del cambio")
                                    cc1, cc2, cc3 = st.columns(3)
                                    delta_a = res_despues["asignados"] - res_antes["asignados"]
                                    delta_c = res_despues["pct_cobertura"] - res_antes["cobertura"]
                                    delta_v = res_despues["ve_total"] - res_antes["ve_total"]
                                    cc1.metric("Asignados",     f"{res_despues['asignados']:,}",        delta=f"{delta_a:+,}")
                                    cc2.metric("Cobertura",     f"{res_despues['pct_cobertura']:.1f}%", delta=f"{delta_c:+.1f}%")
                                    cc3.metric("Valor esperado",f"{res_despues['ve_total']:,.1f}",      delta=f"{delta_v:+,.1f}")
                                else:
                                    st.info(f"Motor re-ejecutado en {elapsed:.1f}s — ve a la pestaña 'Ejecutar motor' para ver los resultados.")

                            except Exception as e:
                                st.error(f"Los cambios se aplicaron, pero hubo un error al re-ejecutar el motor: {e}")

                        # Limpiar estado pendiente
                        st.session_state.pendiente   = None
                        st.session_state["sim_base"] = None
                        st.session_state["sim_propuesta"] = None
                        time.sleep(0.5)
                        st.rerun()
                    except Exception as e:
                        st.error(f"Error al aplicar: {e}")

                if col_no.button("❌ Cancelar", use_container_width=True):
                    _registrar_historial(pend.instruccion_original, [], "❌ Cancelado")
                    st.session_state.pendiente        = None
                    st.session_state["sim_base"]      = None
                    st.session_state["sim_propuesta"] = None
                    st.rerun()

            else:
                st.info("No se generaron cambios para esta instrucción.")

# ============================================================
# TAB 2: Configuración actual
# ============================================================

with tab_config:
    st.markdown("### Campañas")

    df_camp = _leer_campanas()
    if not df_camp.empty:
        def _style_activa(val):
            return "background-color: #0d2b0d; color: #86efac" if val == 1 else "background-color: #2b0d0d; color: #fca5a5"

        styled = df_camp.style.map(_style_activa, subset=["activa"])
        st.dataframe(styled, use_container_width=True, hide_index=True)
    else:
        st.warning("No se encontró config_campanas.csv")

    st.markdown("### Reglas")
    df_regl = _leer_reglas()
    if not df_regl.empty:
        # Filtros
        col_f1, col_f2 = st.columns(2)
        tipo_sel    = col_f1.multiselect("Tipo", options=df_regl["tipo"].unique().tolist(),    default=df_regl["tipo"].unique().tolist())
        alcance_sel = col_f2.multiselect("Alcance", options=df_regl["alcance_nivel"].unique().tolist(), default=df_regl["alcance_nivel"].unique().tolist())
        solo_activas = st.checkbox("Solo activas", value=False)

        mask = df_regl["tipo"].isin(tipo_sel) & df_regl["alcance_nivel"].isin(alcance_sel)
        if solo_activas:
            mask &= df_regl["activa"] == 1

        st.dataframe(df_regl[mask], use_container_width=True, hide_index=True)
    else:
        st.warning("No se encontró config_reglas.csv")

    st.markdown("### Parámetros")
    df_parm = _leer_parametros()
    if not df_parm.empty:
        busqueda = st.text_input("🔍 Filtrar parámetro", placeholder="ej: canal, pesos, umbral")
        if busqueda:
            df_parm = df_parm[df_parm["parametro"].str.contains(busqueda, case=False)]
        st.dataframe(df_parm, use_container_width=True, hide_index=True)
    else:
        st.warning("No se encontró config_parametros.csv")

# ============================================================
# TAB 3: Ejecutar motor
# ============================================================

with tab_motor:
    st.markdown("### Ejecutar motor NBA")

    clientes_ok = Path(st.session_state.clientes_path).exists()
    config_ok   = Path(st.session_state.config_dir).exists()

    col_s1, col_s2 = st.columns(2)
    col_s1.markdown(f"{'✅' if clientes_ok else '❌'} Clientes: `{st.session_state.clientes_path}`")
    col_s2.markdown(f"{'✅' if config_ok else '❌'} Config:   `{st.session_state.config_dir}`")

    if not clientes_ok:
        st.error("No se encontró el archivo de clientes. Ajusta el path en el sidebar.")
    elif not config_ok:
        st.error("No se encontró el directorio de configuración.")
    else:
        if st.button("▶️ Ejecutar motor completo", type="primary"):
            output_path = Path(st.session_state.output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)

            with st.spinner("Ejecutando motor (puede tomar unos segundos)…"):
                t0 = time.time()
                try:
                    from orchestrator import run
                    # run() retorna la parrilla completa (con valor_esperado_asignado);
                    # el CSV guarda solo las columnas del jurado
                    parrilla = run(
                        config_dir=st.session_state.config_dir,
                        clientes_path=st.session_state.clientes_path,
                        output_path=str(output_path),
                        verbose=False,
                    )
                    elapsed = time.time() - t0

                    st.session_state.parrilla_df = parrilla

                    asignados  = parrilla[parrilla["estado"] == "asignado"]
                    sin_accion = parrilla[parrilla["estado"] != "asignado"]
                    ve_total   = (
                        asignados["valor_esperado_asignado"].sum()
                        if "valor_esperado_asignado" in asignados.columns else 0
                    )

                    st.session_state.ultimo_resultado = {
                        "ts":            datetime.now().strftime("%H:%M:%S"),
                        "total":         len(parrilla),
                        "asignados":     len(asignados),
                        "sin_accion":    len(sin_accion),
                        "pct_cobertura": len(asignados) / len(parrilla) * 100,
                        "ve_total":      ve_total,
                        "runtime":       elapsed,
                    }
                except Exception as e:
                    st.error(f"Error al ejecutar el motor: {e}")

    # Mostrar resultados del último run
    res = st.session_state.get("ultimo_resultado")
    if res:
        st.divider()
        st.markdown(f"#### Resultado — {res['ts']}")

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Clientes procesados", f"{res['total']:,}")
        c2.metric("Asignados",           f"{res['asignados']:,}")
        c3.metric("Cobertura",           f"{res['pct_cobertura']:.1f}%")
        c4.metric("Valor esperado total",f"{res['ve_total']:,.1f}")

        st.caption(f"⏱ Runtime: {res['runtime']:.1f}s")

        parrilla_df = st.session_state.parrilla_df
        if parrilla_df is not None:
            st.markdown("#### Muestra de resultados (top 50)")

            col_f1, col_f2 = st.columns(2)
            estado_f = col_f1.selectbox("Estado", ["todos", "asignado", "sin_accion"])
            canal_f  = col_f2.selectbox("Canal", ["todos"] + (
                parrilla_df["canal"].dropna().unique().tolist() if "canal" in parrilla_df.columns else []
            ))

            df_show = parrilla_df.copy()
            if estado_f != "todos":
                df_show = df_show[df_show["estado"] == estado_f]
            if canal_f != "todos" and "canal" in df_show.columns:
                df_show = df_show[df_show["canal"] == canal_f]

            st.dataframe(df_show.head(50), use_container_width=True, hide_index=True)

            # ── Gráficos de distribución ───────────────────────────────────────
            asig_df = parrilla_df[parrilla_df["estado"] == "asignado"].copy()

            if not asig_df.empty and "canal" in asig_df.columns and "campana_1" in asig_df.columns:
                st.divider()
                st.markdown("#### Distribución de asignaciones")

                try:
                    import plotly.graph_objects as go
                    import plotly.express as px

                    CLARO_ROJO   = "#E40520"
                    CLARO_ESCALA = ["#FFD6DA", "#FF8899", "#E40520", "#9B0016", "#5C000D"]

                    canales   = sorted(asig_df["canal"].dropna().unique().tolist())
                    campanas  = sorted(asig_df["campana_1"].dropna().unique().tolist())

                    # ── 1. Barras apiladas: canal × campaña ──────────────────────────
                    pivot = (
                        asig_df.groupby(["canal", "campana_1"])
                        .size()
                        .reset_index(name="n")
                    )

                    colores_camp = px.colors.qualitative.Set2[:len(campanas)]

                    fig_bar = go.Figure()
                    for i, camp in enumerate(campanas):
                        sub = pivot[pivot["campana_1"] == camp]
                        sub = sub.set_index("canal").reindex(canales, fill_value=0).reset_index()
                        fig_bar.add_trace(go.Bar(
                            name=camp,
                            x=sub["canal"],
                            y=sub["n"],
                            marker_color=colores_camp[i % len(colores_camp)],
                            text=sub["n"].apply(lambda v: f"{v:,}" if v > 0 else ""),
                            textposition="inside",
                            insidetextanchor="middle",
                        ))

                    fig_bar.update_layout(
                        barmode="stack",
                        title=dict(text="Clientes asignados por canal y campaña", x=0.02, font=dict(size=14)),
                        xaxis_title="Canal",
                        yaxis_title="Clientes",
                        legend=dict(orientation="h", y=-0.2),
                        height=360,
                        margin=dict(l=0, r=0, t=40, b=60),
                        plot_bgcolor="rgba(0,0,0,0)",
                        paper_bgcolor="rgba(0,0,0,0)",
                    )
                    fig_bar.update_yaxes(gridcolor="#f0f0f0")

                    # ── 2. Heatmap: campaña × canal (valor esperado promedio) ─────────
                    if "valor_esperado_asignado" in asig_df.columns:
                        pivot_ve = (
                            asig_df.groupby(["campana_1", "canal"])["valor_esperado_asignado"]
                            .mean()
                            .unstack(fill_value=0)
                        )
                        # Rellenar canales faltantes
                        for c in canales:
                            if c not in pivot_ve.columns:
                                pivot_ve[c] = 0.0
                        pivot_ve = pivot_ve[canales]

                        fig_heat = go.Figure(go.Heatmap(
                            z=pivot_ve.values,
                            x=pivot_ve.columns.tolist(),
                            y=pivot_ve.index.tolist(),
                            colorscale=CLARO_ESCALA,
                            text=[[f"{v:.3f}" for v in row] for row in pivot_ve.values],
                            texttemplate="%{text}",
                            hoverongaps=False,
                        ))
                        fig_heat.update_layout(
                            title=dict(text="Valor esperado promedio por campaña × canal", x=0.02, font=dict(size=14)),
                            height=max(200, 80 + len(campanas) * 60),
                            margin=dict(l=0, r=0, t=40, b=20),
                            paper_bgcolor="rgba(0,0,0,0)",
                        )

                    # ── Renderizar lado a lado ────────────────────────────────────────
                    if "valor_esperado_asignado" in asig_df.columns:
                        gc1, gc2 = st.columns([3, 2])
                        gc1.plotly_chart(fig_bar,  use_container_width=True)
                        gc2.plotly_chart(fig_heat, use_container_width=True)
                    else:
                        st.plotly_chart(fig_bar, use_container_width=True)

                    # ── 3. Tabla resumen canal × campaña ─────────────────────────────
                    st.markdown("##### Totales por canal × campaña")
                    tabla = (
                        pivot.pivot_table(index="canal", columns="campana_1",
                                          values="n", aggfunc="sum", fill_value=0)
                    )
                    tabla["TOTAL"] = tabla.sum(axis=1)
                    total_row = tabla.sum(axis=0).rename("TOTAL")
                    tabla = pd.concat([tabla, total_row.to_frame().T])

                    st.dataframe(
                        tabla.style.format("{:,}").background_gradient(
                            cmap="Reds", subset=[c for c in tabla.columns if c != "TOTAL"]
                        ),
                        use_container_width=True,
                    )

                except ImportError:
                    # Fallback sin plotly
                    dist = asig_df.groupby("canal").size().reset_index(name="clientes")
                    st.bar_chart(dist.set_index("canal")["clientes"])

            # Botón de descarga
            csv = parrilla_df.to_csv(index=False).encode("utf-8")
            st.download_button(
                "⬇️ Descargar parrilla completa (CSV)",
                csv,
                file_name=f"parrilla_{datetime.now().strftime('%Y%m%d_%H%M')}.csv",
                mime="text/csv",
            )

# ============================================================
# TAB 4: Historial de cambios
# ============================================================

with tab_historial:
    st.markdown("### Historial de cambios de configuración")

    hist = st.session_state.get("historial", [])

    if not hist:
        st.info("Aún no se han aplicado cambios en esta sesión.")
    else:
        for entry in hist:
            estado_color = "#22c55e" if "✅" in entry["estado"] else "#ef4444"
            cambios_txt = "; ".join(entry["cambios"]) if entry["cambios"] else "sin cambios"
            st.markdown(f"""
<div class="hist-entry">
<div style='display:flex;justify-content:space-between;align-items:center'>
  <span style='color:#E40520;font-weight:600'>{entry['instruccion']}</span>
  <span style='color:{estado_color};font-size:0.85rem'>{entry['estado']}</span>
</div>
<div style='margin-top:0.3rem;color:#888'>{cambios_txt}</div>
<div class='ts'>{entry['ts']}</div>
</div>
""", unsafe_allow_html=True)

        if st.button("🗑️ Limpiar historial"):
            st.session_state.historial = []
            st.rerun()
