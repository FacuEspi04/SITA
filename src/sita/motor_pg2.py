"""Motor de inferencia PG2 parametrizado por consulta (M1 -> M2 -> M3 -> M4 + Mamdani).

Reproduce exactamente los bloques 5.1, 5.2 y 6.1 a 9.4 de `Grupo_19_PG2_U1.cypher`,
acotados a una única `Consulta` (`$consulta_id`) para evaluar estudiantes cargados
desde la interfaz sin alterar los casos existentes en Neo4j.
"""
from __future__ import annotations

# ------------------------------------------------------------------ Motor difuso (Bloques 5.1 y 5.2)
_FUZZIFICAR = """
MATCH (q:Consulta {id: $consulta_id})-[:MIDE|DETALLA]->(m:Medicion)
WHERE m.valor IS NOT NULL
MATCH (v:VariableLinguistica {nombre: m.variable})-[:TIENE_TERMINO]->(t:TerminoLinguistico)
WITH m, t,
     CASE WHEN m.valor < v.universo_min THEN v.universo_min
          WHEN m.valor > v.universo_max THEN v.universo_max
          ELSE toFloat(m.valor) END AS x
WITH m, t, x,
     CASE
       WHEN t.funcion = 'crisp' THEN x
       WHEN t.funcion = 'gauss_hombro_izq' AND x <= t.centro THEN 1.0
       WHEN t.funcion = 'gauss_hombro_der' AND x >= t.centro THEN 1.0
       ELSE exp(-((x - t.centro)^2) / (2.0 * t.sigma^2))
     END AS mu
MERGE (m)-[p:PERTENECE]->(t)
SET p.mu = mu
WITH m, t, mu ORDER BY mu DESC
WITH m, collect(t.nombre)[0] AS etiqueta, max(mu) AS grado
SET m.etiqueta = etiqueta, m.grado = grado
"""

_INFERIR = """
MATCH (sd:SistemaDifuso)-[:SALIDA]->(vo:VariableLinguistica)
MATCH (q:Consulta {id: $consulta_id})-[:PRODUCE]->(out:VariableDifusa {variable: vo.nombre})
MATCH (sd)-[:CONTIENE]->(r:ReglaDifusa)-[a:ANTECEDENTE]->(t:TerminoLinguistico)<-[:TIENE_TERMINO]-(v:VariableLinguistica)<-[u:USA_VARIABLE]-(sd)
OPTIONAL MATCH (q)-[:MIDE]->(m:Medicion {variable: v.nombre, contexto: u.contexto})-[p:PERTENECE]->(t)
WITH sd, vo, q, out, r, a.grupo AS grupo,
     CASE WHEN p IS NULL THEN 0.0 WHEN a.negado THEN 1.0 - p.mu ELSE p.mu END AS valor_premisa,
     CASE WHEN p IS NULL THEN r.id + ': ' + CASE WHEN a.negado THEN 'NO ' ELSE '' END + t.id
                              + ' (sin medición ' + u.contexto + ')' END AS faltante
WITH sd, vo, q, out, r, grupo, max(valor_premisa) AS valor_grupo, collect(faltante) AS faltantes_grupo
WITH sd, vo, q, out, r, min(valor_grupo) AS alfa,
     reduce(acc = [], f IN collect(faltantes_grupo) | acc + f) AS faltantes_regla
OPTIONAL MATCH (out)-[jv:JUSTIFICADO_POR]->(r)
FOREACH (_ IN CASE WHEN alfa > 0.01 THEN [1] ELSE [] END |
  MERGE (out)-[j:JUSTIFICADO_POR]->(r) SET j.alfa = alfa)
FOREACH (x IN CASE WHEN alfa <= 0.01 AND jv IS NOT NULL THEN [jv] ELSE [] END | DELETE x)
WITH sd, vo, q, out, r, alfa, faltantes_regla
MATCH (r)-[:CONSECUENTE]->(tc:TerminoLinguistico)
WITH sd, vo, q, out, tc, max(alfa) AS g, reduce(acc = [], f IN collect(faltantes_regla) | acc + f) AS faltantes_t
MERGE (out)-[ac:ACTIVA]->(tc)
SET ac.grado = g
WITH sd, vo, q, out,
     collect({e: tc.nombre, f: tc.funcion, c: tc.centro, s: tc.sigma, g: g, pe: tc.prioridad_empate}) AS T,
     reduce(acc = [], f IN collect(faltantes_t) | acc + f) AS sin_dato
UNWIND range(0, 1000) AS i
WITH sd, vo, q, out, T, sin_dato, vo.universo_min + i * (vo.universo_max - vo.universo_min) / 1000.0 AS y
UNWIND T AS x
WITH sd, q, out, T, sin_dato, y, x,
     CASE WHEN (x.f = 'gauss_hombro_izq' AND y <= x.c) OR (x.f = 'gauss_hombro_der' AND y >= x.c) THEN 1.0
          ELSE exp(-((y - x.c)^2) / (2.0 * x.s^2)) END AS mu_t
WITH sd, q, out, T, sin_dato, y, max(CASE WHEN x.g < mu_t THEN x.g ELSE mu_t END) AS mu_agr
WITH sd, q, out, T, sin_dato, sum(y * mu_agr) AS num, sum(mu_agr) AS den
UNWIND T AS x
WITH sd, q, out, sin_dato, num, den, x ORDER BY x.g DESC, x.pe ASC
WITH sd, q, out, sin_dato, num, den, collect(x) AS Ts
SET out.valor = CASE WHEN den > 0 AND Ts[0].g > 0.01 THEN num / den ELSE null END,
    out.etiqueta = CASE WHEN Ts[0].g > 0.01 THEN Ts[0].e ELSE 'sin_activacion' END,
    out.grado_etiqueta = Ts[0].g,
    out.sistema = sd.id,
    out.antecedentes_sin_dato = CASE WHEN size(sin_dato) = 0 THEN null ELSE sin_dato END
MERGE (out)-[:CALCULADA_CON]->(sd)
"""

# ------------------------------------------------------------------ M1 (Bloques 6.1 a 6.8)
_B6_1 = """
MATCH (x01:Regla {id: 'X-01'}), (h02:Regla {id: 'H-02'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:SOLICITADA_POR]->(e:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
OPTIONAL MATCH (h)-[:REGISTRA]->(s:EstadoAcademico)-[:REFIERE_A]->(a:Asignatura)
WITH x01, h02, q, e, h, a, count(s) AS n
WITH x01, h02, q, e, h,
     sum(CASE WHEN n >= 2 THEN n ELSE 0 END) AS duplicados,
     collect(CASE WHEN n >= 2 THEN a.nombre END) AS asignaturas_duplicadas
OPTIONAL MATCH (h)-[:REGISTRA]->(:EstadoAcademico)-[:SUSTENTADO_POR]->(rg:Regularidad)
WHERE rg.fecha_vencimiento <= rg.fecha_obtencion
WITH x01, h02, q, e, h, duplicados, asignaturas_duplicadas, count(rg) AS reg_mal
OPTIONAL MATCH (h)-[:REGISTRA]->(:EstadoAcademico)-[:SUSTENTADO_POR]->(ap:Aprobacion)
WHERE ap.nota IS NULL
WITH x01, h02, q, e, h, asignaturas_duplicadas, duplicados, reg_mal, count(ap) AS aprob_sin_nota
WITH x01, h02, q, e, h, asignaturas_duplicadas, duplicados + reg_mal + aprob_sin_nota AS inconsistencias
SET h.inconsistencias = inconsistencias
FOREACH (_ IN CASE WHEN inconsistencias > 0 OR h.fecha_actualizacion IS NULL THEN [1] ELSE [] END |
  SET q.estado = 'cortada', q.corte_en = 'M1', h.apta_para_juicio = false
  MERGE (sol:Conclusion:SolicitudDatos {id: 'SOL-' + q.id})
  SET sol.ambito = 'historia', sol.estado = 'abierta',
      sol.motivo = 'Registros contradictorios: ' + toString(inconsistencias) + ' inconsistencias',
      sol.faltantes = ['confirmar el estado real de: ' + reduce(t = '', z IN asignaturas_duplicadas | t + z + ' ')]
  MERGE (q)-[:PRODUCE]->(sol)
  MERGE (h)-[:ORIGINA]->(sol)
  MERGE (sol)-[:JUSTIFICADO_POR]->(h02)
  MERGE (sol)-[:JUSTIFICADO_POR]->(x01))
"""

_B6_2 = """
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:SOLICITADA_POR]->(e:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
OPTIONAL MATCH (h)-[:REGISTRA]->(s:EstadoAcademico)-[:REFIERE_A]->(:Asignatura)-[:EXIGE]->(:Correlatividad)-[:APUNTA_A]->(y:Asignatura)
WHERE s.valor IN ['aprobada', 'regular']
WITH q, e, h, collect(DISTINCT y) AS implicadas
WITH q, e, h, implicadas,
     [(h)-[:REGISTRA]->(sy:EstadoAcademico)-[:REFIERE_A]->(ay:Asignatura)
        WHERE sy.valor IN ['aprobada', 'regular', 'vencida'] | ay.codigo] AS registradas
WITH q, e, h, implicadas, [y IN implicadas WHERE NOT y.codigo IN registradas] AS huecos
WITH q, e, h, size(implicadas) AS n_impl, size(huecos) AS n_huecos, [y IN huecos | y.nombre] AS huecos_nombres,
     duration.inDays(h.fecha_actualizacion, q.fecha).days / 30.4375 AS meses
SET h.antiguedad_meses = meses,
    h.completitud = CASE WHEN n_impl = 0 THEN null ELSE 1.0 - toFloat(n_huecos) / n_impl END,
    h.correlativas_implicadas = n_impl, h.correlativas_sin_registro = n_huecos
MERGE (m1:Medicion {id: q.id + ':antiguedad_meses'})
SET m1.variable = 'antiguedad_meses', m1.contexto = 'M1', m1.valor = h.antiguedad_meses
MERGE (m2:Medicion {id: q.id + ':completitud'})
SET m2.variable = 'completitud', m2.contexto = 'M1', m2.valor = h.completitud,
    m2.huecos = CASE WHEN n_huecos = 0 THEN null ELSE huecos_nombres END
MERGE (q)-[:MIDE]->(m1)
MERGE (q)-[:MIDE]->(m2)
MERGE (m1)-[:SOBRE]->(h)
MERGE (m2)-[:SOBRE]->(h)
MERGE (cd:Conclusion:VariableDifusa:ConfiabilidadDato {id: 'CONF-' + q.id})
SET cd.variable = 'confiabilidad_del_dato'
MERGE (q)-[:PRODUCE]->(cd)
MERGE (h)-[:TIENE_CONFIABILIDAD]->(cd)
MERGE (cd)-[:CONDICIONA]->(q)
"""

_B6_3 = """
MATCH (x01:Regla {id: 'X-01'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(cd:ConfiabilidadDato)
MATCH (q)-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
WITH x01, q, cd, h, coalesce(cd.etiqueta, 'sin_activacion') AS etq,
     coalesce(toString(round(h.completitud, 2)), 'sin dato') AS compl_txt
SET h.apta_para_juicio = (etq <> 'baja')
FOREACH (_ IN CASE WHEN etq = 'baja' THEN [1] ELSE [] END |
  SET q.estado = 'cortada', q.corte_en = 'M1'
  MERGE (sol:Conclusion:SolicitudDatos {id: 'SOL-' + q.id})
  SET sol.ambito = 'historia', sol.estado = 'abierta', sol.faltantes = ['actualizar la historia académica'],
      sol.motivo = 'Confiabilidad del dato baja (' + toString(round(cd.valor, 2)) + '): antigüedad '
                   + toString(round(h.antiguedad_meses, 1)) + ' meses, completitud ' + compl_txt
  MERGE (q)-[:PRODUCE]->(sol)
  MERGE (h)-[:ORIGINA]->(sol)
  MERGE (sol)-[:JUSTIFICADO_POR]->(x01)
  MERGE (sol)-[:FUNDAMENTADA_EN]->(cd))
FOREACH (_ IN CASE WHEN etq IN ['media', 'sin_activacion'] THEN [1] ELSE [] END |
  MERGE (adv:Conclusion:Advertencia {id: 'ADV-RESERVA-' + q.id})
  SET adv.tipo = 'juicio_con_reserva', adv.bloquea = false,
      adv.mensaje = CASE WHEN etq = 'media'
                         THEN 'Dictámenes emitidos con reserva: historia de ' + toString(round(h.antiguedad_meses, 1))
                              + ' meses y completitud ' + compl_txt
                         ELSE 'Dictámenes emitidos con reserva: faltan datos para graduar la confiabilidad ('
                              + reduce(s = '', z IN coalesce(cd.antecedentes_sin_dato, []) | s + z + ' / ') + ')' END
  MERGE (q)-[:PRODUCE]->(adv)
  MERGE (adv)-[:JUSTIFICADO_POR]->(x01)
  MERGE (adv)-[:FUNDAMENTADA_EN]->(cd))
"""

_B6_4 = """
MATCH (h01:Regla {id: 'H-01'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:REFERIDA_A]->(per:Periodo)
MATCH (q)-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
      -[:REGISTRA]->(s:EstadoAcademico {valor: 'regular'})-[:SUSTENTADO_POR]->(rg:Regularidad)
MATCH (s)-[:REFIERE_A]->(a:Asignatura)
WITH h01, q, per, s, rg, a, rg.fecha_vencimiento <= per.fecha_inicio AS vencida
SET rg.vigente = NOT vencida,
    rg.meses_para_vencer = CASE WHEN vencida THEN 0.0
                                ELSE duration.inDays(per.fecha_inicio, rg.fecha_vencimiento).days / 30.4375 END
MERGE (rg)-[:SE_EVALUA_EN]->(per)
FOREACH (_ IN CASE WHEN vencida THEN [1] ELSE [] END |
  SET s.valor = 'vencida'
  MERGE (ev:Evento:VencimientoRegularidad {id: 'VENC-' + rg.id})
  SET ev.fecha = rg.fecha_vencimiento
  MERGE (ev)-[:INVALIDA]->(rg)
  MERGE (ev)-[:JUSTIFICADO_POR]->(h01))
"""

_B6_5 = """
MATCH (h03:Regla {id: 'H-03'}), (h04:Regla {id: 'H-04'}), (h05:Regla {id: 'H-05'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
WITH h03, h04, h05, q,
     [(h)-[:REGISTRA]->(s:EstadoAcademico)-[:REFIERE_A]->(a:Asignatura) | [a.codigo, s.valor]] AS pares
MATCH (x:Asignatura)
WITH h03, h04, h05, q, pares, x, [p IN pares WHERE p[0] = x.codigo | p[1]] AS ex
WITH h03, h04, h05, q, pares, x, CASE WHEN size(ex) = 0 THEN 'pendiente' ELSE ex[0] END AS estado_x
WHERE estado_x IN ['pendiente', 'vencida']
OPTIONAL MATCH (x)-[:EXIGE]->(c:Correlatividad)-[:APUNTA_A]->(y:Asignatura)
WITH h03, h04, h05, q, x, c, y, [p IN pares WHERE p[0] = y.codigo | p[1]] AS ey0
WITH h03, h04, h05, q, x, c, y, CASE WHEN size(ey0) = 0 THEN 'pendiente' ELSE ey0[0] END AS ey
WITH h03, h04, h05, q, x,
     collect(CASE WHEN c IS NULL THEN null ELSE
       {c: c, y: y.nombre, ey: ey,
        ok: CASE c.tipo WHEN 'aprobacion' THEN ey = 'aprobada' ELSE ey IN ['regular', 'aprobada'] END} END) AS conds
WITH h03, h04, h05, q, x, conds, [z IN conds WHERE NOT z.ok] AS fallas
MERGE (d:Conclusion:Dictamen {id: q.id + '-CUR-' + toString(x.codigo)})
SET d.alcance = 'cursar', d.asignatura = x.nombre
MERGE (q)-[:PRODUCE]->(d)
MERGE (d)-[:SOBRE]->(x)
FOREACH (_ IN CASE WHEN size(fallas) > 0 THEN [1] ELSE [] END |
  SET d:Bloqueo:BloqueoDirecto, d.profundidad = 1,
      d.condicionado = all(z IN fallas WHERE z.ey = 'cursando'))
FOREACH (z IN fallas | FOREACH (cc IN [z.c] |
  MERGE (d)-[o:ORIGINADO_POR]->(cc)
  SET o.estado_encontrado = z.ey, o.condicionado = (z.ey = 'cursando'),
      o.causa = CASE cc.tipo WHEN 'aprobacion' THEN 'falta aprobar ' ELSE 'falta regularizar ' END + z.y))
FOREACH (_ IN CASE WHEN any(z IN fallas WHERE z.c.tipo = 'aprobacion') THEN [1] ELSE [] END |
  MERGE (d)-[:JUSTIFICADO_POR]->(h03))
FOREACH (_ IN CASE WHEN any(z IN fallas WHERE z.c.tipo = 'regularidad') THEN [1] ELSE [] END |
  MERGE (d)-[:JUSTIFICADO_POR]->(h04))
FOREACH (_ IN CASE WHEN size(fallas) = 0 THEN [1] ELSE [] END |
  SET d:Habilitacion:HabilitacionCursar, d.sin_condiciones = (size(conds) = 0)
  MERGE (d)-[:JUSTIFICADO_POR]->(h05))
FOREACH (z IN CASE WHEN size(fallas) = 0 THEN conds ELSE [] END | FOREACH (cc IN [z.c] |
  MERGE (d)-[:VERIFICA]->(cc)))
FOREACH (_ IN CASE WHEN size(conds) = 0 THEN [1] ELSE [] END |
  MERGE (adv:Conclusion:Advertencia {id: q.id + '-SINCOND-' + toString(x.codigo)})
  SET adv.tipo = 'habilitacion_sin_condiciones', adv.bloquea = false
  MERGE (q)-[:PRODUCE]->(adv)
  MERGE (adv)-[:SOBRE]->(x)
  MERGE (adv)-[:JUSTIFICADO_POR]->(h05))
"""

_B6_6_A = """
MATCH (h07:Regla {id: 'H-07'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
WITH h07, q, [(h)-[:REGISTRA]->(s:EstadoAcademico)-[:REFIERE_A]->(a:Asignatura) | [a.codigo, s.valor]] AS pares
MATCH (x:Asignatura)-[:EXIGE]->(c:Correlatividad)-[:APUNTA_A]->(y:Asignatura)
WHERE (EXISTS { (q)-[:PRODUCE]->(:HabilitacionCursar)-[:SOBRE]->(x) } OR [x.codigo, 'regular'] IN pares)
  AND NOT [y.codigo, 'aprobada'] IN pares
MERGE (adv:Conclusion:Advertencia {id: q.id + '-CSR-' + toString(x.codigo) + '-' + toString(y.codigo)})
SET adv.tipo = 'cursa_sin_rendir', adv.bloquea = false,
    adv.mensaje = 'Puede cursar ' + x.nombre + ' pero no rendirla hasta aprobar ' + y.nombre
MERGE (q)-[:PRODUCE]->(adv)
MERGE (adv)-[:SOBRE]->(x)
MERGE (adv)-[:ORIGINADA_POR]->(c)
MERGE (adv)-[:JUSTIFICADO_POR]->(h07)
"""

_B6_6_B = """
MATCH (h06:Regla {id: 'H-06'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
WITH h06, q, [(h)-[:REGISTRA]->(s:EstadoAcademico)-[:REFIERE_A]->(a:Asignatura) | [a.codigo, s.valor]] AS pares
MATCH (x:Asignatura)
WHERE NOT x:AsignaturaEgreso
  AND ([x.codigo, 'regular'] IN pares OR EXISTS { (q)-[:PRODUCE]->(:HabilitacionCursar)-[:SOBRE]->(x) })
OPTIONAL MATCH (x)-[:EXIGE]->(c:Correlatividad)-[:APUNTA_A]->(y:Asignatura)
WITH h06, q, pares, x, collect(c) AS cs, collect(y.codigo) AS ys
WHERE all(cy IN ys WHERE [cy, 'aprobada'] IN pares)
MERGE (d:Conclusion:Dictamen {id: q.id + '-REN-' + toString(x.codigo)})
SET d:Habilitacion:HabilitacionRendir, d.alcance = 'rendir', d.asignatura = x.nombre,
    d.condicionada_a_regularizar = NOT [x.codigo, 'regular'] IN pares
MERGE (q)-[:PRODUCE]->(d)
MERGE (d)-[:SOBRE]->(x)
MERGE (d)-[:JUSTIFICADO_POR]->(h06)
FOREACH (cc IN cs | MERGE (d)-[:VERIFICA]->(cc))
"""

_B6_6_C = """
MATCH (h09:Regla {id: 'H-09'}), (pf:AsignaturaEgreso)
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
WITH h09, pf, q,
     [(h)-[:REGISTRA]->(s:EstadoAcademico {valor: 'aprobada'})-[:REFIERE_A]->(a:Asignatura) | a.codigo] AS aprobadas,
     size([(h)-[:REGISTRA]->(s2:EstadoAcademico {valor: 'regular'})-[:REFIERE_A]->(pf) | 1]) > 0 AS pf_regular
WITH h09, pf, q, pf_regular, COUNT { MATCH (o:Asignatura) WHERE o.codigo <> 36 AND NOT o.codigo IN aprobadas } AS faltan
FOREACH (_ IN CASE WHEN pf_regular AND faltan = 0 THEN [1] ELSE [] END |
  MERGE (d:Conclusion:Dictamen:Habilitacion:HabilitacionRendir {id: q.id + '-REN-36'})
  SET d.alcance = 'rendir', d.asignatura = pf.nombre, d.condicionada_a_regularizar = false
  MERGE (q)-[:PRODUCE]->(d)
  MERGE (d)-[:SOBRE]->(pf)
  MERGE (d)-[:JUSTIFICADO_POR]->(h09))
"""

_B6_6_D = """
MATCH (h10:Regla {id: 'H-10'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:REFERIDA_A]->(per:Periodo)
MATCH (q)-[:PRODUCE]->(d:HabilitacionCursar)-[:SOBRE]->(x:Asignatura)
WHERE NOT EXISTS { (x)-[:OFRECIDA_EN]->(per) }
SET d.sin_oferta = true
MERGE (adv:Conclusion:Advertencia {id: q.id + '-SINOF-' + toString(x.codigo)})
SET adv.tipo = 'sin_oferta', adv.bloquea = false,
    adv.mensaje = x.nombre + ' está habilitada pero no se dicta en ' + per.id
MERGE (q)-[:PRODUCE]->(adv)
MERGE (adv)-[:SOBRE]->(x)
MERGE (adv)-[:JUSTIFICADO_POR]->(h10)
"""

_B6_6_E = """
MATCH (h11:Regla {id: 'H-11'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(:HistoriaAcademica)
      -[:REGISTRA]->(s:EstadoAcademico)-[:SUSTENTADO_POR]->(:Aprobacion {modalidad: 'equivalencia'})
MATCH (s)-[:REFIERE_A]->(x:Asignatura)
MERGE (dv:Conclusion:Derivacion {id: q.id + '-EQ-' + toString(x.codigo)})
SET dv.destino = 'asesor', dv.causa = 'Aprobación por equivalencia: fuera del alcance de SITA'
MERGE (q)-[:PRODUCE]->(dv)
MERGE (dv)-[:SOBRE]->(x)
MERGE (dv)-[:JUSTIFICADO_POR]->(h11)
"""

_B6_7_A = """
MATCH (h08:Regla {id: 'H-08'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(b:Bloqueo)-[:ORIGINADO_POR]->(:Correlatividad)-[:APUNTA_A]->(x:Asignatura)
MATCH (q)-[:PRODUCE]->(dx:Dictamen {alcance: 'cursar'})-[:SOBRE]->(x)
WHERE dx:Bloqueo OR EXISTS { (q)-[:PRODUCE]->(:Advertencia {tipo: 'cursa_sin_rendir'})-[:SOBRE]->(x) }
MERGE (b)-[:HEREDA_DE]->(dx)
REMOVE b:BloqueoDirecto
SET b:BloqueoHeredado
MERGE (b)-[:JUSTIFICADO_POR]->(h08)
"""

_B6_7_B = """
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(b:BloqueoHeredado)
MATCH p = (b)-[:HEREDA_DE*1..10]->(t:Dictamen)
WHERE NOT EXISTS { (t)-[:HEREDA_DE]->() }
WITH q, b, max(length(p)) AS L, collect(DISTINCT t) AS terminales
SET b.profundidad = L + 1
WITH q, b, terminales
UNWIND terminales AS t
OPTIONAL MATCH (t:Bloqueo)-[:ORIGINADO_POR]->(c1:Correlatividad)
WITH q, b, t, collect(DISTINCT c1) AS r1
OPTIONAL MATCH (q)-[:PRODUCE]->(adv:Advertencia {tipo: 'cursa_sin_rendir'})-[:SOBRE]->(:Asignatura)<-[:SOBRE]-(t)
OPTIONAL MATCH (adv)-[:ORIGINADA_POR]->(c2:Correlatividad)
WITH q, b, r1, collect(DISTINCT c2) AS r2
WITH q, b, r1 + r2 AS raices
UNWIND raices AS c
MERGE (b)-[:CAUSA_RAIZ]->(c)
"""

_B6_8 = """
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})
MERGE (cc:ConjuntoCandidato {id: 'CC-' + q.id})
SET cc.estado_m1 = 'resuelta'
MERGE (q)-[:PRODUCE]->(cc)
WITH q, cc
MATCH (q)-[:PRODUCE]->(d:Habilitacion)-[:SOBRE]->(x:Asignatura)
WHERE (d:HabilitacionCursar AND coalesce(d.sin_oferta, false) = false)
   OR (d:HabilitacionRendir AND d.condicionada_a_regularizar = false)
WITH q, cc, d, x, CASE WHEN d:HabilitacionCursar THEN 'cursar' ELSE 'rendir' END AS alcance
MERGE (i:ItemCandidato {id: q.id + '-IT-' + alcance + '-' + toString(x.codigo)})
SET i.alcance = alcance, i.asignatura = x.nombre, i.codigo = x.codigo
MERGE (cc)-[:CONTIENE]->(i)
MERGE (d)-[:ALIMENTA]->(i)
MERGE (i)-[:SOBRE]->(x)
"""

# ------------------------------------------------------------------ M2 (Bloques 7.1 a 7.4)
_B7_1 = """
MATCH (x02:Regla {id: 'X-02'}), (c01:Regla {id: 'C-01'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:SOLICITADA_POR]->(e:Estudiante)-[:DECLARA_CONTEXTO]->(ctx:ContextoEstudiante)
MATCH (q)-[:PRODUCE]->(cc:ConjuntoCandidato)
WITH x02, c01, q, ctx, cc, COUNT { (cc)-[:CONTIENE]->(:ItemCandidato) } AS base,
     ctx.horas_trabajo_semanales IS NOT NULL AND coalesce(size(ctx.turnos_disponibles), 0) > 0 AS completo
SET ctx.completo = completo, cc.base = base
FOREACH (_ IN CASE WHEN NOT completo THEN [1] ELSE [] END |
  SET q.estado = 'cortada', q.corte_en = 'M2'
  MERGE (sol:Conclusion:SolicitudDatos {id: 'SOL-' + q.id})
  SET sol.ambito = 'contexto', sol.estado = 'abierta',
      sol.faltantes = ['horas de trabajo semanales', 'turnos disponibles'],
      sol.motivo = 'Contexto incompleto: no se estima la capacidad (se conservan los dictámenes de M1)'
  MERGE (q)-[:PRODUCE]->(sol)
  MERGE (ctx)-[:ORIGINA]->(sol)
  MERGE (sol)-[:JUSTIFICADO_POR]->(x02))
FOREACH (_ IN CASE WHEN completo AND base = 0 THEN [1] ELSE [] END |
  SET q.plan_vacio = true
  MERGE (cc)-[:JUSTIFICADO_POR]->(c01))
"""

_B7_2 = """
MATCH (pfe:ParametroModelo {id: 'factor_estudio'}), (phf:ParametroModelo {id: 'horas_preparacion_final'}),
      (pdt:ParametroModelo {id: 'dedicacion_total_sostenible'}), (psc:ParametroModelo {id: 'semanas_cuatrimestre'}),
      (psa:ParametroModelo {id: 'semanas_anual'}), (c02:Regla {id: 'C-02'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(cc:ConjuntoCandidato)
OPTIONAL MATCH (cc)-[:CONTIENE]->(i:ItemCandidato)-[:SOBRE]->(x:Asignatura)
FOREACH (_ IN CASE WHEN i IS NOT NULL THEN [1] ELSE [] END |
  SET i.horas_dedicacion = CASE i.alcance WHEN 'rendir' THEN phf.valor
        ELSE toFloat(x.horas_anuales) / CASE x.dictado WHEN 'Anual' THEN psa.valor ELSE psc.valor END * (1 + pfe.valor) END)
WITH pfe, pdt, psa, c02, q, cc, sum(coalesce(i.horas_dedicacion, 0.0)) AS carga_items
MATCH (q)-[:SOLICITADA_POR]->(e:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
MATCH (e)-[:DECLARA_CONTEXTO]->(ctx:ContextoEstudiante)
WITH pdt, c02, q, cc, carga_items, ctx,
     [(h)-[:REGISTRA]->(s:EstadoAcademico {valor: 'cursando'})-[:REFIERE_A]->(a:Asignatura {dictado: 'Anual'}) |
        toFloat(a.horas_anuales) / psa.valor * (1 + pfe.valor)] AS anuales,
     [(h)-[:REGISTRA]->(s:EstadoAcademico {valor: 'cursando'})-[:REFIERE_A]->(a:Asignatura {dictado: 'Anual'}) | a.nombre] AS anuales_nombres
WITH pdt, c02, q, cc, carga_items, ctx, anuales_nombres, reduce(t = 0.0, v IN anuales | t + v) AS carga_anual
WITH c02, q, cc, carga_items, ctx, anuales_nombres, carga_anual, carga_items + carga_anual AS carga,
     CASE WHEN pdt.valor - ctx.horas_trabajo_semanales < 0 THEN 0.0 ELSE pdt.valor - ctx.horas_trabajo_semanales END AS capacidad
MERGE (ev:Conclusion:EvaluacionCarga {id: 'EVC-' + q.id})
SET ev.carga_horas = carga, ev.carga_items = carga_items, ev.carga_anuales_en_curso = carga_anual,
    ev.anuales_en_curso = CASE WHEN size(anuales_nombres) = 0 THEN null ELSE anuales_nombres END,
    ev.capacidad_horas = capacidad, ev.holgura_horas = capacidad - carga, ev.estado = 'completa'
MERGE (q)-[:PRODUCE]->(ev)
MERGE (ev)-[:EVALUA]->(cc)
MERGE (ev)-[:JUSTIFICADO_POR]->(c02)
MERGE (mc:Medicion:VariableDifusa:CargaEstimada {id: q.id + ':carga_estimada'})
SET mc.variable = 'carga_estimada', mc.contexto = 'M2', mc.valor = carga
MERGE (mk:Medicion:VariableDifusa:CapacidadDisponible {id: q.id + ':capacidad_disponible'})
SET mk.variable = 'capacidad_disponible', mk.contexto = 'M2', mk.valor = capacidad
MERGE (mh:Medicion {id: q.id + ':holgura:M2'})
SET mh.variable = 'holgura', mh.contexto = 'M2', mh.valor = capacidad - carga
MERGE (q)-[:MIDE]->(mc)
MERGE (q)-[:MIDE]->(mk)
MERGE (q)-[:MIDE]->(mh)
MERGE (ev)-[:ESTIMA]->(mc)
MERGE (ev)-[:ESTIMA]->(mk)
MERGE (ctx)-[:SUSTENTA]->(mk)
MERGE (mc)-[sc:SE_CONTRASTA_CON]->(mk)
SET sc.holgura = capacidad - carga
MERGE (rs:Conclusion:VariableDifusa:RiesgoSobrecarga {id: 'RSOB-' + q.id})
SET rs.variable = 'riesgo_sobrecarga'
MERGE (q)-[:PRODUCE]->(rs)
MERGE (ev)-[:ESTIMA]->(rs)
MERGE (mh)-[:SOBRE]->(ev)
"""

_B7_3 = """
MATCH (pub:ParametroModelo {id: 'umbral_promedio_bajo'}), (c03:Regla {id: 'C-03'}), (c04:Regla {id: 'C-04d'}),
      (c05:Regla {id: 'C-05'}), (c06:Regla {id: 'C-06'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(ev:EvaluacionCarga)
MATCH (q)-[:PRODUCE]->(rs:RiesgoSobrecarga)
MATCH (q)-[:PRODUCE]->(cc:ConjuntoCandidato)
MATCH (q)-[:SOLICITADA_POR]->(:Estudiante)-[:TIENE_RENDIMIENTO]->(rh:RendimientoHistorico)-[:SE_BASA_EN]->(h:HistoriaAcademica)
WITH pub, c03, c04, c05, c06, q, ev, rs, cc, rh,
     COUNT { MATCH (h)-[f:REGISTRA_FINAL_DESAPROBADO]->(:Asignatura)
             WHERE duration.inDays(f.fecha, q.fecha).days >= 0 AND duration.inDays(f.fecha, q.fecha).days <= 365 } AS fd12,
     COUNT { MATCH (cc)-[:CONTIENE]->(:ItemCandidato {alcance: 'cursar'})-[:SOBRE]->(:Asignatura {dificultad: 'alta'}) } AS n_alta
WITH c03, c04, c05, c06, q, ev, rs, cc, rh, fd12, n_alta,
     ((rh.promedio IS NOT NULL AND rh.promedio < pub.valor) OR fd12 >= 1) AS bajo
SET rh.finales_desaprobados_12m = fd12, rh.bajo = bajo, rh.regla = c03.id
MERGE (ta:TamanioAdmisible {id: 'TAM-' + q.id})
SET ta.base = cc.base
MERGE (ev)-[:DETERMINA]->(ta)
FOREACH (_ IN CASE WHEN rs.etiqueta = 'alto' THEN [1] ELSE [] END |
  MERGE (aj:Ajuste:AjustePorSobrecarga {id: 'AJS-' + q.id})
  SET aj.unidades = 1, aj.causa = 'sobrecarga'
  MERGE (rs)-[:PROVOCA]->(aj)
  MERGE (aj)-[:REDUCE]->(ta)
  MERGE (aj)-[:JUSTIFICADO_POR]->(c04))
FOREACH (_ IN CASE WHEN rs.etiqueta = 'medio' THEN [1] ELSE [] END |
  MERGE (adv:Conclusion:Advertencia {id: 'ADV-MARGEN-' + q.id})
  SET adv.tipo = 'margen_estrecho', adv.bloquea = false,
      adv.mensaje = 'Holgura de ' + toString(round(ev.holgura_horas, 1)) + ' h/sem: el conjunto entra sin margen'
  MERGE (q)-[:PRODUCE]->(adv)
  MERGE (adv)-[:JUSTIFICADO_POR]->(c04)
  MERGE (adv)-[:FUNDAMENTADA_EN]->(rs))
FOREACH (_ IN CASE WHEN bajo THEN [1] ELSE [] END |
  MERGE (aj2:Ajuste:AjustePorRendimiento {id: 'AJR-' + q.id})
  SET aj2.unidades = 1, aj2.causa = 'rendimiento'
  MERGE (rh)-[:PROVOCA]->(aj2)
  MERGE (aj2)-[:REDUCE]->(ta)
  MERGE (aj2)-[:JUSTIFICADO_POR]->(c05))
FOREACH (_ IN CASE WHEN n_alta >= 3 THEN [1] ELSE [] END |
  MERGE (adv3:Conclusion:Advertencia {id: 'ADV-CONC-' + q.id})
  SET adv3.tipo = 'sobrecarga_concentracion', adv3.bloquea = false,
      adv3.mensaje = toString(n_alta) + ' asignaturas de dificultad alta en el conjunto (dificultad provisoria, P9)'
  MERGE (q)-[:PRODUCE]->(adv3)
  MERGE (adv3)-[:JUSTIFICADO_POR]->(c06))
"""

_B7_4 = """
MATCH (c07:Regla {id: 'C-07'}), (c08:Regla {id: 'C-08'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(:EvaluacionCarga)-[:DETERMINA]->(ta:TamanioAdmisible)
MATCH (q)-[:SOLICITADA_POR]->(:Estudiante)-[:DECLARA_CONTEXTO]->(ctx:ContextoEstudiante)
OPTIONAL MATCH (aj:Ajuste)-[:REDUCE]->(ta)
WITH c07, c08, q, ta, ctx, coalesce(sum(aj.unidades), 0) AS u, collect(aj.causa) AS causas
SET ta.valor = CASE WHEN ta.base - u < 0 THEN 0 ELSE ta.base - u END,
    ta.tope_declarado = ctx.tope_asignaturas,
    ta.ajustes = CASE WHEN size(causas) = 0 THEN null ELSE causas END
MERGE (ta)-[:JUSTIFICADO_POR]->(c07)
FOREACH (_ IN CASE WHEN ctx.tope_asignaturas IS NOT NULL AND ctx.tope_asignaturas < ta.valor THEN [1] ELSE [] END |
  MERGE (adv:Conclusion:Advertencia {id: 'ADV-TOPE-' + q.id})
  SET adv.tipo = 'discrepancia_tope', adv.bloquea = false,
      adv.mensaje = 'Tope declarado ' + toString(ctx.tope_asignaturas) + ' menor que el tamaño admisible ' + toString(ta.valor)
  MERGE (q)-[:PRODUCE]->(adv)
  MERGE (adv)-[:JUSTIFICADO_POR]->(c08))
"""

# ------------------------------------------------------------------ M3 (Bloques 8.1 a 8.3)
_B8_1_A = """
MATCH (e01:Regla {id: 'E-01'}), (e14:Regla {id: 'E-14'}), (e15:Regla {id: 'E-15'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:REFERIDA_A]->(per:Periodo)
MATCH (q)-[:SOLICITADA_POR]->(e:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
WITH e01, e14, e15, q, per, e,
     [(h)-[:REGISTRA]->(s:EstadoAcademico)-[:REFIERE_A]->(:Asignatura)-[:PERTENECE_A]->(n:Nivel)
        WHERE s.valor IN ['regular', 'aprobada', 'cursando'] | n.numero] AS niveles
WITH e01, e14, e15, q, e,
     CASE WHEN per.anio - e.anio_ingreso + 1 > 5 THEN 5
          WHEN per.anio - e.anio_ingreso + 1 < 1 THEN 1
          ELSE per.anio - e.anio_ingreso + 1 END AS nominal,
     reduce(mx = 1, v IN niveles | CASE WHEN v > mx THEN v ELSE mx END) AS alcanzado
SET e.nivel_nominal = nominal, e.nivel_alcanzado = alcanzado
MERGE (rr:Conclusion:ResultadoRiesgo {id: 'RR-' + q.id})
SET rr.nivel_nominal = nominal, rr.nivel_alcanzado = alcanzado
MERGE (q)-[:PRODUCE]->(rr)
MERGE (rr)-[:JUSTIFICADO_POR]->(e01)
FOREACH (_ IN CASE WHEN e.anio_ingreso < 2023 THEN [1] ELSE [] END |
  SET q.estado = 'cortada', q.corte_en = 'M3'
  MERGE (dv:Conclusion:Derivacion {id: 'DER-PLAN-' + q.id})
  SET dv.destino = 'asesor', dv.causa = 'Ingreso anterior al Plan 2023'
  MERGE (q)-[:PRODUCE]->(dv)
  MERGE (dv)-[:JUSTIFICADO_POR]->(e15))
FOREACH (_ IN CASE WHEN alcanzado = 1 THEN [1] ELSE [] END |
  SET rr.riesgo_no_determinable = true
  MERGE (rr)-[:JUSTIFICADO_POR]->(e14))
"""

_B8_1_B = """
MATCH (e02:Regla {id: 'E-02'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(rr:ResultadoRiesgo)
MATCH (q)-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
WITH e02, q, rr, [(h)-[:REGISTRA]->(s:EstadoAcademico)-[:REFIERE_A]->(a:Asignatura) | [a.codigo, s.valor]] AS pares
MATCH (x:Asignatura)-[:PERTENECE_A]->(n:Nivel)
WHERE n.numero < rr.nivel_alcanzado AND x.es_electiva = false
WITH e02, q, rr, x, [p IN pares WHERE p[0] = x.codigo | p[1]] AS ex
WITH e02, q, rr, x, CASE WHEN size(ex) = 0 THEN 'pendiente' ELSE ex[0] END AS estado
WHERE estado IN ['pendiente', 'cursando', 'vencida']
MERGE (ar:FactorDeRiesgo:Arrastre {id: q.id + '-ARR-' + toString(x.codigo)})
SET ar.asignatura = x.nombre, ar.estado_asignatura = estado
MERGE (ar)-[:AFECTA_A]->(x)
MERGE (rr)-[:IDENTIFICA]->(ar)
MERGE (ar)-[:JUSTIFICADO_POR]->(e02)
"""

_B8_1_C = """
MATCH (e05:Regla {id: 'E-05'}), (pu:ParametroModelo {id: 'umbral_cuello_botella'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(rr:ResultadoRiesgo)
MATCH (q)-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
WITH e05, pu, q, rr, [(h)-[:REGISTRA]->(s:EstadoAcademico {valor: 'aprobada'})-[:REFIERE_A]->(a:Asignatura) | a.codigo] AS aprobadas
MATCH (x:Asignatura)-[:PERTENECE_A]->(nx:Nivel)
WHERE NOT x.codigo IN aprobadas
WITH e05, pu, q, rr, x, nx, [(x)-[:ES_CORRELATIVA_DE*1..]->(d:Asignatura) | d.codigo] AS descendientes
MATCH (n:Nivel)<-[:PERTENECE_A]-(y:Asignatura)
WHERE n.numero > nx.numero
WITH e05, pu, q, rr, x, n, descendientes, count(y) AS total,
     sum(CASE WHEN y.codigo IN descendientes THEN 1 ELSE 0 END) AS dependientes
WITH e05, pu, q, rr, x, n, toFloat(dependientes) / total AS proporcion
WHERE proporcion >= pu.valor
MERGE (cb:FactorDeRiesgo:CuelloDeBotella {id: q.id + '-CB-' + toString(x.codigo) + '-N' + toString(n.numero)})
SET cb.asignatura = x.nombre, cb.nivel = n.numero, cb.proporcion = proporcion
MERGE (cb)-[:AFECTA_A]->(x)
MERGE (cb)-[:COMPROMETE]->(n)
MERGE (rr)-[:IDENTIFICA]->(cb)
MERGE (cb)-[:JUSTIFICADO_POR]->(e05)
"""

_B8_1_D = """
MATCH (e06:Regla {id: 'E-06'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(rr:ResultadoRiesgo)
MATCH (q)-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
WITH e06, q, rr, [(h)-[:REGISTRA]->(s:EstadoAcademico {valor: 'aprobada'})-[:REFIERE_A]->(a:Asignatura) | a.codigo] AS aprobadas
MATCH p = (x:Asignatura)-[:ES_CORRELATIVA_DE*0..10]->(y:Asignatura)
WHERE all(n IN nodes(p) WHERE NOT n.codigo IN aprobadas)
WITH e06, q, rr, p ORDER BY length(p) DESC, [n IN nodes(p) | n.codigo] ASC
WITH e06, q, rr, collect(p)[0] AS ruta
MERGE (rc:RutaCritica {id: 'RC-' + q.id})
SET rc.asignaturas = [n IN nodes(ruta) | n.nombre], rc.longitud = size(nodes(ruta))
MERGE (rr)-[:IDENTIFICA]->(rc)
MERGE (rc)-[:JUSTIFICADO_POR]->(e06)
WITH rc, ruta
UNWIND range(0, size(nodes(ruta)) - 1) AS k
WITH rc, nodes(ruta)[k] AS a, k
MERGE (rc)-[c:COMPUESTA_POR]->(a)
SET c.orden = k + 1
"""

_B8_1_E = """
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(b:Bloqueo)-[:SOBRE]->(a:Asignatura)
MATCH (q)-[:PRODUCE]->(:ResultadoRiesgo)-[:IDENTIFICA]->(rc:RutaCritica)-[:COMPUESTA_POR]->(a)
MERGE (b)-[:EVIDENCIA]->(rc)
"""

_B8_2 = """
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(rr:ResultadoRiesgo)
WHERE coalesce(rr.riesgo_no_determinable, false) = false
MATCH (q)-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
OPTIONAL MATCH (rr)-[:IDENTIFICA]->(:Arrastre)-[:AFECTA_A]->(ax:Asignatura)
WITH q, rr, h, max(ax.cant_descendientes) AS crit, count(ax) AS n_arr
OPTIONAL MATCH (h)-[:REGISTRA]->(:EstadoAcademico {valor: 'regular'})-[:SUSTENTADO_POR]->(rg:Regularidad {vigente: true, final_rendido: false})
WITH q, rr, crit, n_arr, collect(rg) AS regs
FOREACH (rg IN regs |
  MERGE (mr:Medicion {id: q.id + ':proximidad:' + rg.id})
  SET mr.variable = 'proximidad_vencimiento', mr.contexto = 'M3-REG', mr.valor = rg.meses_para_vencer
  MERGE (q)-[:DETALLA]->(mr)
  MERGE (mr)-[:SOBRE]->(rg))
WITH q, rr, crit, n_arr,
     reduce(mn = 24.0, rg IN regs | CASE WHEN rg.meses_para_vencer < mn THEN rg.meses_para_vencer ELSE mn END) AS prox
MERGE (ma:Medicion {id: q.id + ':arrastre'})
SET ma.variable = 'arrastre', ma.contexto = 'M3', ma.valor = CASE WHEN n_arr > 0 THEN 1.0 ELSE 0.0 END
MERGE (mp:Medicion {id: q.id + ':proximidad_vencimiento'})
SET mp.variable = 'proximidad_vencimiento', mp.contexto = 'M3', mp.valor = prox
MERGE (q)-[:MIDE]->(ma)
MERGE (q)-[:MIDE]->(mp)
FOREACH (_ IN CASE WHEN crit IS NULL THEN [] ELSE [1] END |
  MERGE (mcr:Medicion {id: q.id + ':criticidad_estructural'})
  SET mcr.variable = 'criticidad_estructural', mcr.contexto = 'M3', mcr.valor = toFloat(crit)
  MERGE (q)-[:MIDE]->(mcr))
MERGE (rk:Conclusion:VariableDifusa:RiesgoAtraso {id: 'RIESGO-' + q.id})
SET rk.variable = 'riesgo_atraso'
MERGE (q)-[:PRODUCE]->(rk)
MERGE (rr)-[:ESTIMA]->(rk)
WITH q, rr, rk, crit, n_arr, prox
OPTIONAL MATCH (q)-[:MIDE]->(mk:CapacidadDisponible)
OPTIONAL MATCH (q)-[:PRODUCE]->(cd:ConfiabilidadDato)
OPTIONAL MATCH (rr)-[:IDENTIFICA]->(ar:Arrastre)
WITH q, rk, crit, n_arr, prox, mk, cd, collect(ar) AS arrastres
FOREACH (k IN CASE WHEN mk IS NULL THEN [] ELSE [mk] END | MERGE (k)-[:MODULA]->(rk))
FOREACH (k IN CASE WHEN cd IS NULL THEN [] ELSE [cd] END | MERGE (k)-[:CONDICIONA]->(rk))
FOREACH (a IN arrastres | MERGE (a)-[:INCREMENTA]->(rk))
"""

_B8_3_A = """
MATCH (e04:Regla {id: 'E-04'}), (pc:ParametroModelo {id: 'corte_alfa_llave'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(rr:ResultadoRiesgo)
MATCH (q)-[:SOLICITADA_POR]->(:Estudiante)-[:POSEE]->(h:HistoriaAcademica)
WITH e04, pc, q, rr, [(h)-[:REGISTRA]->(s:EstadoAcademico {valor: 'aprobada'})-[:REFIERE_A]->(a:Asignatura) | a.codigo] AS aprobadas
MATCH (x:Asignatura)
WHERE NOT x.codigo IN aprobadas AND x.grado_llave >= pc.valor
MERGE (rr)-[l:IDENTIFICA_LLAVE]->(x)
SET l.grado = x.grado_llave, l.regla = e04.id
"""

_B8_3_B = """
MATCH (e07:Regla {id: 'E-07d'}), (pa:ParametroModelo {id: 'corte_alfa_urgencia'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:DETALLA]->(mr:Medicion {variable: 'proximidad_vencimiento'})-[:SOBRE]->(rg:Regularidad)
MATCH (q)-[:PRODUCE]->(rr:ResultadoRiesgo)-[:ESTIMA]->(rk:RiesgoAtraso)
MATCH (mr)-[pim:PERTENECE]->(:TerminoLinguistico {id: 'proximidad_vencimiento:inminente'})
MATCH (mr)-[pce:PERTENECE]->(:TerminoLinguistico {id: 'proximidad_vencimiento:cercana'})
MATCH (rg)<-[:SUSTENTADO_POR]-(:EstadoAcademico)-[:REFIERE_A]->(x:Asignatura)
OPTIONAL MATCH (q)-[:MIDE]->(:CapacidadDisponible)-[pb:PERTENECE]->(:TerminoLinguistico {id: 'capacidad_disponible:baja'})
WITH e07, pa, q, rr, rk, rg, x, mr, pim.mu AS mu_inm, pce.mu AS mu_cer, coalesce(pb.mu, 0.0) AS cap_baja
WITH e07, pa, q, rr, rk, rg, x, mr, mu_inm, mu_cer, cap_baja,
     CASE WHEN mu_inm > mu_cer THEN mu_inm ELSE mu_cer END AS g,
     CASE WHEN mu_cer < cap_baja THEN mu_cer ELSE cap_baja END AS cer_y_capb
WITH e07, pa, q, rr, rk, rg, x, mr, mu_inm, mu_cer, g,
     CASE WHEN mu_inm > cer_y_capb THEN mu_inm ELSE cer_y_capb END AS sev
WHERE g >= 0.05
MERGE (u:FactorDeRiesgo:UrgenciaVencimiento {id: q.id + '-URG-' + toString(x.codigo)})
SET u.asignatura = x.nombre, u.meses = mr.valor, u.grado = g,
    u.severidad = CASE WHEN sev >= pa.valor THEN 'alta' ELSE 'normal' END, u.a_confirmar = false
MERGE (rg)-[:GENERA]->(u)
MERGE (u)-[:AFECTA_A]->(x)
MERGE (rr)-[:IDENTIFICA]->(u)
MERGE (u)-[:INCREMENTA]->(rk)
MERGE (u)-[:JUSTIFICADO_POR]->(e07)
FOREACH (_ IN CASE WHEN g >= pa.valor THEN [1] ELSE [] END |
  MERGE (adv:Conclusion:Advertencia {id: q.id + '-PERDREG-' + toString(x.codigo)})
  SET adv.tipo = 'perdida_regularidad', adv.bloquea = false, adv.severidad = u.severidad,
      adv.mensaje = 'La regularidad de ' + x.nombre + ' vence el ' + toString(rg.fecha_vencimiento)
                    + ' (urgencia ' + toString(round(g, 2)) + ')'
  MERGE (q)-[:PRODUCE]->(adv)
  MERGE (adv)-[:SOBRE]->(x)
  MERGE (adv)-[:JUSTIFICADO_POR]->(e07))
"""

_B8_3_C = """
MATCH (e13:Regla {id: 'E-13'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(rk:RiesgoAtraso)
MATCH (q)-[:PRODUCE]->(cd:ConfiabilidadDato)
OPTIONAL MATCH (q)-[:PRODUCE]->(:ResultadoRiesgo)-[:IDENTIFICA]->(u:UrgenciaVencimiento)
WITH e13, q, rk, cd, collect(u) AS urgencias,
     coalesce(cd.etiqueta, 'sin_activacion') IN ['media', 'sin_activacion'] AS con_salvedad
SET rk.salvedad = con_salvedad
FOREACH (_ IN CASE WHEN con_salvedad THEN [1] ELSE [] END | MERGE (rk)-[:JUSTIFICADO_POR]->(e13))
FOREACH (x IN CASE WHEN con_salvedad THEN urgencias ELSE [] END | SET x.a_confirmar = true)
"""

_B8_3_D = """
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(rk:RiesgoAtraso)
MATCH (f:FactorDeRiesgo)-[:INCREMENTA]->(rk)
OPTIONAL MATCH (rk)-[j:JUSTIFICADO_POR]->(r:ReglaDifusa)
WHERE (f:Arrastre AND r.id IN ['E-08d', 'E-09d', 'E-12d']) OR (f:UrgenciaVencimiento AND r.id IN ['E-09d', 'E-10d'])
WITH q, f, max(j.alfa) AS peso
SET f.peso = coalesce(peso, 0.0)
"""

# ------------------------------------------------------------------ M4 (Bloques 9.1 a 9.4)
_B9_1 = """
MATCH (p01:Regla {id: 'P-01'}), (p02:Regla {id: 'P-02'}), (pin:ParametroModelo {id: 'umbral_intentos'}),
      (pu:ParametroModelo {id: 'corte_alfa_urgencia'}), (pl:ParametroModelo {id: 'corte_alfa_llave'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(:ConjuntoCandidato)-[:CONTIENE]->(i:ItemCandidato)
      -[:SOBRE]->(x:Asignatura)-[:PERTENECE_A]->(n:Nivel)
MATCH (q)-[:PRODUCE]->(rr:ResultadoRiesgo)
MATCH (q)-[:SOLICITADA_POR]->(e:Estudiante)-[:DECLARA_CONTEXTO]->(ctx:ContextoEstudiante)
MATCH (e)-[:POSEE]->(h:HistoriaAcademica)
OPTIONAL MATCH (h)-[:REGISTRA]->(s:EstadoAcademico)-[:REFIERE_A]->(x)
OPTIONAL MATCH (rr)-[:IDENTIFICA]->(u:UrgenciaVencimiento)-[:AFECTA_A]->(x)
OPTIONAL MATCH (rr)-[:IDENTIFICA]->(ar:Arrastre)-[:AFECTA_A]->(x)
WITH p01, p02, pin, pu, pl, q, i, x, n, rr, ctx, s, u, ar,
     (i.alcance = 'rendir' AND u IS NOT NULL AND u.grado >= pu.valor) AS c_urg,
     coalesce(x.grado_llave, 0.0) >= pl.valor AS c_llave,
     ar IS NOT NULL AS c_arr,
     false AS c_oport,
     n.numero < rr.nivel_nominal AS c_inf,
     EXISTS { (ctx)-[:INTERESA_EN]->(x) } AS c_af
WITH p01, p02, pin, q, i, x, rr, s, u, ar, c_urg, c_llave, c_arr, c_oport, c_inf, c_af,
     CASE WHEN c_urg THEN 1 WHEN c_llave THEN 2 WHEN c_arr THEN 3 WHEN c_oport THEN 4
          WHEN c_inf THEN 5 WHEN c_af THEN 6 ELSE 7 END AS rango
SET i.intentos = coalesce(s.intentos, 0), i.urgencia = c_urg, i.es_llave = c_llave, i.arrastre = c_arr,
    i.oportunidad = c_oport, i.nivel_inferior = c_inf, i.afinidad = c_af,
    i.correlativas_que_libera = x.cant_descendientes, i.dificultad = x.dificultad, i.rango = rango
MERGE (pr:Prioridad {id: i.id + '-PRI'})
SET pr.rango = rango,
    pr.criterio = ['urgencia', 'llave', 'arrastre', 'oportunidad', 'nivel_inferior', 'afinidad', 'resto'][rango - 1]
MERGE (i)-[:TIENE_PRIORIDAD]->(pr)
MERGE (pr)-[:JUSTIFICADO_POR]->(p02)
FOREACH (f IN CASE WHEN c_urg THEN [u] ELSE [] END | MERGE (f)-[:FUNDAMENTA]->(pr))
FOREACH (f IN CASE WHEN c_arr THEN [ar] ELSE [] END | MERGE (f)-[:FUNDAMENTA]->(pr))
FOREACH (_ IN CASE WHEN c_llave THEN [1] ELSE [] END |
  MERGE (x)-[fl:FUNDAMENTA]->(pr) SET fl.como = 'llave', fl.grado = x.grado_llave)
FOREACH (_ IN CASE WHEN coalesce(s.intentos, 0) >= pin.valor THEN [1] ELSE [] END |
  SET i.derivado = true
  MERGE (dv:Conclusion:Derivacion {id: i.id + '-TUT'})
  SET dv.destino = 'tutoria', dv.causa = toString(s.intentos) + ' intentos en ' + x.nombre
  MERGE (q)-[:PRODUCE]->(dv)
  MERGE (dv)-[:SOBRE]->(x)
  MERGE (dv)-[:JUSTIFICADO_POR]->(p01))
"""

_B9_2_A = """
MATCH (p05:Regla {id: 'P-05'}), (p06:Regla {id: 'P-06'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(cc:ConjuntoCandidato)
MATCH (q)-[:PRODUCE]->(:EvaluacionCarga)-[:DETERMINA]->(ta:TamanioAdmisible)
MATCH (q)-[:REFERIDA_A]->(per:Periodo)
OPTIONAL MATCH (cc)-[:CONTIENE]->(i:ItemCandidato)
WHERE i IS NULL OR coalesce(i.derivado, false) = false
WITH p05, p06, q, ta, per, i,
     CASE WHEN i IS NULL THEN 2
          WHEN i.dificultad = 'alta' THEN 3 WHEN i.dificultad = 'media' THEN 2 WHEN i.dificultad = 'baja' THEN 1 ELSE 2 END AS dif
ORDER BY i.rango ASC, i.urgencia DESC, i.es_llave DESC, i.arrastre DESC, i.oportunidad DESC,
         i.nivel_inferior DESC, i.afinidad DESC, i.correlativas_que_libera DESC, dif ASC, i.codigo ASC
WITH p05, p06, q, ta, per, [x IN collect(CASE WHEN i IS NULL THEN null ELSE {i: i, dif: dif} END) WHERE x IS NOT NULL] AS orden
WITH p05, p06, q, ta, per, orden,
     CASE WHEN ta.tope_declarado IS NOT NULL AND ta.tope_declarado < ta.valor THEN ta.tope_declarado ELSE ta.valor END AS tef
MERGE (pc:Conclusion:PlanCursado {id: 'PLAN-' + q.id})
SET pc.tamano_efectivo = tef, pc.periodo = per.id
MERGE (q)-[:PRODUCE]->(pc)
MERGE (ta)-[:LIMITA]->(pc)
MERGE (pc)-[:JUSTIFICADO_POR]->(p05)
MERGE (pc)-[:JUSTIFICADO_POR]->(p06)
WITH q, ta, pc, orden, tef
UNWIND CASE WHEN size(orden) = 0 THEN [] ELSE range(0, size(orden) - 1) END AS k
WITH q, ta, pc, orden, tef, k, orden[k].i AS i,
     [orden[k].i.rango, orden[k].i.urgencia, orden[k].i.es_llave, orden[k].i.arrastre, orden[k].i.nivel_inferior,
      orden[k].i.afinidad, orden[k].i.correlativas_que_libera, orden[k].dif] AS clave,
     CASE WHEN k > 0 THEN [orden[k-1].i.rango, orden[k-1].i.urgencia, orden[k-1].i.es_llave, orden[k-1].i.arrastre,
          orden[k-1].i.nivel_inferior, orden[k-1].i.afinidad, orden[k-1].i.correlativas_que_libera, orden[k-1].dif] END AS clave_ant,
     CASE WHEN k < size(orden) - 1 THEN [orden[k+1].i.rango, orden[k+1].i.urgencia, orden[k+1].i.es_llave, orden[k+1].i.arrastre,
          orden[k+1].i.nivel_inferior, orden[k+1].i.afinidad, orden[k+1].i.correlativas_que_libera, orden[k+1].dif] END AS clave_sig
WITH q, ta, pc, tef, k, i,
     (k = tef - 1 AND clave_sig IS NOT NULL AND clave = clave_sig) OR (k = tef AND clave_ant IS NOT NULL AND clave = clave_ant) AS empate
SET i.orden = k + 1, i.incluido = k < tef, i.empate_persistente = empate,
    i.causa_exclusion = CASE WHEN k < tef THEN null WHEN k < ta.valor THEN 'tope declarado' ELSE 'capacidad' END
FOREACH (_ IN CASE WHEN k < tef THEN [1] ELSE [] END |
  MERGE (pc)-[inc:INCLUYE]->(i) SET inc.orden = k + 1)
FOREACH (_ IN CASE WHEN k >= tef THEN [1] ELSE [] END |
  MERGE (pc)-[exc:EXCLUYE]->(i) SET exc.causa = i.causa_exclusion)
FOREACH (_ IN CASE WHEN empate THEN [1] ELSE [] END | SET pc.empate_persistente = true, i.regla_desempate = 'P-04')
"""

_B9_2_B = """
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(pc:PlanCursado)
MATCH (q)-[:PRODUCE]->(:ConjuntoCandidato)-[:CONTIENE]->(i:ItemCandidato {derivado: true})
MERGE (pc)-[e:EXCLUYE]->(i)
SET e.causa = 'derivación a tutoría (P-01)', i.incluido = false, i.causa_exclusion = 'derivación a tutoría (P-01)'
"""

_B9_2_C = """
MATCH (p07:Regla {id: 'P-07'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})
WHERE coalesce(q.plan_vacio, false) OR NOT EXISTS { (q)-[:PRODUCE]->(:PlanCursado)-[:INCLUYE]->(:ItemCandidato) }
MERGE (dv:Conclusion:Derivacion {id: 'DER-VACIO-' + q.id})
SET dv.destino = 'asesor', dv.causa = 'Plan vacío: se recomiendan los finales habilitados'
MERGE (q)-[:PRODUCE]->(dv)
MERGE (dv)-[:JUSTIFICADO_POR]->(p07)
"""

_B9_3 = """
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(pc:PlanCursado)
MATCH (q)-[:PRODUCE]->(ev:EvaluacionCarga)
OPTIONAL MATCH (pc)-[:INCLUYE]->(inc:ItemCandidato)
WITH q, pc, ev, coalesce(sum(inc.horas_dedicacion), 0.0) AS horas_incluidas
WITH q, pc, ev, horas_incluidas, ev.capacidad_horas - (horas_incluidas + ev.carga_anuales_en_curso) AS holgura_plan
OPTIONAL MATCH (q)-[:PRODUCE]->(:ConjuntoCandidato)-[:CONTIENE]->(i:ItemCandidato)
WITH q, pc, horas_incluidas, holgura_plan,
     sum(CASE WHEN i IS NOT NULL AND i.rango <= 3 THEN 1 ELSE 0 END) AS n13,
     sum(CASE WHEN i IS NOT NULL AND i.rango <= 3 AND coalesce(i.incluido, false) THEN 1 ELSE 0 END) AS n13_incluidos
WITH q, pc, horas_incluidas, holgura_plan, CASE WHEN n13 = 0 THEN 1.0 ELSE toFloat(n13_incluidos) / n13 END AS cobertura
SET pc.carga_plan = horas_incluidas, pc.holgura_plan = holgura_plan, pc.cobertura_rangos_1_3 = cobertura
MERGE (mh:Medicion {id: q.id + ':holgura:M4'})
SET mh.variable = 'holgura', mh.contexto = 'M4', mh.valor = holgura_plan
MERGE (mc:Medicion {id: q.id + ':cobertura_prioritaria'})
SET mc.variable = 'cobertura_prioritaria', mc.contexto = 'M4', mc.valor = cobertura
MERGE (q)-[:MIDE]->(mh)
MERGE (q)-[:MIDE]->(mc)
MERGE (mh)-[:SOBRE]->(pc)
MERGE (mc)-[:SOBRE]->(pc)
MERGE (ad:Conclusion:VariableDifusa:AdecuacionPlan {id: 'ADEC-' + q.id})
SET ad.variable = 'adecuacion_plan'
MERGE (q)-[:PRODUCE]->(ad)
MERGE (pc)-[:SE_EVALUA_CON]->(ad)
"""

_B9_4 = """
MATCH (p08:Regla {id: 'P-08'})
MATCH (q:Consulta {id: $consulta_id, estado: 'en_proceso'})-[:PRODUCE]->(ad:AdecuacionPlan)
MATCH (q)-[:PRODUCE]->(pc:PlanCursado)
FOREACH (_ IN CASE WHEN ad.etiqueta = 'media' THEN [1] ELSE [] END |
  MERGE (adv:Conclusion:Advertencia {id: 'ADV-ADEC-' + q.id})
  SET adv.tipo = 'adecuacion_media', adv.bloquea = false,
      adv.mensaje = 'Plan medianamente adecuado (' + toString(round(ad.valor, 2)) + '): holgura '
                    + toString(round(pc.holgura_plan, 1)) + ' h/sem, cobertura ' + toString(round(pc.cobertura_rangos_1_3, 2))
  MERGE (q)-[:PRODUCE]->(adv)
  MERGE (adv)-[:JUSTIFICADO_POR]->(p08)
  MERGE (adv)-[:FUNDAMENTADA_EN]->(ad))
SET q.estado = 'resuelta'
"""

PASOS_MOTOR: list[tuple[str, str]] = [
    ("6.1", _B6_1),
    ("6.2", _B6_2),
    ("5.1-M1", _FUZZIFICAR),
    ("5.2-M1", _INFERIR),
    ("6.3", _B6_3),
    ("6.4", _B6_4),
    ("6.5", _B6_5),
    ("6.6a", _B6_6_A),
    ("6.6b", _B6_6_B),
    ("6.6c", _B6_6_C),
    ("6.6d", _B6_6_D),
    ("6.6e", _B6_6_E),
    ("6.7a", _B6_7_A),
    ("6.7b", _B6_7_B),
    ("6.8", _B6_8),
    ("7.1", _B7_1),
    ("7.2", _B7_2),
    ("5.1-M2", _FUZZIFICAR),
    ("5.2-M2", _INFERIR),
    ("7.3", _B7_3),
    ("7.4", _B7_4),
    ("8.1a", _B8_1_A),
    ("8.1b", _B8_1_B),
    ("8.1c", _B8_1_C),
    ("8.1d", _B8_1_D),
    ("8.1e", _B8_1_E),
    ("8.2", _B8_2),
    ("5.1-M3", _FUZZIFICAR),
    ("5.2-M3", _INFERIR),
    ("8.3a", _B8_3_A),
    ("8.3b", _B8_3_B),
    ("8.3c", _B8_3_C),
    ("8.3d", _B8_3_D),
    ("9.1", _B9_1),
    ("9.2a", _B9_2_A),
    ("9.2b", _B9_2_B),
    ("9.2c", _B9_2_C),
    ("9.3", _B9_3),
    ("5.1-M4", _FUZZIFICAR),
    ("5.2-M4", _INFERIR),
    ("9.4", _B9_4),
]


def ejecutar_para_consulta(kb, consulta_id: str) -> None:
    """Ejecuta en orden todos los bloques de inferencia M1->M4 para una consulta."""
    for nombre, cypher in PASOS_MOTOR:
        kb.escribir(f"MOTOR_{nombre}", cypher, consulta_id=consulta_id)
