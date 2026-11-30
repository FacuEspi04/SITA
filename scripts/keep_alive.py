"""Mantiene activa la instancia de Neo4j AuraDB Free (que se pausa tras ~72 h sin actividad).

Hace una consulta de solo lectura trivial (RETURN 1 + conteo de nodos). Pensado para correr cada
pocas horas desde un cron (GitHub Actions, cron del sistema, etc.).

Variables: NEO4J_URI, NEO4J_USER (o NEO4J_USERNAME), NEO4J_PASSWORD, NEO4J_DATABASE (opcional).
Uso:  python scripts/keep_alive.py        (lee .env si existe y python-dotenv está instalado)
Código de salida 0 = OK, 1 = falló (para que el workflow marque el error).
"""
import os
import sys
from datetime import datetime, timezone

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def main() -> int:
    uri = os.getenv("NEO4J_URI")
    user = os.getenv("NEO4J_USER") or os.getenv("NEO4J_USERNAME") or "neo4j"
    password = os.getenv("NEO4J_PASSWORD")
    database = os.getenv("NEO4J_DATABASE") or None
    if not (uri and password):
        print("Faltan NEO4J_URI / NEO4J_PASSWORD.", file=sys.stderr)
        return 1

    from neo4j import READ_ACCESS, GraphDatabase
    ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        with GraphDatabase.driver(uri, auth=(user, password)) as driver:
            driver.verify_connectivity()
            with driver.session(database=database, default_access_mode=READ_ACCESS) as s:
                nodos = s.run("MATCH (n) RETURN count(n) AS c").single()["c"]
        print(f"[{ahora}] Neo4j activo. Nodos en el grafo: {nodos}")
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"[{ahora}] No se pudo consultar Neo4j: {e}\n"
              "Si la instancia ya está pausada, reanudala a mano desde console.neo4j.io.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
