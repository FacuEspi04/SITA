"""Carga, validación y actualización de estudiantes en Neo4j (historia académica + contexto).

Mantiene protegidos los 7 casos de prueba base de PG2/PG3 para no alterar
las evaluaciones ni los tests de integración.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import motor_pg2

# Los 7 casos base del grupo (PG2 / PG3) quedan protegidos contra modificación o borrado.
LEGAJOS_PROTEGIDOS: frozenset[str] = frozenset({
    "47890",  # Juan Pérez
    "48520",  # Martina Gómez
    "48611",  # Ana Torres
    "48115",  # Lucía Fernández
    "48230",  # Tomás Ríos
    "48412",  # Valentina Sosa
    "48301",  # Sofía Molina
})


class EstudianteProtegidoError(ValueError):
    """El legajo pertenece a un caso de prueba base protegido."""


class EstudianteNoEncontradoError(LookupError):
    """No existe el legajo solicitado en Neo4j."""


class DatoInvalidoError(ValueError):
    """Los datos enviados no coinciden con el catálogo del grafo."""


def _a_iso(v) -> str | None:
    if v is None:
        return None
    if hasattr(v, "iso_format"):
        return v.iso_format()
    return str(v)


def _sumar_anios(d: date, anios: int) -> date:
    try:
        return d.replace(year=d.year + anios)
    except ValueError:
        return d.replace(year=d.year + anios, day=28)


# ------------------------------------------------------------------ Modelos de entrada
class MateriaEstadoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    codigo: int = Field(ge=1, le=99)
    estado: Literal["aprobada", "regular", "cursando", "vencida"]
    intentos: int = Field(default=1, ge=1, le=20)
    nota: Optional[float] = Field(default=None, ge=1, le=10)
    fecha_aprobacion: Optional[date] = None
    modalidad: Literal["examen_final", "promocion", "equivalencia"] = "examen_final"
    fecha_obtencion: Optional[date] = None
    fecha_vencimiento: Optional[date] = None
    final_rendido: bool = False

    @model_validator(mode="after")
    def _completar_y_validar(self):
        hoy = date.today()
        if self.estado == "aprobada":
            if self.nota is None:
                self.nota = 7.0
            if self.fecha_aprobacion is None:
                self.fecha_aprobacion = hoy
        elif self.estado == "regular":
            if self.fecha_obtencion is None:
                self.fecha_obtencion = hoy
            if self.fecha_vencimiento is None:
                self.fecha_vencimiento = _sumar_anios(self.fecha_obtencion, 2)
            if self.fecha_vencimiento <= self.fecha_obtencion:
                raise ValueError(
                    f"En la asignatura {self.codigo}, la fecha de vencimiento ({self.fecha_vencimiento}) "
                    f"debe ser posterior a la fecha de obtención ({self.fecha_obtencion})."
                )
        return self


class FinalDesaprobadoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    codigo: int = Field(ge=1, le=99)
    fecha: date


class EstudianteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    legajo: str
    nombre: str = Field(min_length=2, max_length=120)
    anio_ingreso: int = Field(ge=1990, le=2030)
    periodo_id: str = Field(min_length=4, max_length=20)
    fecha_actualizacion: Optional[date] = None
    horas_trabajo_semanales: Optional[float] = Field(default=None, ge=0, le=80)
    turnos_disponibles: list[Literal["mañana", "tarde", "noche"]] = Field(default_factory=list)
    tope_asignaturas: Optional[int] = Field(default=None, ge=1, le=15)
    promedio_declarado: Optional[float] = Field(default=None, ge=1, le=10)
    materias: list[MateriaEstadoIn] = Field(default_factory=list)
    intereses: list[int] = Field(default_factory=list)
    finales_desaprobados: list[FinalDesaprobadoIn] = Field(default_factory=list)

    @field_validator("legajo", mode="before")
    @classmethod
    def _limpiar_legajo(cls, v):
        solo = re.sub(r"\D", "", str(v or ""))
        if not 4 <= len(solo) <= 10:
            raise ValueError("El legajo debe tener entre 4 y 10 dígitos numéricos.")
        return solo

    @field_validator("nombre", mode="before")
    @classmethod
    def _limpiar_nombre(cls, v):
        s = " ".join(str(v or "").split())
        if len(s) < 2:
            raise ValueError("Indicá el nombre y apellido del estudiante.")
        return s

    @field_validator("turnos_disponibles", mode="after")
    @classmethod
    def _turnos_unicos(cls, v):
        return list(dict.fromkeys(v))

    @field_validator("intereses", mode="after")
    @classmethod
    def _intereses_unicos(cls, v):
        return list(dict.fromkeys(v))

    @model_validator(mode="after")
    def _validar_materias_y_promedio(self):
        codigos = [m.codigo for m in self.materias]
        if len(codigos) != len(set(codigos)):
            raise ValueError("Hay asignaturas repetidas en la carga de materias.")
        if self.promedio_declarado is None:
            notas = [m.nota for m in self.materias if m.estado == "aprobada" and m.nota is not None]
            if notas:
                self.promedio_declarado = round(sum(notas) / len(notas), 2)
        return self


# ------------------------------------------------------------------ Consultas Cypher de catálogo e ingesta
_Q_CATALOGO_ASIGNATURAS = """
MATCH (a:Asignatura)
WHERE a.codigo IS NOT NULL
OPTIONAL MATCH (a)-[:PERTENECE_A]->(n:Nivel)
RETURN {
  codigo: a.codigo,
  sigla: a.sigla,
  nombre: a.nombre,
  nivel: n.numero,
  dictado: a.dictado,
  horas_semanales_plan: a.horas_semanales_plan,
  es_electiva: coalesce(a.es_electiva, false),
  correlativas: [(a)-[:EXIGE]->(c:Correlatividad)-[:APUNTA_A]->(req:Asignatura) |
                 {codigo: req.codigo, sigla: req.sigla, nombre: req.nombre, tipo: c.tipo}]
} AS asignatura
ORDER BY asignatura.nivel, asignatura.codigo
"""

_Q_CATALOGO_PERIODOS = """
MATCH (p:Periodo)
RETURN {
  id: p.id,
  anio: p.anio,
  cuatrimestre: p.cuatrimestre,
  fecha_inscripcion: toString(p.fecha_inscripcion),
  fecha_inicio: toString(p.fecha_inicio)
} AS periodo
ORDER BY periodo.id
"""

_Q_CATALOGO_ESTUDIANTES = """
MATCH (e:Estudiante)
OPTIONAL MATCH (q:Consulta)-[:SOLICITADA_POR]->(e)
OPTIONAL MATCH (q)-[:REFERIDA_A]->(per:Periodo)
WITH e, q, per ORDER BY q.fecha DESC
WITH e, collect({consulta: q.id, estado: q.estado, corte_en: q.corte_en, periodo: per.id})[0] AS ult
RETURN {
  legajo: toString(e.legajo),
  nombre: e.nombre,
  anio_ingreso: e.anio_ingreso,
  caso: e.caso,
  periodo: ult.periodo,
  estado_consulta: ult.estado,
  corte_en: ult.corte_en
} AS estudiante
ORDER BY estudiante.nombre
"""

_Q_DETALLE_ESTUDIANTE = """
MATCH (e:Estudiante)
WHERE toString(e.legajo) = $legajo
OPTIONAL MATCH (e)-[:POSEE]->(h:HistoriaAcademica)
OPTIONAL MATCH (e)-[:DECLARA_CONTEXTO]->(ctx:ContextoEstudiante)
OPTIONAL MATCH (e)-[:TIENE_RENDIMIENTO]->(rh:RendimientoHistorico)
OPTIONAL MATCH (q:Consulta)-[:SOLICITADA_POR]->(e)
OPTIONAL MATCH (q)-[:REFERIDA_A]->(per:Periodo)
WITH e, h, ctx, rh, q, per ORDER BY q.fecha DESC
LIMIT 1
RETURN {
  legajo: toString(e.legajo),
  nombre: e.nombre,
  anio_ingreso: e.anio_ingreso,
  periodo_id: per.id,
  fecha_actualizacion: toString(h.fecha_actualizacion),
  consulta_id: q.id,
  estado_consulta: q.estado,
  corte_en: q.corte_en,
  horas_trabajo_semanales: ctx.horas_trabajo_semanales,
  turnos_disponibles: coalesce(ctx.turnos_disponibles, []),
  tope_asignaturas: ctx.tope_asignaturas,
  promedio_declarado: coalesce(ctx.promedio_declarado, rh.promedio),
  intereses: [(ctx)-[:INTERESA_EN]->(ai:Asignatura) | ai.codigo],
  finales_desaprobados: [(h)-[fd:REGISTRA_FINAL_DESAPROBADO]->(af:Asignatura) |
                         {codigo: af.codigo, fecha: toString(fd.fecha)}],
  materias: [(h)-[:REGISTRA]->(s:EstadoAcademico)-[:REFIERE_A]->(a:Asignatura) | {
    codigo: a.codigo,
    sigla: a.sigla,
    nombre: a.nombre,
    estado: s.valor,
    intentos: coalesce(s.intentos, 1),
    nota: head([(s)-[:SUSTENTADO_POR]->(ap:Aprobacion) | ap.nota]),
    fecha_aprobacion: head([(s)-[:SUSTENTADO_POR]->(ap:Aprobacion) | toString(ap.fecha_aprobacion)]),
    modalidad: head([(s)-[:SUSTENTADO_POR]->(ap:Aprobacion) | ap.modalidad]),
    fecha_obtencion: head([(s)-[:SUSTENTADO_POR]->(rg:Regularidad) | toString(rg.fecha_obtencion)]),
    fecha_vencimiento: head([(s)-[:SUSTENTADO_POR]->(rg:Regularidad) | toString(rg.fecha_vencimiento)]),
    final_rendido: head([(s)-[:SUSTENTADO_POR]->(rg:Regularidad) | rg.final_rendido])
  }]
} AS detalle
"""

_Q_RESUMEN_EVALUACION = """
MATCH (q:Consulta {id: $consulta_id})-[:SOLICITADA_POR]->(e:Estudiante)
OPTIONAL MATCH (q)-[:REFERIDA_A]->(per:Periodo)
OPTIONAL MATCH (q)-[:PRODUCE]->(cd:ConfiabilidadDato)
OPTIONAL MATCH (q)-[:PRODUCE]->(ev:EvaluacionCarga)-[:DETERMINA]->(ta:TamanioAdmisible)
OPTIONAL MATCH (q)-[:PRODUCE]->(rk:RiesgoAtraso)
OPTIONAL MATCH (q)-[:PRODUCE]->(pc:PlanCursado)
OPTIONAL MATCH (q)-[:PRODUCE]->(sol:SolicitudDatos)
RETURN {
  legajo: toString(e.legajo),
  nombre: e.nombre,
  consulta_id: q.id,
  periodo: per.id,
  estado_consulta: q.estado,
  corte_en: q.corte_en,
  confiabilidad: CASE WHEN cd IS NULL THEN null ELSE {etiqueta: cd.etiqueta, valor: round(cd.valor, 3)} END,
  habilitadas_cursar: COLLECT {
    MATCH (q)-[:PRODUCE]->(d:HabilitacionCursar)-[:SOBRE]->(a:Asignatura)
    RETURN {codigo: a.codigo, sigla: a.sigla, nombre: a.nombre, sin_oferta: coalesce(d.sin_oferta, false)} AS item
    ORDER BY item.codigo
  },
  habilitadas_rendir: COLLECT {
    MATCH (q)-[:PRODUCE]->(d:HabilitacionRendir)-[:SOBRE]->(a:Asignatura)
    RETURN {codigo: a.codigo, sigla: a.sigla, nombre: a.nombre,
            condicionada_a_regularizar: coalesce(d.condicionada_a_regularizar, false)} AS item
    ORDER BY item.codigo
  },
  bloqueadas: COLLECT {
    MATCH (q)-[:PRODUCE]->(b:Bloqueo)-[:SOBRE]->(a:Asignatura)
    RETURN {codigo: a.codigo, sigla: a.sigla, nombre: a.nombre,
            heredado: b:BloqueoHeredado, condicionado: coalesce(b.condicionado, false),
            causas: [(b)-[o:ORIGINADO_POR]->(:Correlatividad) | o.causa]} AS item
    ORDER BY item.codigo
  },
  capacidad: CASE WHEN ev IS NULL THEN null ELSE {
    carga_h: round(ev.carga_horas, 1),
    capacidad_h: ev.capacidad_horas,
    holgura_h: round(ev.holgura_horas, 1),
    tamano_admisible: ta.valor,
    tope_declarado: ta.tope_declarado
  } END,
  riesgo_atraso: CASE WHEN rk IS NULL THEN null ELSE {
    etiqueta: rk.etiqueta,
    valor: round(rk.valor, 3),
    salvedad: coalesce(rk.salvedad, false)
  } END,
  plan: COLLECT {
    MATCH (pc)-[inc:INCLUYE]->(i:ItemCandidato)
    RETURN {orden: inc.orden, alcance: i.alcance, asignatura: i.asignatura, criterio: head([(i)-[:TIENE_PRIORIDAD]->(pr) | pr.criterio])} AS item
    ORDER BY item.orden
  },
  advertencias: [(q)-[:PRODUCE]->(adv:Advertencia) WHERE adv.tipo <> 'habilitacion_sin_condiciones' |
                 {tipo: adv.tipo, mensaje: adv.mensaje}],
  solicitud_datos: CASE WHEN sol IS NULL THEN null ELSE {
    ambito: sol.ambito, motivo: sol.motivo, faltantes: sol.faltantes
  } END
} AS resumen
"""

# Limpieza idempotente de todos los nodos propios del estudiante (sin tocar nodos compartidos del plan/modelo).
_W_LIMPIAR_ESTUDIANTE = """
MATCH (e:Estudiante)
WHERE toString(e.legajo) = $legajo
OPTIONAL MATCH (e)-[:POSEE]->(h:HistoriaAcademica)
OPTIONAL MATCH (ad:ActualizacionDatos)-[:MODIFICA]->(h)
OPTIONAL MATCH (h)-[:REGISTRA]->(s:EstadoAcademico)
OPTIONAL MATCH (s)-[:SUSTENTADO_POR]->(sup)
OPTIONAL MATCH (ev_venc:VencimientoRegularidad)-[:INVALIDA]->(sup)
OPTIONAL MATCH (e)-[:DECLARA_CONTEXTO]->(ctx:ContextoEstudiante)
OPTIONAL MATCH (e)-[:TIENE_RENDIMIENTO]->(rh:RendimientoHistorico)
OPTIONAL MATCH (q:Consulta)-[:SOLICITADA_POR]->(e)
OPTIONAL MATCH (q)-[:MIDE|DETALLA]->(m:Medicion)
OPTIONAL MATCH (q)-[:PRODUCE]->(con:Conclusion)
OPTIONAL MATCH (q)-[:PRODUCE]->(cc:ConjuntoCandidato)
OPTIONAL MATCH (cc)-[:CONTIENE]->(ic:ItemCandidato)
OPTIONAL MATCH (ic)-[:TIENE_PRIORIDAD]->(pr:Prioridad)
OPTIONAL MATCH (q)-[:PRODUCE]->(:EvaluacionCarga)-[:DETERMINA]->(ta:TamanioAdmisible)
OPTIONAL MATCH (aj:Ajuste)-[:REDUCE]->(ta)
OPTIONAL MATCH (q)-[:PRODUCE]->(:ResultadoRiesgo)-[:IDENTIFICA]->(fr)
WITH collect(DISTINCT h) + collect(DISTINCT ad) + collect(DISTINCT s) + collect(DISTINCT sup)
   + collect(DISTINCT ev_venc) + collect(DISTINCT ctx) + collect(DISTINCT rh)
   + collect(DISTINCT q) + collect(DISTINCT m) + collect(DISTINCT con)
   + collect(DISTINCT cc) + collect(DISTINCT ic) + collect(DISTINCT pr)
   + collect(DISTINCT ta) + collect(DISTINCT aj) + collect(DISTINCT fr) AS nodos
UNWIND nodos AS n
WITH DISTINCT n WHERE n IS NOT NULL
DETACH DELETE n
"""

_W_ELIMINAR_NODO_ESTUDIANTE = """
MATCH (e:Estudiante)
WHERE toString(e.legajo) = $legajo
DETACH DELETE e
RETURN count(e) AS eliminados
"""

_W_CREAR_BASE_ESTUDIANTE = """
MATCH (plan:PlanEstudios {id: 'ISI-2023'})
MATCH (per:Periodo {id: $periodo_id})
WITH plan, per,
     CASE WHEN $fecha_actualizacion IS NULL THEN per.fecha_inscripcion ELSE date($fecha_actualizacion) END AS fa
MERGE (e:Estudiante {legajo: $legajo})
SET e.nombre = $nombre_estudiante, e.anio_ingreso = $anio_ingreso, e.caso = 'Carga desde interfaz web'
MERGE (e)-[:CURSA_PLAN]->(plan)
MERGE (h:HistoriaAcademica {id: 'HA-' + $legajo})
SET h.fecha_actualizacion = fa
MERGE (e)-[:POSEE]->(h)
MERGE (ad:Evento:ActualizacionDatos {id: 'ACT-HA-' + $legajo})
SET ad.fecha = fa, ad.ambito = 'historia'
MERGE (ad)-[:MODIFICA]->(h)
MERGE (ctx:ContextoEstudiante {id: 'CTX-' + $legajo})
SET ctx.horas_trabajo_semanales = $horas_trabajo_semanales,
    ctx.turnos_disponibles = $turnos_disponibles,
    ctx.tope_asignaturas = $tope_asignaturas,
    ctx.promedio_declarado = $promedio_declarado
MERGE (e)-[:DECLARA_CONTEXTO]->(ctx)
MERGE (rh:RendimientoHistorico {id: 'REND-' + $legajo})
SET rh.promedio = $promedio_declarado
MERGE (e)-[:TIENE_RENDIMIENTO]->(rh)
MERGE (rh)-[:SE_BASA_EN]->(h)
MERGE (q:Evento:Consulta {id: $consulta_id})
SET q.fecha = per.fecha_inscripcion, q.estado = 'en_proceso', q.caso = 'Carga desde interfaz web'
MERGE (q)-[:SOLICITADA_POR]->(e)
MERGE (q)-[:REFERIDA_A]->(per)
RETURN q.id AS consulta_id
"""

_W_CARGAR_MATERIAS = """
MATCH (h:HistoriaAcademica {id: 'HA-' + $legajo})
UNWIND $materias AS r
MATCH (a:Asignatura {codigo: r.codigo})
MERGE (s:EstadoAcademico {id: 'E-' + $legajo + '-' + toString(r.codigo)})
SET s.valor = r.estado, s.intentos = r.intentos
MERGE (h)-[:REGISTRA]->(s)
MERGE (s)-[:REFIERE_A]->(a)
FOREACH (_ IN CASE WHEN r.estado = 'aprobada' THEN [1] ELSE [] END |
  MERGE (ap:Aprobacion {id: 'APR-E-' + $legajo + '-' + toString(r.codigo)})
  SET ap.nota = r.nota,
      ap.fecha_aprobacion = CASE WHEN r.fecha_aprobacion IS NULL THEN null ELSE date(r.fecha_aprobacion) END,
      ap.modalidad = r.modalidad
  MERGE (s)-[:SUSTENTADO_POR]->(ap))
FOREACH (_ IN CASE WHEN r.estado = 'regular' THEN [1] ELSE [] END |
  MERGE (rg:Regularidad {id: 'REG-E-' + $legajo + '-' + toString(r.codigo)})
  SET rg.fecha_obtencion = CASE WHEN r.fecha_obtencion IS NULL THEN null ELSE date(r.fecha_obtencion) END,
      rg.fecha_vencimiento = CASE WHEN r.fecha_vencimiento IS NULL THEN null ELSE date(r.fecha_vencimiento) END,
      rg.final_rendido = r.final_rendido,
      rg.vigente = true
  MERGE (s)-[:SUSTENTADO_POR]->(rg))
"""

_W_CARGAR_INTERESES = """
MATCH (ctx:ContextoEstudiante {id: 'CTX-' + $legajo})
UNWIND $intereses AS cod
MATCH (a:Asignatura {codigo: cod})
MERGE (ctx)-[:INTERESA_EN]->(a)
"""

_W_CARGAR_FINALES_DESAPROBADOS = """
MATCH (h:HistoriaAcademica {id: 'HA-' + $legajo})
UNWIND $finales AS f
MATCH (a:Asignatura {codigo: f.codigo})
MERGE (h)-[x:REGISTRA_FINAL_DESAPROBADO]->(a)
SET x.fecha = date(f.fecha)
"""


# ------------------------------------------------------------------ API de servicio
def obtener_catalogo_completo(kb) -> dict:
    asignaturas = [r["asignatura"] for r in kb.leer("WEB_CAT_ASIGNATURAS", _Q_CATALOGO_ASIGNATURAS)]
    periodos = [r["periodo"] for r in kb.leer("WEB_CAT_PERIODOS", _Q_CATALOGO_PERIODOS)]
    estudiantes = []
    for r in kb.leer("WEB_CAT_ESTUDIANTES", _Q_CATALOGO_ESTUDIANTES):
        est = dict(r["estudiante"])
        est["protegido"] = est["legajo"] in LEGAJOS_PROTEGIDOS
        estudiantes.append(est)
    return {"asignaturas": asignaturas, "periodos": periodos, "estudiantes": estudiantes}


def obtener_estudiante(kb, legajo: str) -> dict:
    leg = re.sub(r"\D", "", str(legajo or ""))
    det = kb.valor("WEB_DETALLE_ESTUDIANTE", _Q_DETALLE_ESTUDIANTE, legajo=leg)
    if det is None:
        raise EstudianteNoEncontradoError(f"No existe el legajo {legajo} en Neo4j.")
    det = dict(det)
    det["protegido"] = det["legajo"] in LEGAJOS_PROTEGIDOS
    return det


def guardar_y_evaluar(kb, datos: EstudianteIn) -> dict:
    if datos.legajo in LEGAJOS_PROTEGIDOS:
        raise EstudianteProtegidoError(
            f"El legajo {datos.legajo} pertenece a un caso de prueba base y está protegido contra modificaciones."
        )

    periodos = {r["periodo"]["id"] for r in kb.leer("WEB_CAT_PERIODOS", _Q_CATALOGO_PERIODOS)}
    if datos.periodo_id not in periodos:
        raise DatoInvalidoError(f"El período «{datos.periodo_id}» no existe en Neo4j (disponibles: {', '.join(sorted(periodos))}).")

    codigos_validos = {r["asignatura"]["codigo"] for r in kb.leer("WEB_CAT_ASIGNATURAS", _Q_CATALOGO_ASIGNATURAS)}
    for m in datos.materias:
        if m.codigo not in codigos_validos:
            raise DatoInvalidoError(f"El código de asignatura {m.codigo} no pertenece al Plan 2023.")
    for cod in datos.intereses:
        if cod not in codigos_validos:
            raise DatoInvalidoError(f"El código de asignatura de interés {cod} no pertenece al Plan 2023.")
    for f in datos.finales_desaprobados:
        if f.codigo not in codigos_validos:
            raise DatoInvalidoError(f"El código de asignatura {f.codigo} en finales desaprobados no pertenece al Plan 2023.")

    consulta_id = f"Q-{datos.legajo}"

    # 1. Limpieza idempotente si el legajo ya existía
    kb.escribir("INGESTA_LIMPIAR", _W_LIMPIAR_ESTUDIANTE, legajo=datos.legajo)

    # 2. Creación de Estudiante, Historia, Contexto, Rendimiento y Consulta
    kb.escribir(
        "INGESTA_BASE",
        _W_CREAR_BASE_ESTUDIANTE,
        legajo=datos.legajo,
        nombre_estudiante=datos.nombre,
        anio_ingreso=datos.anio_ingreso,
        periodo_id=datos.periodo_id,
        fecha_actualizacion=_a_iso(datos.fecha_actualizacion),
        horas_trabajo_semanales=datos.horas_trabajo_semanales,
        turnos_disponibles=datos.turnos_disponibles,
        tope_asignaturas=datos.tope_asignaturas,
        promedio_declarado=datos.promedio_declarado,
        consulta_id=consulta_id,
    )

    # 3. Materias (aprobadas, regulares, cursando, vencidas)
    if datos.materias:
        materias_payload = [
            {
                "codigo": m.codigo,
                "estado": m.estado,
                "intentos": m.intentos,
                "nota": m.nota,
                "fecha_aprobacion": _a_iso(m.fecha_aprobacion),
                "modalidad": m.modalidad,
                "fecha_obtencion": _a_iso(m.fecha_obtencion),
                "fecha_vencimiento": _a_iso(m.fecha_vencimiento),
                "final_rendido": m.final_rendido,
            }
            for m in datos.materias
        ]
        kb.escribir("INGESTA_MATERIAS", _W_CARGAR_MATERIAS, legajo=datos.legajo, materias=materias_payload)

    if datos.intereses:
        kb.escribir("INGESTA_INTERESES", _W_CARGAR_INTERESES, legajo=datos.legajo, intereses=datos.intereses)

    if datos.finales_desaprobados:
        finales_payload = [{"codigo": f.codigo, "fecha": _a_iso(f.fecha)} for f in datos.finales_desaprobados]
        kb.escribir("INGESTA_FINALES", _W_CARGAR_FINALES_DESAPROBADOS, legajo=datos.legajo, finales=finales_payload)

    # 4. Ejecución de las reglas PG2 (M1 -> M2 -> M3 -> M4 + motor difuso)
    motor_pg2.ejecutar_para_consulta(kb, consulta_id)

    # 5. Resumen estructurado para la interfaz
    return kb.valor("WEB_RESUMEN_EVALUACION", _Q_RESUMEN_EVALUACION, consulta_id=consulta_id)


def eliminar_estudiante(kb, legajo: str) -> None:
    leg = re.sub(r"\D", "", str(legajo or ""))
    if not leg:
        raise DatoInvalidoError("Legajo inválido.")
    if leg in LEGAJOS_PROTEGIDOS:
        raise EstudianteProtegidoError(
            f"El legajo {leg} pertenece a un caso de prueba base y está protegido contra eliminación."
        )
    kb.escribir("INGESTA_LIMPIAR", _W_LIMPIAR_ESTUDIANTE, legajo=leg)
    eliminados = kb.escribir("INGESTA_ELIMINAR", _W_ELIMINAR_NODO_ESTUDIANTE, legajo=leg)
    n = eliminados[0].get("eliminados", 0) if eliminados else 0
    if not n:
        raise EstudianteNoEncontradoError(f"No existe el legajo {leg} en Neo4j.")
