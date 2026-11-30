"""
nl_interpreter.py — Traduce instrucciones en lenguaje natural a diffs de configuración.

Arquitectura en tres capas:
  1. Prompt builder  → construye el contexto que el LLM necesita (schema + estado actual)
  2. LLM adapter     → abstracción intercambiable (Anthropic / OpenAI / mock)
  3. Diff parser     → valida y estructura la respuesta del LLM en objetos Python

El motor de reglas no sabe nada de esta capa. El diff que produce se aplica
sobre los CSVs de config; después el motor se re-ejecuta normalmente.
"""

from __future__ import annotations

import json
import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

# ---------------------------------------------------------------------------
# Tipos de cambio que el intérprete puede producir
# ---------------------------------------------------------------------------

@dataclass
class CambioConfig:
    """Un cambio atómico a un archivo de configuración."""
    archivo: str           # 'config_campanas' | 'config_reglas' | 'config_parametros'
    operacion: str         # 'modificar_celda' | 'nueva_fila' | 'eliminar_fila'
    clave: str             # id de fila (config_campanas/reglas) o parametro (parametros)
    campo: str | None      # columna a modificar (None para nueva_fila / eliminar_fila)
    valor_nuevo: Any       # valor propuesto
    valor_actual: Any      # valor que había antes (para mostrar el diff)
    descripcion: str       # explicación legible del cambio


@dataclass
class InterpretacionNL:
    """Resultado del intérprete para una instrucción de negocio."""
    instruccion_original: str
    entendimiento: str             # cómo interpretó el LLM la instrucción
    cambios: list[CambioConfig]
    advertencias: list[str]        # posibles efectos secundarios
    confianza: str                 # 'alta' | 'media' | 'baja'
    es_ambigua: bool               # True → pedir aclaración antes de aplicar


# ---------------------------------------------------------------------------
# Schema del sistema de config (fuente de verdad para el prompt)
# ---------------------------------------------------------------------------

SCHEMA_CONFIG = """
## Archivos de configuración del motor NBA

### config_campanas.csv
Una fila por campaña/producto. Columnas:
- id:                 string — identificador único (ej. "C-VCH", "C-TER", "C-OTT")
- nombre:             string — nombre legible
- producto:           string — código corto del producto (ej. "VCH", "TER", "OTT")
- objetivo:           string — tipo de objetivo comercial
- columna_score:      string — nombre de la columna en clientes.csv que tiene el score de propensión
- valor_negocio:      float [0–1] — importancia estratégica del producto
- canales_permitidos: string — canales separados por '|' (asesor|whatsapp|correo|sms)
- vigencia_inicio:    string — fecha ISO (YYYY-MM-DD)
- vigencia_fin:       string — fecha ISO (YYYY-MM-DD)
- activa:             int — 1 = activa, 0 = pausada

### config_reglas.csv
Una fila por regla. Columnas:
- id:               string — identificador único (ej. "R01", "R12")
- nombre:           string — descripción legible
- tipo:             string — 'elegibilidad' | 'canal'
- alcance_nivel:    string — 'global' | 'campana' | 'canal'
- alcance_valores:  string — ids de campañas o canales separados por '|'; vacío = todos
- atributo:         string — columna de clientes.csv que se evalúa
- operador:         string — '==' | '!=' | '<' | '<=' | '>' | '>=' | 'en' | 'contiene'
- valor:            string — valor umbral; '$producto' es un token especial para R06
- accion:           string — siempre 'excluir'
- activa:           int — 1 = activa, 0 = desactivada

### config_parametros.csv
Tabla clave-valor. Parámetros relevantes:
- priorizacion.pesos.score_producto   float [0–1]  (con valor_negocio y jerarquia deben sumar 1.0)
- priorizacion.pesos.valor_negocio    float [0–1]
- priorizacion.pesos.jerarquia        float [0–1]
- priorizacion.umbral_score_producto  float — score mínimo para incluir un producto
- priorizacion.jerarquia              string — orden de campañas separado por '|'
- canal.umbral_score_canal            float — score mínimo de canal
- canal.capacidad_por_corrida.asesor      int
- canal.capacidad_por_corrida.whatsapp    int
- canal.capacidad_por_corrida.correo      int
- canal.capacidad_por_corrida.sms         int
- politica_contacto.max_contactos_semana  int
- politica_contacto.max_productos_por_canal.asesor    int
- politica_contacto.max_productos_por_canal.whatsapp  int
- politica_contacto.max_productos_por_canal.correo    int
- politica_contacto.max_productos_por_canal.sms       int

## Columnas disponibles en clientes.csv (para usar en atributo de reglas)
region, estrato, edad, antiguedad_meses, tipo_linea, plan_datos_gb, consumo_datos_pct,
arpu_movil, calificacion_riesgo (valores: E A B C P), en_mora (0/1), dias_mora,
tiene_hogar (0/1), arpu_hogar, tiene_netflix (0/1), tiene_amazon_prime (0/1),
tiene_win (0/1), cantidad_ott, usa_redes_sociales (0/1), usa_banca_digital (0/1),
compras_digitales (0/1), edad_equipo_meses, gama_equipo, quejas_90d, riesgo_churn,
autoriza_sms (0/1), autoriza_correo (0/1), autoriza_whatsapp (0/1),
contactos_mes, contactos_semana_actual, contactos_asesor_mes,
score_terminales, score_venta_cruzada_hogar, score_upgrade_ott,
score_canal_asesor, score_canal_sms, score_canal_correo, score_canal_whatsapp
"""

PROMPT_SISTEMA = """Eres el intérprete de configuración del motor NBA (Next Best Action).
Tu tarea es traducir instrucciones de negocio en lenguaje natural a cambios precisos
en los archivos de configuración del motor.

REGLAS ESTRICTAS:
1. Solo puedes modificar los archivos de configuración descritos en el schema.
2. Nunca sugieras cambios al código fuente del motor.
3. Si la instrucción es ambigua, márcala como tal y pide aclaración en 'entendimiento'.
4. Los pesos de priorización (score_producto + valor_negocio + jerarquia) SIEMPRE deben sumar 1.0.
5. Los ids de campañas nuevas siguen el patrón C-XXX; los de reglas nuevas R-XXX.
6. Cuando se pide "pausar" algo, solo cambias activa=0. Cuando se pide "eliminar", lo marcas.

FORMATO DE RESPUESTA: JSON estricto, sin texto antes ni después.
{
  "entendimiento": "string — cómo interpretaste la instrucción",
  "confianza": "alta|media|baja",
  "es_ambigua": false,
  "advertencias": ["string"],
  "cambios": [
    {
      "archivo": "config_campanas|config_reglas|config_parametros",
      "operacion": "modificar_celda|nueva_fila|eliminar_fila",
      "clave": "string — id de fila o nombre de parámetro",
      "campo": "string|null",
      "valor_nuevo": "string|number",
      "descripcion": "string legible del cambio"
    }
  ]
}
"""


def _construir_prompt_usuario(instruccion: str, estado_config: dict[str, str]) -> str:
    """Construye el prompt con el estado actual de la config y la instrucción."""
    return f"""## Estado actual de la configuración

### config_campanas.csv
{estado_config.get('campanas', '(no disponible)')}

### config_reglas.csv
{estado_config.get('reglas', '(no disponible)')}

### config_parametros.csv
{estado_config.get('parametros', '(no disponible)')}

---
## Instrucción de negocio

{instruccion}

---
Responde SOLO con el JSON de cambios.
"""


# ---------------------------------------------------------------------------
# Adaptadores LLM
# ---------------------------------------------------------------------------

class LLMAdapter(ABC):
    """Interfaz base. Cualquier LLM debe implementar solo este método."""

    @abstractmethod
    def completar(self, sistema: str, usuario: str) -> str:
        """Devuelve el texto de respuesta del modelo."""
        ...


class AnthropicAdapter(LLMAdapter):
    """Adaptador para Claude (Anthropic)."""

    def __init__(self, model: str = "claude-sonnet-4-5", api_key: str | None = None):
        try:
            import anthropic
        except ImportError:
            raise ImportError("Instala: pip install anthropic")
        self.client = anthropic.Anthropic(api_key=api_key or os.environ["ANTHROPIC_API_KEY"])
        self.model = model

    def completar(self, sistema: str, usuario: str) -> str:
        mensaje = self.client.messages.create(
            model=self.model,
            max_tokens=2048,
            system=sistema,
            messages=[{"role": "user", "content": usuario}],
        )
        return mensaje.content[0].text


class OpenAIAdapter(LLMAdapter):
    """
    Adaptador para GPT (OpenAI).
    Prioridad de API key: parámetro > variable de entorno OPENAI_API_KEY.
    Modelo por defecto: gpt-4o (compatible con la mayoría de keys activas).
    """

    def __init__(self, model: str = "gpt-4o", api_key: str | None = None):
        try:
            from openai import OpenAI
        except ImportError:
            raise ImportError("Instala: pip install openai")

        resolved_key = api_key or os.environ.get("OPENAI_API_KEY")
        if not resolved_key:
            raise ValueError(
                "No se encontró OPENAI_API_KEY. "
                "Exporta la variable o pásala como parámetro: OpenAIAdapter(api_key='sk-...')"
            )
        self.client = OpenAI(api_key=resolved_key)
        self.model = model

    def completar(self, sistema: str, usuario: str) -> str:
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": sistema},
                {"role": "user",   "content": usuario},
            ],
            response_format={"type": "json_object"},
        )
        return resp.choices[0].message.content


def _auto_adapter() -> LLMAdapter:
    """
    Selecciona el mejor adaptador disponible en el entorno actual.
    Orden de prioridad: OpenAI > Anthropic > Mock.
    Llamar desde la consola o el orquestador para no hardcodear el adaptador.
    """
    if os.environ.get("OPENAI_API_KEY"):
        try:
            return OpenAIAdapter()
        except Exception:
            pass
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            return AnthropicAdapter()
        except Exception:
            pass
    return MockAdapter()


class MockAdapter(LLMAdapter):
    """
    Mock determinístico para desarrollo y pruebas.
    Resuelve un conjunto de instrucciones tipo con lógica de reglas simples,
    sin necesitar API key. En producción se reemplaza por AnthropicAdapter.
    """

    # Patrones de instrucciones comunes → generador de respuesta
    PATRONES: list[tuple[str, callable]] = []

    def completar(self, sistema: str, usuario: str) -> str:
        instruccion = self._extraer_instruccion(usuario).lower()
        return self._resolver(instruccion, usuario)

    def _extraer_instruccion(self, usuario: str) -> str:
        marker = "## Instrucción de negocio"
        idx = usuario.find(marker)
        if idx == -1:
            return usuario
        bloque = usuario[idx + len(marker):]
        # Quitar lo que viene después del separador
        fin = bloque.find("---")
        return bloque[:fin].strip() if fin != -1 else bloque.strip()

    def _resolver(self, instruccion: str, contexto: str) -> str:  # noqa: C901
        """Lógica mock que cubre los casos de cambio más frecuentes de la hackathon."""

        resp: dict[str, Any] = {
            "entendimiento": "",
            "confianza": "alta",
            "es_ambigua": False,
            "advertencias": [],
            "cambios": [],
        }

        i = instruccion

        # --- Pausar / activar campaña ---
        if re.search(r"paus[ae]r?\b.*(terminales|ter\b)", i):
            resp.update({
                "entendimiento": "Pausar la campaña de Renovación de terminal (C-TER) sin borrarla.",
                "cambios": [{"archivo": "config_campanas", "operacion": "modificar_celda",
                              "clave": "C-TER", "campo": "activa", "valor_nuevo": "0",
                              "descripcion": "Desactivar campaña C-TER (activa: 1 → 0)"}],
            })
        elif re.search(r"paus[ae]r?\b.*(hogar|vch\b)", i):
            resp.update({
                "entendimiento": "Pausar la campaña de Venta cruzada Hogar (C-VCH).",
                "cambios": [{"archivo": "config_campanas", "operacion": "modificar_celda",
                              "clave": "C-VCH", "campo": "activa", "valor_nuevo": "0",
                              "descripcion": "Desactivar campaña C-VCH (activa: 1 → 0)"}],
            })
        elif re.search(r"paus[ae]r?\b.*(ott|netflix|streaming)", i):
            resp.update({
                "entendimiento": "Pausar la campaña de Upgrade OTT (C-OTT).",
                "cambios": [{"archivo": "config_campanas", "operacion": "modificar_celda",
                              "clave": "C-OTT", "campo": "activa", "valor_nuevo": "0",
                              "descripcion": "Desactivar campaña C-OTT (activa: 1 → 0)"}],
            })
        elif re.search(r"activ[ae]r?\b.*(terminales|ter\b)", i):
            resp.update({
                "entendimiento": "Reactivar la campaña de Renovación de terminal (C-TER).",
                "cambios": [{"archivo": "config_campanas", "operacion": "modificar_celda",
                              "clave": "C-TER", "campo": "activa", "valor_nuevo": "1",
                              "descripcion": "Activar campaña C-TER (activa: 0 → 1)"}],
            })

        # --- Cambios de umbral ---
        # canal va primero porque "score de canal" es más específico que "score … producto"
        elif m := re.search(r"(?:sub[ei][r]?|baj[ae][r]?|cambi[ae][r]?|aumenta[r]?|reduc[ei][r]?|fij[ae][r]?).+?(?:umbral|score).+?canal.+?(\d+[.,]\d+)", i):
            nuevo = m.group(1).replace(",", ".")
            resp.update({
                "entendimiento": f"Cambiar el umbral mínimo de score de canal a {nuevo}.",
                "cambios": [{"archivo": "config_parametros", "operacion": "modificar_celda",
                              "clave": "canal.umbral_score_canal", "campo": None,
                              "valor_nuevo": nuevo,
                              "descripcion": f"canal.umbral_score_canal → {nuevo}"}],
            })
        elif m := re.search(r"(?:sub[ei][r]?|baj[ae][r]?|cambi[ae][r]?|aumenta[r]?|reduc[ei][r]?|fij[ae][r]?).+?(?:umbral|score).+?producto.+?(\d+[.,]\d+)", i):
            nuevo = m.group(1).replace(",", ".")
            resp.update({
                "entendimiento": f"Cambiar el umbral mínimo de score de producto a {nuevo}.",
                "cambios": [{"archivo": "config_parametros", "operacion": "modificar_celda",
                              "clave": "priorizacion.umbral_score_producto", "campo": None,
                              "valor_nuevo": nuevo,
                              "descripcion": f"priorizacion.umbral_score_producto → {nuevo}"}],
            })

        # --- Cambios de cupo ---
        elif m := re.search(r"(?:cupo|capacidad|límite|limite).+?asesor.+?(\d{3,})|asesor.+?(\d{3,})", i):
            nuevo = (m.group(1) or m.group(2))
            resp.update({
                "entendimiento": f"Cambiar el cupo del canal asesor a {nuevo}.",
                "cambios": [{"archivo": "config_parametros", "operacion": "modificar_celda",
                              "clave": "canal.capacidad_por_corrida.asesor", "campo": None,
                              "valor_nuevo": nuevo,
                              "descripcion": f"Cupo asesor → {nuevo}"}],
            })
        elif m := re.search(r"(?:cupo|capacidad|límite|limite).+?whatsapp.+?(\d{3,})|whatsapp.+?(\d{3,})", i):
            nuevo = (m.group(1) or m.group(2))
            resp.update({
                "entendimiento": f"Cambiar el cupo de WhatsApp a {nuevo}.",
                "cambios": [{"archivo": "config_parametros", "operacion": "modificar_celda",
                              "clave": "canal.capacidad_por_corrida.whatsapp", "campo": None,
                              "valor_nuevo": nuevo,
                              "descripcion": f"Cupo WhatsApp → {nuevo}"}],
            })

        # --- Cambios de jerarquía ---
        elif re.search(r"jerarqu[ií]a|prioridad.+campa", i):
            resp.update({
                "entendimiento": "Cambio de jerarquía de campañas solicitado.",
                "confianza": "baja",
                "es_ambigua": True,
                "advertencias": ["Especifica el nuevo orden completo de campañas: ej. 'OTT primero, luego TER, luego VCH'"],
                "cambios": [],
            })

        # --- Nueva campaña ---
        elif re.search(r"nueva campa[nñ]a|lanz[ae]r?\b.+campa[nñ]a|crea[r]?\b.+campa[nñ]a", i):
            resp.update({
                "entendimiento": "Se solicita crear una campaña nueva. Necesito más detalles.",
                "confianza": "baja",
                "es_ambigua": True,
                "advertencias": [
                    "Para crear una campaña necesito: nombre, código de producto, valor de negocio (0-1), canales permitidos y vigencia.",
                    "Ejemplo: 'Crea campaña Portabilidad, producto POR, valor 0.7, canales whatsapp y sms, hasta 2026-12-31'",
                ],
                "cambios": [],
            })

        # --- Contactos por semana ---
        elif m := re.search(r"(m[aá]ximo|tope|l[ií]mite).+contactos.+semana.+?(\d+)", i):
            nuevo = m.group(2)
            resp.update({
                "entendimiento": f"Cambiar el máximo de contactos por semana a {nuevo}.",
                "cambios": [{"archivo": "config_parametros", "operacion": "modificar_celda",
                              "clave": "politica_contacto.max_contactos_semana", "campo": None,
                              "valor_nuevo": nuevo,
                              "descripcion": f"max_contactos_semana → {nuevo}"}],
            })

        # --- Instrucción no reconocida ---
        else:
            resp.update({
                "entendimiento": "No pude determinar qué cambio de configuración corresponde a esta instrucción.",
                "confianza": "baja",
                "es_ambigua": True,
                "advertencias": [
                    "El mock no reconoce este patrón. En producción el LLM lo resolvería.",
                    "Prueba reformulando con: pausar/activar campaña, cambiar umbral/cupo/jerarquía.",
                ],
                "cambios": [],
            })

        return json.dumps(resp, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Clase principal
# ---------------------------------------------------------------------------

class NLInterpreter:
    """
    Punto de entrada para traducir instrucciones de negocio a diffs de config.

    Uso:
        interpreter = NLInterpreter(config_dir="config/", adapter=MockAdapter())
        resultado = interpreter.interpretar("Pausa la campaña de terminales")
        print(resultado.cambios)
    """

    def __init__(self, config_dir: str | Path, adapter: LLMAdapter | None = None):
        self.config_dir = Path(config_dir)
        self.adapter = adapter or MockAdapter()

    def _estado_actual(self) -> dict[str, str]:
        """Lee el estado actual de los CSVs como texto para el prompt."""
        estado: dict[str, str] = {}
        for nombre, archivo in [
            ("campanas",   "config_campanas.csv"),
            ("reglas",     "config_reglas.csv"),
            ("parametros", "config_parametros.csv"),
        ]:
            ruta = self.config_dir / archivo
            if ruta.exists():
                estado[nombre] = pd.read_csv(ruta).to_string(index=False)
            else:
                estado[nombre] = "(archivo no encontrado)"
        return estado

    def interpretar(self, instruccion: str) -> InterpretacionNL:
        """
        Interpreta una instrucción en lenguaje natural y devuelve los cambios propuestos.
        No modifica ningún archivo — solo propone.
        """
        estado = self._estado_actual()
        prompt_usuario = _construir_prompt_usuario(instruccion, estado)
        prompt_sistema = SCHEMA_CONFIG + "\n\n" + PROMPT_SISTEMA

        respuesta_raw = self.adapter.completar(prompt_sistema, prompt_usuario)

        # Parsear y validar JSON
        try:
            datos = json.loads(respuesta_raw)
        except json.JSONDecodeError as e:
            # Intentar extraer JSON de respuesta con texto extra
            match = re.search(r"\{.*\}", respuesta_raw, re.DOTALL)
            if match:
                datos = json.loads(match.group())
            else:
                raise ValueError(f"El LLM no devolvió JSON válido: {e}\n{respuesta_raw[:500]}")

        # Enriquecer cambios con valor_actual leído de los CSVs
        cambios = []
        for c in datos.get("cambios", []):
            valor_actual = self._leer_valor_actual(
                c.get("archivo", ""), c.get("clave", ""), c.get("campo")
            )
            cambios.append(CambioConfig(
                archivo=c.get("archivo", ""),
                operacion=c.get("operacion", "modificar_celda"),
                clave=c.get("clave", ""),
                campo=c.get("campo"),
                valor_nuevo=c.get("valor_nuevo"),
                valor_actual=valor_actual,
                descripcion=c.get("descripcion", ""),
            ))

        return InterpretacionNL(
            instruccion_original=instruccion,
            entendimiento=datos.get("entendimiento", ""),
            cambios=cambios,
            advertencias=datos.get("advertencias", []),
            confianza=datos.get("confianza", "media"),
            es_ambigua=datos.get("es_ambigua", False),
        )

    def _leer_valor_actual(self, archivo: str, clave: str, campo: str | None) -> Any:
        """Lee el valor actual de un campo en la config para mostrar el diff."""
        ruta = self.config_dir / f"{archivo}.csv"
        if not ruta.exists():
            return None
        try:
            df = pd.read_csv(ruta)
            if archivo == "config_parametros":
                fila = df[df["parametro"] == clave]
                return fila["valor"].iloc[0] if not fila.empty else None
            else:
                col_id = "id"
                fila = df[df[col_id] == clave]
                if fila.empty or campo is None:
                    return None
                return fila[campo].iloc[0] if campo in fila.columns else None
        except Exception:
            return None

    def aplicar(self, interpretacion: InterpretacionNL) -> list[str]:
        """
        Aplica los cambios propuestos a los CSVs de configuración.
        Devuelve lista de mensajes de lo que se aplicó.
        Solo se llama después de confirmación explícita del usuario.
        """
        if interpretacion.es_ambigua:
            raise ValueError("No se puede aplicar una interpretación ambigua sin aclaración previa.")

        aplicados: list[str] = []

        for cambio in interpretacion.cambios:
            ruta = self.config_dir / f"{cambio.archivo}.csv"
            if not ruta.exists():
                raise FileNotFoundError(f"Archivo no encontrado: {ruta}")

            df = pd.read_csv(ruta)

            if cambio.operacion == "modificar_celda":
                if cambio.archivo == "config_parametros":
                    mask = df["parametro"] == cambio.clave
                    if not mask.any():
                        raise ValueError(f"Parámetro '{cambio.clave}' no encontrado")
                    df.loc[mask, "valor"] = str(cambio.valor_nuevo)
                else:
                    mask = df["id"] == cambio.clave
                    if not mask.any():
                        raise ValueError(f"Id '{cambio.clave}' no encontrado en {cambio.archivo}")
                    df.loc[mask, cambio.campo] = cambio.valor_nuevo

            elif cambio.operacion == "nueva_fila":
                nueva = pd.DataFrame([cambio.valor_nuevo])
                df = pd.concat([df, nueva], ignore_index=True)

            elif cambio.operacion == "eliminar_fila":
                df = df[df["id"] != cambio.clave]

            df.to_csv(ruta, index=False)
            aplicados.append(cambio.descripcion)

        return aplicados


# ---------------------------------------------------------------------------
# Smoke test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).parent.parent))

    config_dir = sys.argv[1] if len(sys.argv) > 1 else "config"
    interpreter = NLInterpreter(config_dir=config_dir, adapter=MockAdapter())

    casos = [
        "Pausa la campaña de terminales",
        "Sube el umbral de score de canal a 0.30",
        "Cambia el cupo de asesor a 3000",
        "Quiero lanzar una nueva campaña",
        "El máximo de contactos por semana debe ser 2",
    ]

    for caso in casos:
        print(f"\n{'─'*60}")
        print(f"Instrucción: {caso}")
        resultado = interpreter.interpretar(caso)
        print(f"Entendimiento: {resultado.entendimiento}")
        print(f"Confianza: {resultado.confianza} | Ambigua: {resultado.es_ambigua}")
        for cambio in resultado.cambios:
            print(f"  → [{cambio.archivo}] {cambio.clave}.{cambio.campo}: "
                  f"{cambio.valor_actual!r} → {cambio.valor_nuevo!r}")
        if resultado.advertencias:
            print(f"  ⚠ {resultado.advertencias}")
