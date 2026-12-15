"""Creado con Claude.

Versiones del esquema (§6.2). `esquema.sql` describe siempre la versión actual y
`MIGRACIONES[n]` lleva un proyecto de la versión `n-1` a la `n`. La v2 de la aplicación empieza
en la versión 1 y no comparte numeración con la versión anterior (esquema v6).
"""

import json
import math
import sqlite3
from collections import Counter
from collections.abc import Callable
from importlib import resources

VERSION_ESQUEMA = 2
APLICACION = "timetabling-v2"

Migracion = Callable[[sqlite3.Connection], None]


class ErrorProyecto(Exception):
    """Error al abrir o usar un archivo de proyecto."""


class ErrorVersionEsquema(ErrorProyecto):
    """El proyecto fue creado con una versión más nueva del programa."""


class ErrorProyectoAnterior(ErrorProyecto):
    """El archivo es de la versión anterior de la aplicación (esquema v6): hay que importarlo."""


class ErrorArchivoNoValido(ErrorProyecto):
    """El archivo no es un proyecto de horarios."""


def texto_esquema() -> str:
    return resources.files("timetabling.persistencia").joinpath("esquema.sql").read_text("utf-8")


def crear_esquema(con: sqlite3.Connection) -> None:
    """Crea el esquema actual en una base vacía (dentro de la transacción en curso)."""
    for sentencia in _sentencias(texto_esquema()):
        con.execute(sentencia)
    con.executemany(
        "INSERT INTO metadatos (clave, valor) VALUES (?, ?)",
        [("aplicacion", APLICACION), ("version_esquema", str(VERSION_ESQUEMA))],
    )


def _sentencias(sql: str) -> list[str]:
    """Divide el script en sentencias (el esquema no usa `;` dentro de literales)."""
    sin_comentarios = "\n".join(
        linea for linea in sql.splitlines() if not linea.lstrip().startswith("--")
    )
    return [s.strip() for s in sin_comentarios.split(";") if s.strip()]


def tablas(con: sqlite3.Connection) -> set[str]:
    filas = con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {fila[0] for fila in filas}


def leer_version(con: sqlite3.Connection) -> int:
    """Devuelve la versión del esquema o lanza el error adecuado si el archivo no es de la v2."""
    try:
        existentes = tablas(con)
    except sqlite3.DatabaseError as error:
        raise ErrorArchivoNoValido(
            "El archivo no es una base de datos de proyecto válida."
        ) from error
    if "esquema_version" in existentes and "metadatos" not in existentes:
        raise ErrorProyectoAnterior(
            "Este archivo es de la versión anterior del programa. "
            "Use «Archivo → Importar proyecto anterior…» para convertirlo."
        )
    if "metadatos" not in existentes:
        raise ErrorArchivoNoValido("El archivo no es un proyecto de horarios.")
    filas = dict(con.execute("SELECT clave, valor FROM metadatos").fetchall())
    if filas.get("aplicacion") != APLICACION or "version_esquema" not in filas:
        raise ErrorArchivoNoValido("El archivo no es un proyecto de horarios de esta aplicación.")
    return int(filas["version_esquema"])


def verificar_version(version: int) -> None:
    if version > VERSION_ESQUEMA:
        raise ErrorVersionEsquema(
            f"El proyecto usa la versión {version} del formato y este programa solo entiende "
            f"hasta la {VERSION_ESQUEMA}. Actualice el programa para abrirlo."
        )


def migrar(con: sqlite3.Connection, desde: int) -> int:
    """Aplica las migraciones pendientes (dentro de la transacción en curso)."""
    for destino in range(desde + 1, VERSION_ESQUEMA + 1):
        MIGRACIONES[destino](con)
        con.execute(
            "UPDATE metadatos SET valor = ? WHERE clave = 'version_esquema'", (str(destino),)
        )
    return VERSION_ESQUEMA


# ---------------------------------------------------------------------------- v1 → v2


def duracion_de_referencia(con: sqlite3.Connection, profesor_id: int) -> int:
    """Duración de clase del nivel donde el profesor da (o puede dar) más horas: sus clases
    fijas y las clases sin profesor fijo de sus asignaturas y grados. Si no hay ninguna, el de
    los grados que tiene habilitados; si tampoco, la duración más común de los niveles (o 45).
    En empate gana la duración más corta (la que deja más horas-clase)."""
    horas: Counter[int] = Counter()
    filas = con.execute(
        """
        SELECT n.duracion_min, c.horas_semanales
        FROM clases c
        JOIN clase_destinatarios d ON d.clase_id = c.id AND d.orden = 0
        JOIN grupos g ON g.id = d.grupo_id
        JOIN grados gr ON gr.id = g.grado_id
        JOIN niveles n ON n.id = gr.nivel_id
        WHERE c.id IN (SELECT clase_id FROM clase_profesores WHERE profesor_id = :p)
           OR (NOT EXISTS (SELECT 1 FROM clase_profesores WHERE clase_id = c.id)
               AND c.asignatura_id IN (SELECT asignatura_id FROM profesor_asignaturas
                                       WHERE profesor_id = :p AND tipo = 'imparte')
               AND gr.id IN (SELECT grado_id FROM profesor_grados
                             WHERE profesor_id = :p AND tipo = 'imparte'))
        """,
        {"p": profesor_id},
    ).fetchall()
    for duracion, h in filas:
        horas[duracion] += h
    if not horas:
        for (duracion,) in con.execute(
            """
            SELECT n.duracion_min FROM profesor_grados pg
            JOIN grados gr ON gr.id = pg.grado_id JOIN niveles n ON n.id = gr.nivel_id
            WHERE pg.profesor_id = ? AND pg.tipo = 'imparte'
            """,
            (profesor_id,),
        ):
            horas[duracion] += 1
    if not horas:
        for (duracion,) in con.execute("SELECT duracion_min FROM niveles"):
            horas[duracion] += 1
    if not horas:
        return 45
    mas = max(horas.values())
    return min(d for d, n in horas.items() if n == mas)


def _a_horas_clase(con: sqlite3.Connection) -> None:
    """Las cargas del profesor pasan de minutos a horas-clase (cada franja cuenta 1). Se
    divide entre la duración de su nivel principal; la mínima se redondea hacia abajo y los
    máximos hacia arriba, para que ningún límite quede más estricto que antes. Los valores se
    acotan a los topes de la interfaz (si no, al abrir y guardar el profesor se recortarían).

    Con descanso mínimo 0, el máximo continuo en minutos no restringía nada (en una ventana de
    M minutos no caben más de M ocupados): se conserva así, con el tope de clases seguidas."""
    # Los topes van aquí y no importados del dominio: una migración no debe cambiar si cambia
    # el modelo después.
    tope_semanal, tope_diario, tope_seguidas = 500, 60, 60
    fila = con.execute("SELECT datos FROM configuracion WHERE id = 1").fetchone()
    descanso = json.loads(fila[0]).get("descanso_minimo_min", 10) if fila else 10
    nuevas = {
        "carga_max_semanal": 50,
        "carga_max_diaria": 10,
        "carga_min_semanal": 0,
        "max_clases_seguidas": 5,
    }
    for columna, valor in nuevas.items():
        con.execute(f"ALTER TABLE profesores ADD COLUMN {columna} INTEGER NOT NULL DEFAULT {valor}")
    filas = con.execute(
        "SELECT id, carga_max_semanal_min, carga_max_diaria_min, carga_min_semanal_min, "
        "max_minutos_continuos FROM profesores"
    ).fetchall()
    for ident, max_semana, max_dia, min_semana, continuos in filas:
        d = duracion_de_referencia(con, ident)
        con.execute(
            "UPDATE profesores SET carga_max_semanal = ?, carga_max_diaria = ?, "
            "carga_min_semanal = ?, max_clases_seguidas = ? WHERE id = ?",
            (
                min(tope_semanal, math.ceil(max_semana / d)),
                min(tope_diario, math.ceil(max_dia / d)),
                min(tope_semanal, min_semana // d),
                tope_seguidas
                if descanso == 0
                else min(tope_seguidas, max(1, math.ceil(continuos / d))),
                ident,
            ),
        )
    for columna in (
        "carga_max_semanal_min",
        "carga_max_diaria_min",
        "carga_min_semanal_min",
        "max_minutos_continuos",
    ):
        con.execute(f"ALTER TABLE profesores DROP COLUMN {columna}")


MIGRACIONES: dict[int, Migracion] = {2: _a_horas_clase}
