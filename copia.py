"""Copia completa de CENLAC: toda la base de datos y el programa, en un solo .zip.

Sirve para tener un resguardo fuera de Supabase. Una PC del centro la baja sola todos los días
(ver la carpeta copia-diaria). Si un día Supabase fallara o se borrara algo por error, con la copia
del día anterior la aplicación se vuelve a abrir en esa PC tal como estaba, con todos los usuarios y
contraseñas, y desde ahí se pueden volver a subir los datos a Supabase.

El .zip "cenlac-copia-AAAA-MM-DD.zip" contiene:
- cenlac/                  el programa completo (el mismo que funciona en internet)
- cenlac/registro.db       la base entera en un archivo SQLite (todas las tablas, todas las filas)
- consentimientos.txt      los nombres de los archivos de consentimiento; la PC baja aparte los que le faltan
- LEEME.txt                fecha de la copia, cuántas filas tiene cada tabla y cómo abrirla

No modifica ni borra nada de la base: solo lee.
"""
import os
import sqlite3
import tempfile
import zipfile
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Lo que no va en la copia del programa (datos locales, archivos temporales, claves de esta instalación).
EXCLUIR_CARPETAS = {"__pycache__", ".git", "consentimientos", "copias"}
EXCLUIR_ARCHIVOS = {"clave-secreta.txt", ".instalado"}
EXCLUIR_EXTENSIONES = {".db", ".db-journal", ".pyc", ".log"}


def nombre_archivo(ahora=None):
    return f"cenlac-copia-{(ahora or datetime.now()):%Y-%m-%d}.zip"


def _valor(v):
    """Postgres puede devolver fechas o decimales: en SQLite se guardan como texto o número."""
    if v is None or isinstance(v, (int, float, str, bytes)):
        return v
    return str(v)


def copiar_base(origen, ruta_destino, crear_tablas):
    """Copia todas las tablas de la base en uso (Supabase o SQLite) a un archivo SQLite nuevo.

    crear_tablas(ruta) arma en ese archivo las mismas tablas que usa la app. Devuelve {tabla: filas}.
    """
    crear_tablas(ruta_destino)
    cuentas = {}
    destino = sqlite3.connect(ruta_destino)
    try:
        destino.execute("PRAGMA foreign_keys = OFF")
        tablas = [r[0] for r in destino.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for tabla in tablas:
            columnas_destino = [r[1] for r in destino.execute(f"PRAGMA table_info({tabla})")]
            filas = origen.execute(f"SELECT * FROM {tabla}").fetchall()
            cuentas[tabla] = len(filas)
            if not filas:
                continue
            columnas = [c for c in filas[0].keys() if c in columnas_destino]
            faltan = [c for c in filas[0].keys() if c not in columnas_destino]
            if faltan:  # columna nueva en Supabase que la copia todavía no conoce: se agrega para no perderla
                for c in faltan:
                    destino.execute(f'ALTER TABLE {tabla} ADD COLUMN "{c}"')
                columnas += faltan
            sql = f"INSERT INTO {tabla} ({', '.join(columnas)}) VALUES ({', '.join('?' * len(columnas))})"
            destino.executemany(sql, ([_valor(f[c]) for c in columnas] for f in filas))
        destino.commit()
        # Comprobación: el archivo quedó sano y con las mismas filas.
        if destino.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("La copia de la base quedó dañada.")
        for tabla, n in cuentas.items():
            copiadas = destino.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]
            if copiadas != n:
                raise RuntimeError(f"La copia de {tabla} tiene {copiadas} filas en vez de {n}.")
    finally:
        destino.close()
    return cuentas


def _archivos_del_programa():
    for carpeta, subcarpetas, archivos in os.walk(BASE_DIR):
        subcarpetas[:] = sorted(s for s in subcarpetas if s not in EXCLUIR_CARPETAS and not s.startswith("."))
        for nombre in sorted(archivos):
            if nombre in EXCLUIR_ARCHIVOS or os.path.splitext(nombre)[1] in EXCLUIR_EXTENSIONES:
                continue
            ruta = os.path.join(carpeta, nombre)
            yield ruta, os.path.relpath(ruta, BASE_DIR).replace(os.sep, "/")


def _leeme(ahora, cuentas, consentimientos, origen):
    lineas = [
        "CENLAC - Centro de Lactancia N° 10",
        f"Copia completa del {ahora:%d/%m/%Y} a las {ahora:%H:%M}.",
        f"Tomada de: {origen}",
        "",
        "Filas copiadas de cada tabla:",
    ]
    lineas += [f"  {tabla}: {n}" for tabla, n in sorted(cuentas.items())]
    lineas += [
        f"  archivos de consentimiento: {len(consentimientos)} (se bajan aparte, a la carpeta consentimientos)",
        "",
        "CÓMO ABRIR ESTA COPIA",
        "En la PC de las copias, hacer doble clic en ABRIR-ULTIMA-COPIA.bat (carpeta de las copias).",
        "O a mano: descomprimir este .zip y hacer doble clic en cenlac\\iniciar-cenlac.bat.",
        "Hace falta Python 3 (https://www.python.org/downloads/, marcar \"Add python.exe to PATH\").",
        "Se entra con los mismos usuarios y contraseñas de siempre.",
        "",
        "Contiene datos personales y de salud: no compartir este archivo.",
    ]
    return "\r\n".join(lineas) + "\r\n"


def generar_zip(origen, crear_tablas, descripcion_origen=""):
    """Devuelve (bytes del .zip, {tabla: filas}). origen: conexión de la app (get_db())."""
    ahora = datetime.now()
    with tempfile.TemporaryDirectory() as tmp:
        ruta_db = os.path.join(tmp, "registro.db")
        cuentas = copiar_base(origen, ruta_db, crear_tablas)
        consentimientos = sorted({r[0] for r in origen.execute(
            "SELECT consentimiento_archivo FROM madres WHERE COALESCE(consentimiento_archivo, '') <> ''")})
        ruta_zip = os.path.join(tmp, "copia.zip")
        with zipfile.ZipFile(ruta_zip, "w", zipfile.ZIP_DEFLATED) as z:
            for ruta, relativa in _archivos_del_programa():
                z.write(ruta, "cenlac/" + relativa)
            z.write(ruta_db, "cenlac/registro.db")
            z.writestr("consentimientos.txt", "\r\n".join(consentimientos) + ("\r\n" if consentimientos else ""))
            z.writestr("LEEME.txt", _leeme(ahora, cuentas, consentimientos, descripcion_origen))
        with open(ruta_zip, "rb") as f:
            return f.read(), cuentas
