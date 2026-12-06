"""Pruebas offline de ingesta de estudiantes, motor PG2 parametrizado y endpoints REST."""
from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient
from fakes import FakeKB, FakeLLM, config

from sita import app as modulo_app
from sita import ingesta, motor_pg2
from sita.orquestador import Orquestador


class FakeKBEscritura(FakeKB):
    def __init__(self):
        super().__init__()
        self.escrituras: list[tuple[str, dict]] = []
        self.estudiantes_extra: list[dict] = []
        self.detalle_extra: dict[str, dict] = {}
        self.resumen_extra: dict[str, dict] = {}

    def leer(self, nombre, cypher, **params):
        self.registro.append({"consulta": nombre, "parametros": params})
        if nombre == "CAT_ESTUDIANTES":
            from fakes import ESTUDIANTES
            return ESTUDIANTES + [{"legajo": e["legajo"], "nombre": e["nombre"]} for e in self.estudiantes_extra]
        if nombre == "WEB_CAT_ASIGNATURAS":
            return [{
                "asignatura": {
                    "codigo": a["codigo"], "sigla": a["sigla"], "nombre": a["nombre"],
                    "nivel": 1, "dictado": "1C", "horas_semanales_plan": 4,
                    "es_electiva": False, "correlativas": [],
                }
            } for a in super().leer("CAT_ASIGNATURAS", "")]
        if nombre == "WEB_CAT_PERIODOS":
            return [
                {"periodo": {"id": "2027-1C", "anio": 2027, "cuatrimestre": "1C", "fecha_inscripcion": "2027-02-22", "fecha_inicio": "2027-03-15"}},
                {"periodo": {"id": "2027-2C", "anio": 2027, "cuatrimestre": "2C", "fecha_inscripcion": "2027-07-26", "fecha_inicio": "2027-08-09"}},
            ]
        if nombre == "WEB_CAT_ESTUDIANTES":
            from fakes import ESTUDIANTES
            todos = [{"legajo": e["legajo"], "nombre": e["nombre"], "anio_ingreso": 2024, "caso": "base"} for e in ESTUDIANTES]
            todos += self.estudiantes_extra
            return [{"estudiante": e} for e in todos]
        if nombre == "WEB_DETALLE_ESTUDIANTE":
            det = self.detalle_extra.get(params["legajo"])
            return [{"detalle": det}] if det else []
        if nombre == "WEB_RESUMEN_EVALUACION":
            res = self.resumen_extra.get(params["consulta_id"])
            return [{"resumen": res}] if res else []
        return super().leer(nombre, cypher, **params)

    def valor(self, nombre, cypher, **params):
        filas = self.leer(nombre, cypher, **params)
        return next(iter(filas[0].values())) if filas else None

    def escribir(self, nombre_consulta, cypher, /, **params):
        self.escrituras.append((nombre_consulta, params))
        if nombre_consulta == "INGESTA_BASE":
            leg = params["legajo"]
            self.estudiantes_extra = [e for e in self.estudiantes_extra if e["legajo"] != leg]
            self.estudiantes_extra.append({
                "legajo": leg, "nombre": params["nombre_estudiante"], "anio_ingreso": params["anio_ingreso"],
                "caso": "Carga desde interfaz web", "periodo": params["periodo_id"],
                "estado_consulta": "resuelta", "corte_en": None,
            })
            self.detalle_extra[leg] = {
                "legajo": leg, "nombre": params["nombre_estudiante"], "anio_ingreso": params["anio_ingreso"],
                "periodo_id": params["periodo_id"], "fecha_actualizacion": params["fecha_actualizacion"],
                "consulta_id": params["consulta_id"], "estado_consulta": "resuelta", "corte_en": None,
                "horas_trabajo_semanales": params["horas_trabajo_semanales"],
                "turnos_disponibles": params["turnos_disponibles"],
                "tope_asignaturas": params["tope_asignaturas"],
                "promedio_declarado": params["promedio_declarado"],
                "intereses": [], "finales_desaprobados": [], "materias": [],
            }
            self.resumen_extra[params["consulta_id"]] = {
                "legajo": leg, "nombre": params["nombre_estudiante"], "consulta_id": params["consulta_id"],
                "periodo": params["periodo_id"], "estado_consulta": "resuelta", "corte_en": None,
                "confiabilidad": {"etiqueta": "alta", "valor": 0.8},
                "habilitadas_cursar": [{"codigo": 15, "sigla": "SO", "nombre": "Sistemas Operativos", "sin_oferta": False}],
                "habilitadas_rendir": [], "bloqueadas": [],
                "capacidad": {"carga_h": 15.0, "capacidad_h": 35.0, "holgura_h": 20.0, "tamano_admisible": 3, "tope_declarado": None},
                "riesgo_atraso": {"etiqueta": "bajo", "valor": 0.2, "salvedad": False},
                "plan": [{"orden": 1, "alcance": "cursar", "asignatura": "Sistemas Operativos", "criterio": "llave"}],
                "advertencias": [], "solicitud_datos": None,
            }
            return [{"consulta_id": params["consulta_id"]}]
        if nombre_consulta == "INGESTA_ELIMINAR":
            leg = params["legajo"]
            antes = len(self.estudiantes_extra)
            self.estudiantes_extra = [e for e in self.estudiantes_extra if e["legajo"] != leg]
            self.detalle_extra.pop(leg, None)
            return [{"eliminados": 1 if len(self.estudiantes_extra) < antes else 0}]
        return []


def test_validacion_estudiante_y_promedio_automatico():
    est = ingesta.EstudianteIn.model_validate({
        "legajo": "49.105",
        "nombre": "  Camila   Rodríguez  ",
        "anio_ingreso": 2024,
        "periodo_id": "2027-2C",
        "horas_trabajo_semanales": 20,
        "turnos_disponibles": ["tarde", "noche", "tarde"],
        "materias": [
            {"codigo": 10, "estado": "aprobada", "nota": 8},
            {"codigo": 15, "estado": "aprobada", "nota": 6},
            {"codigo": 22, "estado": "regular", "fecha_obtencion": "2026-07-01", "fecha_vencimiento": "2028-07-01"},
        ],
    })
    assert est.legajo == "49105"
    assert est.nombre == "Camila Rodríguez"
    assert est.turnos_disponibles == ["tarde", "noche"]
    assert est.promedio_declarado == 7.0
    assert est.materias[0].fecha_aprobacion == date.today()


def test_validacion_rechaza_vencimiento_invalido_y_duplicados():
    with pytest.raises(ValueError, match="vencimiento"):
        ingesta.MateriaEstadoIn.model_validate({
            "codigo": 22, "estado": "regular",
            "fecha_obtencion": "2026-07-01", "fecha_vencimiento": "2026-06-01",
        })
    with pytest.raises(ValueError, match="repetidas"):
        ingesta.EstudianteIn.model_validate({
            "legajo": "49105", "nombre": "Test", "anio_ingreso": 2024, "periodo_id": "2027-2C",
            "materias": [{"codigo": 10, "estado": "aprobada"}, {"codigo": 10, "estado": "regular"}],
        })


def test_motor_pg2_pasos_balanceados():
    import re
    assert len(motor_pg2.PASOS_MOTOR) >= 30
    for nombre, cypher in motor_pg2.PASOS_MOTOR:
        sin_txt = re.sub(r"'[^']*'", "''", cypher)
        for a, b in ("()", "[]", "{}"):
            assert sin_txt.count(a) == sin_txt.count(b), (nombre, a)
        assert set(re.findall(r"\$(\w+)", cypher)) <= {"consulta_id"}, nombre


def test_api_carga_proteccion_y_refresco_catalogo(tmp_path):
    kb = FakeKBEscritura()
    orq = Orquestador(kb, FakeLLM({}, []), config(tmp_path))
    modulo_app.configurar(orq)
    c = TestClient(modulo_app.app)

    # Catálogo inicial
    cat = c.get("/catalogo").json()
    assert len(cat["periodos"]) == 2
    assert any(e["legajo"] == "48115" and e["protegido"] for e in cat["estudiantes"])

    # Los 7 casos base están protegidos (409)
    r_prot = c.post("/estudiantes", json={
        "legajo": "48115", "nombre": "Intento", "anio_ingreso": 2023, "periodo_id": "2027-1C",
    })
    assert r_prot.status_code == 409
    assert c.delete("/estudiantes/48115").status_code == 409

    # Carga de estudiante nuevo -> ejecuta motor y refresca Catalogo en Orquestador
    r_ok = c.post("/estudiantes", json={
        "legajo": "49901", "nombre": "Camila Rodríguez", "anio_ingreso": 2024, "periodo_id": "2027-2C",
        "horas_trabajo_semanales": 20, "turnos_disponibles": ["tarde", "noche"],
        "materias": [{"codigo": 10, "estado": "aprobada", "nota": 8}],
    })
    assert r_ok.status_code == 200
    j = r_ok.json()
    assert j["legajo"] == "49901" and j["estado_consulta"] == "resuelta"
    assert any(n == "INGESTA_BASE" for n, _ in kb.escrituras)
    assert any(n == "MOTOR_9.4" for n, _ in kb.escrituras)

    # El catálogo en memoria de Orquestador ya resuelve el legajo 49901
    est_res, err = orq.catalogo.resolver_estudiante("49901", None)
    assert err is None and est_res["nombre"] == "Camila Rodríguez"

    # Detalle y borrado
    det = c.get("/estudiantes/49901")
    assert det.status_code == 200 and det.json()["protegido"] is False
    assert c.delete("/estudiantes/49901").status_code == 200
    assert orq.catalogo.resolver_estudiante("49901", None)[0] is None
