"""CENLAC - Registro de madres donantes del Centro de Lactancia N° 10."""
import base64
import hmac
import os
import re
import socket
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta
from urllib.parse import quote

from flask import Flask, Response, abort, flash, g, redirect, render_template, request, send_from_directory, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge

import segno

import alta
import archivos
import basedatos
import cierre
import copia
import crecimiento
import dosis
import envivo
import estadisticas_dosis
import fraccion
import frio
import portal
import mensajes
import resguardo
import usuarios

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = basedatos.DB_PATH

app = Flask(__name__)


def clave_secreta():
    """Clave para firmar las sesiones: SECRET_KEY, o una clave aleatoria guardada junto a la base."""
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    ruta = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "clave-secreta.txt")
    try:
        with open(ruta, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        import secrets
        clave = secrets.token_hex(32)
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(clave)
        return clave


app.secret_key = clave_secreta()

# Publicada en internet (Render, Railway, etc.): el servicio de hosting atiende el https y le pasa los pedidos a la app.
if os.environ.get("EN_INTERNET") == "1":
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.config.update(SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")
# Fotos o PDF de los consentimientos informados: carpeta local o Supabase Storage (ver archivos.py).
EXTENSIONES_CONSENTIMIENTO = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".pdf"}
MAX_CONSENTIMIENTO_MB = 15
AVISO_NO_SE_GUARDO = ("No se pudo guardar el archivo del consentimiento en el almacenamiento. "
                      "Los demás datos quedaron guardados; pruebe subirlo de nuevo desde la ficha "
                      "o avise al administrador.")
app.config["MAX_CONTENT_LENGTH"] = MAX_CONSENTIMIENTO_MB * 1024 * 1024

SITUACIONES = {"internada": "Internada", "domicilio": "En domicilio"}
# Si la mamá dona su leche al banco o solo se extrae (por ejemplo, para su propio bebé).
MODALIDADES = {"donante": "Donante", "extraccion": "Solo extracción"}
INTERNACIONES = {"conjunta": "Internación conjunta en maternidad", "neonatologia": "Neonatología"}
TIPOS_REGISTRO = {"extraccion": "Extracción", "estimulo": "Estímulo"}
TIPOS_LECHE = {"calostro": "Calostro", "transicion": "De transición", "madura": "Madura"}
SERVICIOS = {"maternidad": "Maternidad", "neonatologia": "Neonatología", "pediatria": "Pediatría"}
# Tipos de preparado (pedido 10/12). "Leche de fórmula especial" pide nombre, concentración y motivo.
TIPOS_RAPIDOS = ["Leche humana", "Calostro", "Leche de transición", "Leche madura", "Leche humana pasteurizada", "Leche humana fortificada", "Leche de fórmula de inicio 1",
                 "Leche de fórmula de continuación 2", "Leche de fórmula para prematuros", "Leche de fórmula Kass 1000",
                 "Leche de fórmula especial"]
SUGERENCIAS_PREPARACION = TIPOS_RAPIDOS + ["Calostroterapia", "Leche de la propia madre"]
SUGERENCIAS_ESPECIAL = ["Sin lactosa", "Hidrolizado extenso de proteínas", "A base de aminoácidos", "Antirreflujo (AR)",
                        "A base de soja", "Hipercalórica"]
SUGERENCIAS_FORTIFICADOR = ["Fortificador de leche humana en polvo", "Fortificador líquido", "Módulo proteico",
                            "Triglicéridos de cadena media (TCM)"]
SUGERENCIAS_CONCENTRACION = ["1 sobre cada 25 ml", "1 sobre cada 50 ml", "Media dosis (1 sobre cada 50 ml)",
                             "4 g cada 100 ml"]
SUGERENCIAS_FRECUENCIA = ["Cada 2 horas", "Cada 3 horas", "Cada 4 horas", "Cada 6 horas", "Dosis única"]
# Cada actividad: nombre, ícono y texto de ayuda para la descripción.
ACTIVIDADES = {
    "educacion": ("Educación", "📚", "Tema tratado, por ejemplo técnica de extracción, conservación de la leche o posición para amamantar."),
    "limpieza": ("Limpieza del sector", "🧽", "Áreas y equipos limpiados, por ejemplo extractores, heladera, mesadas o pisos."),
    "difusion": ("Difusión", "📣", "Medio y alcance, por ejemplo charla en sala de espera, redes sociales o radio local."),
    "carteleria": ("Cartelería", "🪧", "Carteles colocados o renovados, con su ubicación y contenido."),
    "salida": ("Salidas", "🚐", "Motivo y resultado de la salida, por ejemplo retiro de leche a domicilio, visita a una mamá, charla en un centro de salud o escuela."),
    "envio_leche": ("Envío de leche a pasteurizar", "📤", "Leche cruda enviada (madura, calostro), estado de la cadena de frío y quién la recibió en la institución."),
    "recepcion_leche": ("Recepción de leche pasteurizada", "📥", "Leche pasteurizada que regresó: estado de los frascos y de la cadena de frío, y quién la entregó."),
}
# Circuito de pasteurización: la leche cruda se envía a otra institución para pasteurizarla y esa institución
# la devuelve pasteurizada. En los dos casos se registra la institución, los ml, los frascos y el lote.
ACTIVIDADES_LECHE = ("envio_leche", "recepcion_leche")

ESQUEMA = """
CREATE TABLE IF NOT EXISTS madres (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    apellido TEXT NOT NULL,
    nombre TEXT NOT NULL,
    dni TEXT NOT NULL UNIQUE,
    fecha_nacimiento TEXT,
    telefono TEXT,
    direccion TEXT,
    barrio TEXT,
    localidad TEXT,
    situacion TEXT NOT NULL CHECK (situacion IN ('internada', 'domicilio')),
    modalidad TEXT NOT NULL DEFAULT 'donante' CHECK (modalidad IN ('donante', 'extraccion')),
    tipo_internacion TEXT CHECK (tipo_internacion IN ('conjunta', 'neonatologia')),
    observaciones TEXT,
    factores_riesgo TEXT,
    patologias_cronicas TEXT,
    fecha_alta TEXT,
    alta_observaciones TEXT,
    fecha_registro TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bebes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    madre_id INTEGER NOT NULL REFERENCES madres(id) ON DELETE CASCADE,
    nombre TEXT NOT NULL,
    apellido_materno TEXT NOT NULL,
    fecha_nacimiento TEXT,
    factores_riesgo TEXT,
    patologias_cronicas TEXT,
    sexo TEXT,
    eg_semanas TEXT,
    eg_dias TEXT,
    peso_nacimiento TEXT
);
-- Controles diarios de crecimiento del bebé durante la internación (uno por día)
CREATE TABLE IF NOT EXISTS controles_bebe (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bebe_id INTEGER NOT NULL REFERENCES bebes(id) ON DELETE CASCADE,
    fecha TEXT NOT NULL,
    peso REAL,
    talla REAL,
    pc REAL,
    observaciones TEXT,
    UNIQUE (bebe_id, fecha)
);
CREATE TABLE IF NOT EXISTS padres (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    madre_id INTEGER NOT NULL UNIQUE REFERENCES madres(id) ON DELETE CASCADE,
    nombre TEXT NOT NULL,
    apellido TEXT NOT NULL,
    edad INTEGER,
    convive INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS extracciones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    madre_id INTEGER NOT NULL REFERENCES madres(id) ON DELETE CASCADE,
    fecha_hora TEXT NOT NULL,
    tipo TEXT NOT NULL CHECK (tipo IN ('extraccion', 'estimulo')),
    cantidad_ml REAL,
    tipo_leche TEXT CHECK (tipo_leche IN ('calostro', 'transicion', 'madura')),
    caracteristicas TEXT
);
CREATE TABLE IF NOT EXISTS actividades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha_hora TEXT NOT NULL,
    tipo TEXT NOT NULL CHECK (tipo IN ('educacion', 'limpieza', 'difusion', 'carteleria', 'salida', 'envio_leche', 'recepcion_leche')),
    destinatario_nombre TEXT,
    destinatario_apellido TEXT,
    material TEXT,
    descripcion TEXT,
    lugar TEXT,
    cantidad_ml REAL,
    frascos INTEGER,
    lote TEXT
);
CREATE TABLE IF NOT EXISTS preparaciones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha TEXT NOT NULL,
    hora_entrega TEXT NOT NULL,
    tipo_preparacion TEXT NOT NULL,
    dosis_ml REAL NOT NULL,
    frecuencia TEXT NOT NULL,
    cantidad_dosis INTEGER NOT NULL,
    bebe_nombre TEXT NOT NULL,
    bebe_apellido TEXT NOT NULL,
    servicio TEXT NOT NULL CHECK (servicio IN ('maternidad', 'neonatologia', 'pediatria')),
    observaciones TEXT,
    fortificador TEXT,
    concentracion TEXT,
    indicado_por TEXT,
    hora_primera_dosis TEXT,
    frecuencia_horas INTEGER,
    reemplazada_por INTEGER,
    alta_fecha_hora TEXT,
    alta_usuario_id INTEGER,
    tipo_preparacion2 TEXT,
    dosis_ml2 REAL,
    forma_dos TEXT,
    eliminada TEXT,
    eliminada_usuario_id INTEGER
);
-- Cada entrega de una dosis de una preparación (un clic en su horario). Una misma toma puede entregarse
-- otra vez pasadas 8 horas. Estado: entregada, devuelta (volvió sin usar) o vencida (no se usó en 24 h).
CREATE TABLE IF NOT EXISTS entregas_dosis (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    preparacion_id INTEGER NOT NULL REFERENCES preparaciones(id) ON DELETE CASCADE,
    numero INTEGER NOT NULL,
    fecha_hora TEXT NOT NULL,
    estado TEXT NOT NULL CHECK (estado IN ('entregada', 'devuelta', 'vencida')),
    devuelta_hora TEXT,
    motivo TEXT,
    ml REAL,
    usuario_id INTEGER REFERENCES usuarios(id),
    agente2_id INTEGER REFERENCES usuarios(id),
    agente3_id INTEGER REFERENCES usuarios(id),
    sin_entregar INTEGER
);
CREATE INDEX IF NOT EXISTS idx_entregas_dosis_prep ON entregas_dosis(preparacion_id, numero);
CREATE INDEX IF NOT EXISTS idx_entregas_dosis_fecha ON entregas_dosis(fecha_hora);
CREATE INDEX IF NOT EXISTS idx_extracciones_madre ON extracciones(madre_id, fecha_hora);
"""


def get_db():
    if "db" not in g:
        g.db = basedatos.conectar()
    return g.db


usuarios.iniciar(app, get_db)
envivo.iniciar(app, get_db)
mensajes.iniciar(app, get_db, lambda: usuario_id_actual())
fraccion.iniciar(app, get_db, lambda: usuario_id_actual())
frio.iniciar(app, get_db, lambda: usuario_id_actual())
portal.iniciar(app, get_db, lambda: usuario_id_actual())


@app.errorhandler(403)
def sin_permiso(_e):
    return render_template("sin_permiso.html"), 403


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# Columnas agregadas después de la primera versión: se suman a bases ya existentes.
COLUMNAS_NUEVAS = {
    "madres": ["factores_riesgo", "patologias_cronicas", "fecha_alta", "alta_observaciones",
               "consentimiento_archivo", "consentimiento_fecha", "consentimiento_subido"],
    "preparaciones": ["fortificador", "concentracion", "formula_especial", "especial_concentracion", "especial_detalle"],
    "bebes": ["factores_riesgo", "patologias_cronicas", "sexo", "eg_semanas", "eg_dias", "peso_nacimiento"],
}

TABLAS_CON_USUARIO = ["madres", "extracciones", "preparaciones", "actividades", "controles_bebe"]


def deshacer(db):
    """Después de un error de integridad (DNI repetido) Postgres exige deshacer la transacción."""
    if hasattr(db, "rollback"):
        db.rollback()


def usuario_id_actual():
    return g.usuario["id"] if g.get("usuario") else None


AGENTES_EXTRA = ("agente2_id", "agente3_id")


def _nombre_normal(nombre):
    return " ".join((nombre or "").split()).lower()


def nombres_agentes():
    """Nombres del equipo para elegir el segundo y tercer agente (sin quien está cargando)."""
    return [u[0] for u in get_db().execute(
        "SELECT nombre FROM usuarios WHERE activo = 1 AND rol != 'consulta' AND id != ? ORDER BY nombre",
        (usuario_id_actual() or 0,)).fetchall()]


def equipo_dosis(db):
    """Agentes que entregan dosis junto con quien está conectado (elegidos en Preparaciones, quedan en la sesión).
    Devuelve [(id, nombre)] solo con usuarios activos y distintos de quien carga."""
    ids = [i for i in (session.get("equipo_dosis") or []) if isinstance(i, int) and i != usuario_id_actual()]
    if not ids:
        return []
    nombres = {u[0]: u[1] for u in db.execute(
        f"SELECT id, nombre FROM usuarios WHERE activo = 1 AND rol != 'consulta' AND id IN ({', '.join('?' * len(ids))})", ids)}
    return [(i, nombres[i]) for i in dict.fromkeys(ids) if i in nombres][:len(AGENTES_EXTRA)]


def leer_agentes_extra(db, f):
    """Tarea hecha por 1, 2 o 3 agentes: quien carga más los nombres escritos en agente2 y agente3.
    Devuelve ([agente2_id, agente3_id], errores)."""
    cantidad = f.get("agentes_cantidad") or "1"
    cantidad = int(cantidad) if cantidad in ("1", "2", "3") else 1
    activos = {_nombre_normal(u[1]): u[0] for u in db.execute("SELECT id, nombre FROM usuarios WHERE activo = 1").fetchall()}
    ids, errores = [], []
    for campo, orden in list(zip(("agente2", "agente3"), ("segundo", "tercer")))[:cantidad - 1]:
        escrito = (f.get(campo) or "").strip()
        uid = activos.get(_nombre_normal(escrito))
        if not escrito:
            errores.append(f"Escriba el nombre del {orden} agente que participó.")
        elif uid is None:
            errores.append(f"No hay un usuario activo llamado «{escrito}». Elija el nombre de la lista.")
        elif uid == usuario_id_actual() or uid in ids:
            errores.append("Cada agente que participó tiene que ser una persona distinta.")
        else:
            ids.append(uid)
    return ids + [None] * (len(AGENTES_EXTRA) - len(ids)), errores


def init_db(ruta=None):
    """Crea o actualiza las tablas. Con ruta, arma un archivo SQLite (lo usa la copia completa)."""
    if basedatos.ES_POSTGRES and ruta is None:
        basedatos.crear_tablas_postgres()
        return
    with sqlite3.connect(ruta or DB_PATH) as db:
        db.executescript(ESQUEMA)
        db.executescript(usuarios.ESQUEMA)
        db.executescript(envivo.ESQUEMA_SQLITE)
        db.executescript(mensajes.ESQUEMA_SQLITE)
        db.executescript(fraccion.ESQUEMA_SQLITE)
        db.executescript(dosis.ESQUEMA_SQLITE)
        if "tipo" not in {fila[1] for fila in db.execute("PRAGMA table_info(dosis_ajustes)")}:
            db.execute("ALTER TABLE dosis_ajustes ADD COLUMN tipo TEXT")
        frio.migrar_sqlite(db)
        db.executescript(portal.ESQUEMA_SQLITE)
        # Bases anteriores: la tabla de actividades no admitía "salida" ni envío/recepción de leche (restricción CHECK).
        # Se rehace conservando los datos.
        sql_act = db.execute("SELECT sql FROM sqlite_master WHERE name = 'actividades'").fetchone()[0]
        if "'recepcion_leche'" not in sql_act:
            anteriores = [(fila[1], fila[2]) for fila in db.execute("PRAGMA table_info(actividades)")]
            columnas = [nombre for nombre, _ in anteriores]
            db.execute("ALTER TABLE actividades RENAME TO actividades_anterior")
            db.executescript(ESQUEMA)
            # Columnas agregadas más tarde (por ejemplo usuario_id) que no están en ESQUEMA.
            nuevas = {fila[1] for fila in db.execute("PRAGMA table_info(actividades)")}
            for nombre, tipo_col in anteriores:
                if nombre not in nuevas:
                    db.execute(f"ALTER TABLE actividades ADD COLUMN {nombre} {tipo_col}")
            db.execute(f"INSERT INTO actividades ({', '.join(columnas)}) SELECT {', '.join(columnas)} FROM actividades_anterior")
            db.execute("DROP TABLE actividades_anterior")
        # Bases anteriores: preparaciones no admitía el servicio de pediatría (restricción CHECK). Se rehace conservando los datos.
        sql_prep = db.execute("SELECT sql FROM sqlite_master WHERE name = 'preparaciones'").fetchone()[0]
        if "'pediatria'" not in sql_prep:
            anteriores = [(fila[1], fila[2]) for fila in db.execute("PRAGMA table_info(preparaciones)")]
            columnas = [nombre for nombre, _ in anteriores]
            db.execute("PRAGMA foreign_keys = OFF")
            # Sin esto SQLite cambiaría la referencia de entregas_dosis a la tabla vieja.
            db.execute("PRAGMA legacy_alter_table = ON")
            db.execute("ALTER TABLE preparaciones RENAME TO preparaciones_anterior")
            db.executescript(ESQUEMA)
            nuevas = {fila[1] for fila in db.execute("PRAGMA table_info(preparaciones)")}
            for nombre, tipo_col in anteriores:
                if nombre not in nuevas:
                    db.execute(f"ALTER TABLE preparaciones ADD COLUMN {nombre} {tipo_col}")
            db.execute(f"INSERT INTO preparaciones ({', '.join(columnas)}) SELECT {', '.join(columnas)} FROM preparaciones_anterior")
            db.execute("DROP TABLE preparaciones_anterior")
            db.execute("PRAGMA legacy_alter_table = OFF")
        existentes = {fila[1] for fila in db.execute("PRAGMA table_info(preparaciones)")}
        for col, tipo_col in (("indicado_por", "TEXT"), ("hora_primera_dosis", "TEXT"),
                              ("frecuencia_horas", "INTEGER"), ("reemplazada_por", "INTEGER"),
                              ("alta_fecha_hora", "TEXT"), ("alta_usuario_id", "INTEGER"),
                              ("tipo_preparacion2", "TEXT"), ("dosis_ml2", "REAL"), ("forma_dos", "TEXT"),
                              ("eliminada", "TEXT"), ("eliminada_usuario_id", "INTEGER")):
            if col not in existentes:
                db.execute(f"ALTER TABLE preparaciones ADD COLUMN {col} {tipo_col}")
        if "sin_entregar" not in {fila[1] for fila in db.execute("PRAGMA table_info(entregas_dosis)")}:
            db.execute("ALTER TABLE entregas_dosis ADD COLUMN sin_entregar INTEGER")
        for tabla, columnas in COLUMNAS_NUEVAS.items():
            existentes = {fila[1] for fila in db.execute(f"PRAGMA table_info({tabla})")}
            for col in columnas:
                if col not in existentes:
                    db.execute(f"ALTER TABLE {tabla} ADD COLUMN {col} TEXT")
        if "modalidad" not in {fila[1] for fila in db.execute("PRAGMA table_info(madres)")}:
            db.execute("ALTER TABLE madres ADD COLUMN modalidad TEXT NOT NULL DEFAULT 'donante'")
        # Quién cargó cada registro (para las estadísticas por agente del cierre mensual).
        for tabla in TABLAS_CON_USUARIO:
            if "usuario_id" not in {fila[1] for fila in db.execute(f"PRAGMA table_info({tabla})")}:
                db.execute(f"ALTER TABLE {tabla} ADD COLUMN usuario_id INTEGER REFERENCES usuarios(id)")
        # Tareas hechas en conjunto: hasta dos agentes más además de quien carga (cuentan para cada uno).
        for tabla in TABLAS_CON_USUARIO + ["entregas_dosis"]:
            existentes = {fila[1] for fila in db.execute(f"PRAGMA table_info({tabla})")}
            for col in AGENTES_EXTRA:
                if col not in existentes:
                    db.execute(f"ALTER TABLE {tabla} ADD COLUMN {col} INTEGER REFERENCES usuarios(id)")


@app.template_filter("fecha")
def formato_fecha(valor):
    if not valor:
        return ""
    try:
        return date.fromisoformat(valor).strftime("%d/%m/%Y")
    except ValueError:
        return valor


@app.template_filter("edad")
def calcular_edad(valor):
    if not valor:
        return ""
    try:
        nac = date.fromisoformat(valor)
    except ValueError:
        return ""
    hoy = date.today()
    return hoy.year - nac.year - ((hoy.month, hoy.day) < (nac.month, nac.day))


@app.template_filter("hora")
def formato_hora(valor):
    return valor[11:16] if valor and len(valor) >= 16 else ""


@app.template_filter("mes")
def formato_mes(valor):
    """'2026-10' -> 'oct 2026'."""
    try:
        return f"{cierre.MESES_CORTOS[int(valor[5:7]) - 1]} {valor[:4]}"
    except (TypeError, ValueError, IndexError):
        return valor or ""


@app.template_filter("pct")
def formato_percentil(valor):
    """Percentil para mostrar: P1 a P99, o <P1 / >P99 en los extremos."""
    if valor is None:
        return ""
    if valor < 1:
        return "<P1"
    if valor > 99:
        return ">P99"
    return f"P{round(valor)}"


@app.template_filter("ml")
def formato_ml(valor):
    if valor is None:
        return "-"
    return cierre.num(valor, "ml")


# Tema festivo de Año Nuevo: se muestra solo entre estas fechas (hora de Argentina) y después
# la app vuelve sola a sus colores de siempre. TEMA_ANIO_NUEVO=1 lo fuerza, TEMA_ANIO_NUEVO=0 lo apaga.
TEMA_ANIO_NUEVO_DESDE = date(2026, 12, 31)
TEMA_ANIO_NUEVO_HASTA = date(2027, 1, 7)


def tema_anio_nuevo_activo():
    forzado = os.environ.get("TEMA_ANIO_NUEVO", "").strip()
    if forzado in ("0", "1"):
        return forzado == "1"
    hoy_ar = (datetime.utcnow() - timedelta(hours=3)).date()
    return TEMA_ANIO_NUEVO_DESDE <= hoy_ar <= TEMA_ANIO_NUEVO_HASTA


@app.context_processor
def tema_festivo():
    return {"tema_anio_nuevo": tema_anio_nuevo_activo()}


@app.context_processor
def opciones():
    return {"SITUACIONES": SITUACIONES, "INTERNACIONES": INTERNACIONES, "MODALIDADES": MODALIDADES,
            "ACTIVIDADES_LECHE": ACTIVIDADES_LECHE,
            "TIPOS_REGISTRO": TIPOS_REGISTRO, "TIPOS_LECHE": TIPOS_LECHE, "ACTIVIDADES": ACTIVIDADES,
            "SERVICIOS": SERVICIOS, "SEXOS": crecimiento.SEXOS, "nombres_agentes": nombres_agentes}


def leer_formulario(form):
    """Valida el formulario y devuelve (madre, padre, bebes, errores)."""
    texto = lambda k: (form.get(k) or "").strip()
    errores = []

    madre = {
        "apellido": texto("apellido"),
        "nombre": texto("nombre"),
        "dni": texto("dni"),
        "fecha_nacimiento": texto("fecha_nacimiento") or None,
        "telefono": texto("telefono"),
        "direccion": texto("direccion"),
        "barrio": texto("barrio"),
        "localidad": texto("localidad"),
        "situacion": texto("situacion"),
        "modalidad": texto("modalidad"),
        "tipo_internacion": texto("tipo_internacion") or None,
        "observaciones": texto("observaciones"),
        "factores_riesgo": texto("factores_riesgo"),
        "patologias_cronicas": texto("patologias_cronicas"),
    }
    for campo, etiqueta in (("apellido", "el apellido"), ("nombre", "el nombre"), ("dni", "el DNI")):
        if not madre[campo]:
            errores.append(f"Falta {etiqueta} de la madre.")
    if madre["modalidad"] not in MODALIDADES:
        errores.append("Indique si la madre es donante o solo realiza extracción.")
    if madre["situacion"] not in SITUACIONES:
        errores.append("Indique si la madre está internada o en domicilio.")
    if madre["situacion"] == "internada":
        if madre["tipo_internacion"] not in INTERNACIONES:
            errores.append("Indique si la internación es conjunta en maternidad o en neonatología.")
    else:
        madre["tipo_internacion"] = None

    padre = None
    if texto("padre_nombre") or texto("padre_apellido"):
        edad = texto("padre_edad")
        if edad and not edad.isdigit():
            errores.append("La edad del padre debe ser un número.")
        padre = {
            "nombre": texto("padre_nombre"),
            "apellido": texto("padre_apellido"),
            "edad": int(edad) if edad.isdigit() else None,
            "convive": 1 if form.get("padre_convive") == "si" else 0,
        }
        if not padre["nombre"] or not padre["apellido"]:
            errores.append("Complete nombre y apellido del padre, o deje ambos vacíos.")

    bebes = []
    nombres = form.getlist("bebe_nombre")
    apellidos = form.getlist("bebe_apellido")
    fechas = form.getlist("bebe_fecha")
    riesgos = form.getlist("bebe_riesgo")
    patologias = form.getlist("bebe_patologias")
    ids = form.getlist("bebe_id")
    sexos = form.getlist("bebe_sexo")
    eg_semanas = form.getlist("bebe_eg_semanas")
    eg_dias = form.getlist("bebe_eg_dias")
    pesos = form.getlist("bebe_peso_nacimiento")
    valor = lambda lista, i: (lista[i] if i < len(lista) else "").strip()
    for i, nombre in enumerate(nombres):
        nombre = nombre.strip()
        if not nombre:
            continue
        semanas, dias, peso = valor(eg_semanas, i), valor(eg_dias, i), valor(pesos, i).replace(",", ".")
        if semanas and not (semanas.isdigit() and 22 <= int(semanas) <= 44):
            errores.append(f"La edad gestacional de {nombre} debe estar entre 22 y 44 semanas.")
        if dias and not (dias.isdigit() and int(dias) <= 6):
            errores.append(f"Los días de edad gestacional de {nombre} van de 0 a 6.")
        try:
            peso_ok = not peso or 300 <= float(peso) <= 6500
        except ValueError:
            peso_ok = False
        if not peso_ok:
            errores.append(f"El peso al nacer de {nombre} va en gramos (entre 300 y 6500).")
        bebes.append({
            "id": int(valor(ids, i)) if valor(ids, i).isdigit() else None,
            "nombre": nombre,
            "apellido_materno": valor(apellidos, i) or madre["apellido"],
            "fecha_nacimiento": valor(fechas, i) or None,
            "factores_riesgo": valor(riesgos, i),
            "patologias_cronicas": valor(patologias, i),
            "sexo": valor(sexos, i) if valor(sexos, i) in crecimiento.SEXOS else None,
            "eg_semanas": semanas or None,
            "eg_dias": dias or None,
            "peso_nacimiento": peso or None,
        })

    return madre, padre, bebes, errores


def guardar(db, madre_id, madre, padre, bebes, agentes_extra=(None, None)):
    columnas = list(madre.keys())
    if madre_id is None:
        madre["fecha_registro"] = date.today().isoformat()
        madre["usuario_id"] = usuario_id_actual()
        madre.update(zip(AGENTES_EXTRA, agentes_extra))
        columnas += ["fecha_registro", "usuario_id", *AGENTES_EXTRA]
        cur = db.execute(
            f"INSERT INTO madres ({', '.join(columnas)}) VALUES ({', '.join('?' * len(columnas))})",
            [madre[c] for c in columnas],
        )
        madre_id = cur.lastrowid
    else:
        db.execute(
            f"UPDATE madres SET {', '.join(c + ' = ?' for c in columnas)} WHERE id = ?",
            [madre[c] for c in columnas] + [madre_id],
        )
        db.execute("DELETE FROM padres WHERE madre_id = ?", (madre_id,))

    # Los bebés se actualizan por id para no perder sus controles de crecimiento.
    existentes = {r[0] for r in db.execute("SELECT id FROM bebes WHERE madre_id = ?", (madre_id,))}
    campos = ["nombre", "apellido_materno", "fecha_nacimiento", "factores_riesgo", "patologias_cronicas",
              "sexo", "eg_semanas", "eg_dias", "peso_nacimiento"]
    conservados = set()
    for b in bebes:
        if b.get("id") in existentes:
            db.execute(f"UPDATE bebes SET {', '.join(c + ' = ?' for c in campos)} WHERE id = ?",
                       [b.get(c) for c in campos] + [b["id"]])
            conservados.add(b["id"])
        else:
            db.execute(f"INSERT INTO bebes (madre_id, {', '.join(campos)}) VALUES (?{', ?' * len(campos)})",
                       [madre_id] + [b.get(c) for c in campos])
    for bebe_id in existentes - conservados:
        db.execute("DELETE FROM bebes WHERE id = ?", (bebe_id,))
    if padre:
        db.execute(
            "INSERT INTO padres (madre_id, nombre, apellido, edad, convive) VALUES (?, ?, ?, ?, ?)",
            (madre_id, padre["nombre"], padre["apellido"], padre["edad"], padre["convive"]),
        )
    db.commit()
    return madre_id


def cargar_madre(madre_id):
    db = get_db()
    madre = db.execute("SELECT * FROM madres WHERE id = ?", (madre_id,)).fetchone()
    if madre is None:
        abort(404)
    padre = db.execute("SELECT * FROM padres WHERE madre_id = ?", (madre_id,)).fetchone()
    bebes = db.execute("SELECT * FROM bebes WHERE madre_id = ? ORDER BY id", (madre_id,)).fetchall()
    return madre, padre, bebes


def resumen_extracciones(madre_id):
    db = get_db()
    registros = db.execute(
        "SELECT * FROM extracciones WHERE madre_id = ? ORDER BY fecha_hora DESC, id DESC", (madre_id,)
    ).fetchall()
    dias = []
    for r in registros:
        dia = r["fecha_hora"][:10]
        if not dias or dias[-1]["dia"] != dia:
            dias.append({"dia": dia, "registros": [], "total_ml": 0})
        dias[-1]["registros"].append(r)
        dias[-1]["total_ml"] += r["cantidad_ml"] or 0
    total = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(cantidad_ml), 0) FROM extracciones WHERE madre_id = ?", (madre_id,)
    ).fetchone()
    return {"dias": dias, "cantidad": total[0], "total_ml": total[1]}


VISTAS = {
    "": "Activas (sin alta)",
    "todas": "Todas",
    "internada": "Internadas",
    "domicilio": "En domicilio",
    "donante": "Donantes",
    "extraccion": "Solo extracción",
    "riesgo": "Con patologías o factores de riesgo",
}

SQL_RIESGO = """(COALESCE(m.factores_riesgo, '') <> '' OR COALESCE(m.patologias_cronicas, '') <> ''
                 OR EXISTS (SELECT 1 FROM bebes b WHERE b.madre_id = m.id
                            AND (COALESCE(b.factores_riesgo, '') <> '' OR COALESCE(b.patologias_cronicas, '') <> '')))"""


@app.route("/")
def listado():
    # El perfil Consulta trabaja con la vista mini (widget de escritorio).
    if not usuarios.puede("completo"):
        return redirect(url_for("widget"))
    q = (request.args.get("q") or "").strip()
    ver = request.args.get("ver") or ""
    # El perfil Consulta no ve datos de salud: no puede filtrar por riesgo.
    if ver not in VISTAS or (ver == "riesgo" and not usuarios.puede("completo")):
        ver = ""
    inicio_mes = date.today().replace(day=1).isoformat()
    sql = f"""SELECT m.*, (SELECT COUNT(*) FROM bebes b WHERE b.madre_id = m.id) AS cant_bebes,
                    (SELECT SUM(e.cantidad_ml) FROM extracciones e WHERE e.madre_id = m.id) AS total_ml,
                    {SQL_RIESGO} AS con_riesgo
             FROM madres m WHERE 1 = 1"""
    params = []
    if q:
        campos = ["m.apellido", "m.nombre", "m.barrio", "m.localidad"] + (["m.dni"] if usuarios.puede("completo") else [])
        sql += " AND (" + " OR ".join(f"{c} LIKE ?" for c in campos) + ")"
        params += [f"%{q}%"] * len(campos)
    # La pantalla principal muestra solo las madres sin alta (del mes actual y anteriores).
    # Las dadas de alta se ven en "Todas" y en la búsqueda por texto, que busca en todo el histórico.
    if ver != "todas" and not q:
        sql += " AND (m.fecha_alta IS NULL OR m.fecha_alta = '')"
    if ver in SITUACIONES:
        sql += " AND m.situacion = ?"
        params.append(ver)
    elif ver in MODALIDADES:
        sql += " AND m.modalidad = ?"
        params.append(ver)
    elif ver == "riesgo":
        sql += " AND " + SQL_RIESGO
    sql += " ORDER BY m.fecha_registro DESC, m.id DESC"
    db = get_db()
    madres = db.execute(sql, params).fetchall()
    return render_template("listado.html", madres=madres, mensajes=mensajes.vigentes(db),
                           max_mensaje=mensajes.MAX_CARACTERES, q=q, ver=ver, vistas=VISTAS,
                           inicio_mes=inicio_mes, resumen=resumen_inicio(db))


def resumen_inicio(db):
    """Contadores del mes en curso y del año actual (el año arranca de cero cada 1 de enero, sin borrar datos)."""
    hoy = date.today()
    desde = {"mes": hoy.strftime("%Y-%m"), "anio": str(hoy.year)}
    resumen = {}
    for periodo, prefijo in desde.items():
        largo = len(prefijo)
        resumen[periodo] = {
            "madres": db.execute("SELECT COUNT(*) FROM madres WHERE substr(fecha_registro, 1, ?) = ?",
                                 (largo, prefijo)).fetchone()[0],
            "bebes": db.execute("""SELECT COUNT(*) FROM bebes b JOIN madres m ON m.id = b.madre_id
                                   WHERE substr(m.fecha_registro, 1, ?) = ?""", (largo, prefijo)).fetchone()[0],
            "extracciones": db.execute("SELECT COUNT(*) FROM extracciones WHERE substr(fecha_hora, 1, ?) = ?",
                                       (largo, prefijo)).fetchone()[0],
            "ml": db.execute("SELECT COALESCE(SUM(cantidad_ml), 0) FROM extracciones WHERE substr(fecha_hora, 1, ?) = ?",
                             (largo, prefijo)).fetchone()[0],
        }
    resumen["nombre_mes"] = cierre.MESES[hoy.month - 1]
    resumen["anio_actual"] = hoy.year
    resumen["madres_total"] = db.execute("SELECT COUNT(*) FROM madres").fetchone()[0]
    return resumen


@app.route("/widget")
def widget():
    """Vista mini para dejar abierta en el escritorio de la PC (pantalla principal del perfil Consulta).
    Solo datos básicos: sin DNI, teléfono, domicilio ni datos de salud."""
    db = get_db()
    madres = db.execute("""SELECT m.id, m.apellido, m.nombre, m.barrio, m.localidad, m.situacion, m.tipo_internacion,
                                  m.fecha_registro, m.modalidad,
                                  (SELECT COALESCE(SUM(e.cantidad_ml), 0) FROM extracciones e WHERE e.madre_id = m.id) AS total_ml,
                                  (SELECT MAX(e.fecha_hora) FROM extracciones e WHERE e.madre_id = m.id) AS ultima
                           FROM madres m WHERE m.fecha_alta IS NULL OR m.fecha_alta = ''
                           ORDER BY m.apellido COLLATE NOCASE, m.nombre COLLATE NOCASE""").fetchall()
    bebes = {}
    for b in db.execute("SELECT madre_id, nombre, apellido_materno FROM bebes ORDER BY id"):
        bebes.setdefault(b["madre_id"], []).append(f"{b['nombre']} {b['apellido_materno'] or ''}".strip())
    return render_template("widget.html", madres=madres, bebes=bebes, resumen=resumen_inicio(db),
                           ahora=datetime.now())


@app.route("/sw.js")
def service_worker():
    """El service worker se sirve desde la raíz para que la app instalada abarque todas las pantallas."""
    r = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript", max_age=0)
    r.headers["Service-Worker-Allowed"] = "/"
    return r


def direccion_red():
    """Dirección con la que otros dispositivos del WiFi llegan a este servidor (http://IP:puerto)."""
    host = request.host
    nombre = host.split(":")[0]
    if nombre not in ("localhost", "127.0.0.1", "::1", "[::1]"):
        return request.host_url.rstrip("/")
    puerto = host.split(":")[1] if ":" in host else "80"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no envía nada: solo elige la placa de red
            ip = s.getsockname()[0]
    except OSError:
        return request.host_url.rstrip("/")
    return f"http://{ip}" + ("" if puerto == "80" else f":{puerto}")


@app.route("/instalar")
def instalar():
    """Cómo instalar CENLAC como aplicación en la PC y en el celular, con un QR para abrirla desde el celular."""
    url = direccion_red() + url_for("listado")
    qr = segno.make(url, error="m").svg_inline(scale=5, border=2, dark="#4a4360", omitsize=True)
    return render_template("instalar.html", url=url, qr=qr, en_internet=os.environ.get("EN_INTERNET") == "1", segura=request.is_secure or request.host.startswith(("localhost", "127.0.0.1")))


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(os.path.join(app.static_folder, "iconos"), "centro-lactancia.ico",
                               mimetype="image/vnd.microsoft.icon")


@app.route("/widget/acceso-directo.bat")
def widget_acceso_directo():
    """Acceso directo para Windows. Al ejecutarlo crea en el escritorio el ícono "CENLAC"
    (con la gota) que abre el widget en una ventana chica, sin barras del navegador, y lo abre."""
    url = request.host_url.rstrip("/") + url_for("widget")
    icono = request.host_url.rstrip("/") + url_for("favicon")
    ps = f"""
$d = Join-Path $env:LOCALAPPDATA 'CentroLactanciaWidget'
New-Item -ItemType Directory -Force $d | Out-Null
$ico = Join-Path $d 'centro-lactancia.ico'
try {{ Invoke-WebRequest -UseBasicParsing '{icono}' -OutFile $ico }} catch {{}}
$nav = @("${{env:ProgramFiles(x86)}}\\Microsoft\\Edge\\Application\\msedge.exe", "$env:ProgramFiles\\Microsoft\\Edge\\Application\\msedge.exe",
         "$env:ProgramFiles\\Google\\Chrome\\Application\\chrome.exe", "${{env:ProgramFiles(x86)}}\\Google\\Chrome\\Application\\chrome.exe",
         "$env:LOCALAPPDATA\\Google\\Chrome\\Application\\chrome.exe") | Where-Object {{ Test-Path $_ }} | Select-Object -First 1
if (-not $nav) {{ Start-Process '{url}'; exit }}
$argumentos = '--app={url} --user-data-dir="' + $d + '" --window-size=380,640 --window-position=40,40'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'CENLAC.lnk'))
$s.TargetPath = $nav
$s.Arguments = $argumentos
if (Test-Path $ico) {{ $s.IconLocation = $ico }}
$s.Description = 'CENLAC - Centro de Lactancia N° 10'
$s.Save()
Start-Process $nav -ArgumentList $argumentos
"""
    codificado = base64.b64encode(ps.encode("utf-16-le")).decode()
    texto = "\r\n".join([
        "@echo off",
        "rem CENLAC: crea en el escritorio el icono de la gota que abre el widget",
        "rem en una ventana chica, sin barras del navegador. Alcanza con ejecutarlo una vez.",
        f"powershell -NoProfile -ExecutionPolicy Bypass -EncodedCommand {codificado}",
        "",
    ])
    return Response(texto, mimetype="application/x-bat",
                    headers={"Content-Disposition": "attachment; filename=cenlac-acceso-directo.bat"})


def validar_consentimiento(archivo):
    """Devuelve un mensaje de error, o None si el archivo es válido (o no se cargó ninguno)."""
    if not archivo or not archivo.filename:
        return None
    ext = os.path.splitext(archivo.filename)[1].lower()
    if ext not in EXTENSIONES_CONSENTIMIENTO:
        return "El consentimiento debe ser una foto (JPG, PNG, WEBP o HEIC) o un PDF."
    return None


def guardar_consentimiento(db, madre_id, archivo, fecha_firma):
    """Guarda el archivo del consentimiento informado y reemplaza al anterior, si había."""
    if archivo and archivo.filename:
        ext = os.path.splitext(archivo.filename)[1].lower()
        nombre = f"consentimiento-madre-{madre_id}-{datetime.now():%Y%m%d%H%M%S}{ext}"
        archivos.guardar(nombre, archivo)
        anterior = db.execute("SELECT consentimiento_archivo FROM madres WHERE id = ?", (madre_id,)).fetchone()[0]
        db.execute("UPDATE madres SET consentimiento_archivo = ?, consentimiento_subido = ? WHERE id = ?",
                   (nombre, datetime.now().strftime("%Y-%m-%d %H:%M"), madre_id))
        borrar_archivo_consentimiento(anterior)
    if fecha_firma is not None:
        db.execute("UPDATE madres SET consentimiento_fecha = ? WHERE id = ?", (fecha_firma or None, madre_id))
    db.commit()


def borrar_archivo_consentimiento(nombre):
    archivos.borrar(nombre)


@app.errorhandler(RequestEntityTooLarge)
def archivo_muy_grande(_e):
    flash(f"El archivo es demasiado grande (máximo {MAX_CONSENTIMIENTO_MB} MB). Pruebe con una foto de menor resolución.",
          "error")
    return redirect(request.referrer or url_for("listado"))


@app.route("/madres/<int:madre_id>/consentimiento")
def ver_consentimiento(madre_id):
    madre, _, _ = cargar_madre(madre_id)
    if not madre["consentimiento_archivo"]:
        abort(404)
    contenido = archivos.leer(madre["consentimiento_archivo"])
    if contenido is None:
        abort(404)
    datos, tipo = contenido
    return Response(datos, mimetype=tipo, headers={"Cache-Control": "private, no-store"})


@app.route("/madres/<int:madre_id>/consentimiento", methods=["POST"])
def subir_consentimiento(madre_id):
    cargar_madre(madre_id)
    archivo = request.files.get("consentimiento")
    error = validar_consentimiento(archivo)
    if not archivo or not archivo.filename:
        error = "Elija la foto o el PDF del consentimiento."
    if error:
        flash(error, "error")
    else:
        # Si no se indica la fecha de firma, se conserva la que ya estaba cargada.
        try:
            guardar_consentimiento(get_db(), madre_id, archivo,
                                   (request.form.get("consentimiento_fecha") or "").strip() or None)
        except archivos.ErrorAlmacenamiento:
            flash(AVISO_NO_SE_GUARDO, "error")
        else:
            flash("Consentimiento informado cargado.")
    return redirect(url_for("ver", madre_id=madre_id) + "#consentimiento")


@app.route("/madres/<int:madre_id>/consentimiento/eliminar", methods=["POST"])
def eliminar_consentimiento(madre_id):
    madre, _, _ = cargar_madre(madre_id)
    db = get_db()
    db.execute("UPDATE madres SET consentimiento_archivo = NULL, consentimiento_subido = NULL WHERE id = ?", (madre_id,))
    db.commit()
    borrar_archivo_consentimiento(madre["consentimiento_archivo"])
    flash("Se quitó el archivo del consentimiento.")
    return redirect(url_for("ver", madre_id=madre_id) + "#consentimiento")


@app.route("/madres/nueva", methods=["GET", "POST"])
def nueva():
    if request.method == "POST":
        madre, padre, bebes, errores = leer_formulario(request.form)
        extra, errores_extra = leer_agentes_extra(get_db(), request.form)
        errores += errores_extra
        archivo = request.files.get("consentimiento")
        if validar_consentimiento(archivo):
            errores.append(validar_consentimiento(archivo))
        if not errores:
            try:
                madre_id = guardar(get_db(), None, madre, padre, bebes, extra)
            except basedatos.ErrorIntegridad:
                deshacer(get_db())
                errores.append("Ya existe una madre registrada con ese DNI.")
            else:
                try:
                    guardar_consentimiento(get_db(), madre_id, archivo,
                                           (request.form.get("consentimiento_fecha") or "").strip())
                except archivos.ErrorAlmacenamiento:
                    flash(AVISO_NO_SE_GUARDO, "error")
                flash("¡Listo! La mamá donante quedó registrada. Gracias por sumarla.")
                return redirect(url_for("ver", madre_id=madre_id))
        for e in errores:
            flash(e, "error")
        return render_template("formulario.html", madre=madre, padre=padre, bebes=bebes, titulo="Nueva madre donante")
    # Desde el Portal madres («Crear ficha») llegan los datos que la mamá cargó al registrarse.
    previos = {k: request.args[k] for k in ("nombre", "apellido", "dni", "telefono", "modalidad") if request.args.get(k)}
    return render_template("formulario.html", madre=previos, padre=None, bebes=[], titulo="Nueva madre donante")


@app.route("/madres/<int:madre_id>")
def ver(madre_id):
    madre, padre, bebes = cargar_madre(madre_id)
    ahora = datetime.now()
    return render_template(
        "ver.html", madre=madre, padre=padre, bebes=bebes, ext=resumen_extracciones(madre_id),
        crec=resumen_crecimiento(get_db(), bebes), SEXOS=crecimiento.SEXOS,
        etiqueta_nueva=etiqueta_de_madre(request.args.get("etiqueta", type=int), madre_id),
        hoy=ahora.strftime("%Y-%m-%d"), ahora=ahora.strftime("%H:%M"),
        ubicaciones=frio.opciones_ubicacion(get_db()), LUGARES=frio.LUGARES,
    )


@app.route("/madres/<int:madre_id>/extracciones", methods=["POST"])
def nueva_extraccion(madre_id):
    cargar_madre(madre_id)
    f = request.form
    fecha, hora = (f.get("fecha") or "").strip(), (f.get("hora") or "").strip()
    tipo = f.get("tipo") or ""
    tipo_leche = f.get("tipo_leche") or None
    cantidad = (f.get("cantidad_ml") or "").strip().replace(",", ".")
    errores = []
    try:
        fecha_hora = datetime.strptime(f"{fecha} {hora}", "%Y-%m-%d %H:%M").strftime("%Y-%m-%d %H:%M")
    except ValueError:
        errores.append("Indique fecha y hora válidas.")
    if tipo not in TIPOS_REGISTRO:
        errores.append("Indique si es extracción o estímulo.")
    if tipo_leche is not None and tipo_leche not in TIPOS_LECHE:
        errores.append("Tipo de leche no válido.")
    try:
        cantidad_ml = float(cantidad) if cantidad else None
        if cantidad_ml is not None and not 0 <= cantidad_ml <= 2000:
            raise ValueError
    except ValueError:
        errores.append("La cantidad debe ser un número de mililitros (0 a 2000).")
    if tipo == "extraccion" and not cantidad:
        errores.append("Indique la cantidad extraída en mililitros.")
    # Dónde se extrajo (para el N° de lote: CRLH o DOM) y dónde se guarda el frasco (Cadena de frío).
    lugar_ext = f.get("lugar_extraccion") if f.get("lugar_extraccion") in frio.LUGARES else None
    ubicacion = (f.get("ubicacion") or "").strip()[:60] or None if tipo == "extraccion" else None
    extra, errores_extra = leer_agentes_extra(get_db(), f)
    errores += errores_extra
    if errores:
        for e in errores:
            flash(e, "error")
    else:
        db = get_db()
        cur = db.execute(
            "INSERT INTO extracciones (madre_id, fecha_hora, tipo, cantidad_ml, tipo_leche, caracteristicas, usuario_id, "
            "agente2_id, agente3_id, lugar_extraccion, ubicacion) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (madre_id, fecha_hora, tipo, cantidad_ml, tipo_leche, (f.get("caracteristicas") or "").strip(),
             usuario_id_actual(), *extra, lugar_ext, ubicacion),
        )
        db.commit()
        flash(f"{TIPOS_REGISTRO[tipo]} registrada. Ya está lista su etiqueta con código QR.")
        # Se vuelve a la ficha mostrando la etiqueta QR del registro recién guardado.
        return redirect(url_for("ver", madre_id=madre_id, etiqueta=cur.lastrowid) + "#etiqueta-nueva")
    return redirect(url_for("ver", madre_id=madre_id) + "#extracciones")


def datos_etiqueta(ext_id):
    """Datos de la etiqueta de una extracción: texto legible y código QR en SVG."""
    fila = get_db().execute(
        "SELECT e.*, m.nombre, m.apellido, m.modalidad FROM extracciones e JOIN madres m ON m.id = e.madre_id WHERE e.id = ?",
        (ext_id,)).fetchone()
    if fila is None:
        return None
    fecha_hora = datetime.strptime(fila["fecha_hora"], "%Y-%m-%d %H:%M")
    leche = TIPOS_LECHE.get(fila["tipo_leche"], "Sin indicar")
    cantidad = formato_ml(fila["cantidad_ml"]) if fila["cantidad_ml"] is not None else "Sin indicar"
    texto = "\n".join([
        f"CENTRO DE LACTANCIA N° 10 - {TIPOS_REGISTRO[fila['tipo']]} N° {fila['id']}",
        f"Madre: {fila['apellido']}, {fila['nombre']}",
        f"Madre {'DONANTE' if (fila['modalidad'] or 'donante') == 'donante' else 'SOLO EXTRACCIÓN'}",
        f"Leche: {leche}",
        f"Cantidad: {cantidad}",
        f"Fecha y hora: {fecha_hora:%d/%m/%Y %H:%M}",
    ])
    qr = segno.make(texto, error="m")
    return {
        "id": fila["id"], "madre_id": fila["madre_id"], "madre": f"{fila['apellido']}, {fila['nombre']}",
        "tipo": TIPOS_REGISTRO[fila["tipo"]], "leche": leche, "modalidad": fila["modalidad"] or "donante", "tipo_leche": fila["tipo_leche"],
        "cantidad": cantidad, "fecha": f"{fecha_hora:%d/%m/%Y}", "hora": f"{fecha_hora:%H:%M}", "texto": texto,
        "svg": qr.svg_inline(border=2, dark="#2b2440", omitsize=True),
    }


def etiqueta_de_madre(ext_id, madre_id):
    e = datos_etiqueta(ext_id) if ext_id else None
    return e if e and e["madre_id"] == madre_id else None


@app.route("/extracciones/<int:ext_id>/etiqueta")
def etiqueta_extraccion(ext_id):
    e = datos_etiqueta(ext_id)
    if e is None:
        abort(404)
    return render_template("etiqueta.html", e=e, imprimir=request.args.get("imprimir") == "1")


@app.route("/madres/<int:madre_id>/alta", methods=["POST"])
def dar_alta(madre_id):
    cargar_madre(madre_id)
    fecha = (request.form.get("fecha_alta") or "").strip()
    try:
        fecha = date.fromisoformat(fecha).isoformat()
    except ValueError:
        flash("Indique una fecha de alta válida.", "error")
        return redirect(url_for("ver", madre_id=madre_id) + "#alta")
    db = get_db()
    db.execute("UPDATE madres SET fecha_alta = ?, alta_observaciones = ? WHERE id = ?",
               (fecha, (request.form.get("alta_observaciones") or "").strip(), madre_id))
    db.commit()
    flash("¡Alta registrada! Ya podés descargar el reconocimiento con la guía de cuidados.")
    return redirect(url_for("ver", madre_id=madre_id) + "#alta")


@app.route("/madres/<int:madre_id>/alta/anular", methods=["POST"])
def anular_alta(madre_id):
    cargar_madre(madre_id)
    db = get_db()
    db.execute("UPDATE madres SET fecha_alta = NULL WHERE id = ?", (madre_id,))
    db.commit()
    flash("Se anuló el alta. La mamá vuelve a figurar como activa.")
    return redirect(url_for("ver", madre_id=madre_id) + "#alta")


@app.route("/madres/<int:madre_id>/alta.pdf")
def alta_pdf(madre_id):
    d = alta.datos_alta(get_db(), madre_id)
    if d is None:
        abort(404)
    m = d["madre"]
    pdf = alta.generar_pdf(d, m["fecha_alta"], m["alta_observaciones"] or "")
    base = unicodedata.normalize("NFKD", f"{m['apellido']}-{m['nombre']}").encode("ascii", "ignore").decode()
    nombre = f"alta-reconocimiento-{base}.pdf".replace(" ", "-")
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


@app.route("/extracciones/<int:ext_id>/eliminar", methods=["POST"])
def eliminar_extraccion(ext_id):
    db = get_db()
    fila = db.execute("SELECT madre_id FROM extracciones WHERE id = ?", (ext_id,)).fetchone()
    if fila is None:
        abort(404)
    db.execute("DELETE FROM extracciones WHERE id = ?", (ext_id,))
    db.commit()
    flash("Registro de extracción eliminado.")
    return redirect(url_for("ver", madre_id=fila["madre_id"]) + "#extracciones")


@app.route("/madres/<int:madre_id>/editar", methods=["GET", "POST"])
def editar(madre_id):
    madre_db, padre_db, bebes_db = cargar_madre(madre_id)
    if request.method == "POST":
        madre, padre, bebes, errores = leer_formulario(request.form)
        archivo = request.files.get("consentimiento")
        if validar_consentimiento(archivo):
            errores.append(validar_consentimiento(archivo))
        if not errores:
            try:
                guardar(get_db(), madre_id, madre, padre, bebes)
            except basedatos.ErrorIntegridad:
                deshacer(get_db())
                errores.append("Ya existe otra madre registrada con ese DNI.")
            else:
                try:
                    guardar_consentimiento(get_db(), madre_id, archivo,
                                           (request.form.get("consentimiento_fecha") or "").strip())
                except archivos.ErrorAlmacenamiento:
                    flash(AVISO_NO_SE_GUARDO, "error")
                flash("¡Listo! Guardamos los cambios.")
                return redirect(url_for("ver", madre_id=madre_id))
        for e in errores:
            flash(e, "error")
        madre["id"] = madre_id
        madre["consentimiento_archivo"] = madre_db["consentimiento_archivo"]
        return render_template("formulario.html", madre=madre, padre=padre, bebes=bebes, titulo="Editar madre donante")
    return render_template(
        "formulario.html", madre=dict(madre_db), padre=padre_db and dict(padre_db),
        bebes=[dict(b) for b in bebes_db], titulo="Editar madre donante",
    )


@app.route("/madres/<int:madre_id>/eliminar", methods=["POST"])
def eliminar(madre_id):
    madre, _, _ = cargar_madre(madre_id)
    db = get_db()
    db.execute("DELETE FROM madres WHERE id = ?", (madre_id,))
    db.commit()
    borrar_archivo_consentimiento(madre["consentimiento_archivo"])
    flash("Registro eliminado.")
    return redirect(url_for("listado"))


@app.route("/actividades", methods=["GET", "POST"])
def actividades():
    db = get_db()
    if request.method == "POST":
        f = request.form
        texto = lambda k: (f.get(k) or "").strip()
        tipo = texto("tipo")
        errores = []
        try:
            fecha_hora = datetime.strptime(f"{texto('fecha')} {texto('hora')}", "%Y-%m-%d %H:%M").strftime("%Y-%m-%d %H:%M")
        except ValueError:
            errores.append("Indique fecha y hora válidas.")
        if tipo not in ACTIVIDADES:
            errores.append("Elija el tipo de actividad.")
        nombre, apellido, material = texto("destinatario_nombre"), texto("destinatario_apellido"), texto("material")
        if tipo == "educacion" and not (nombre and apellido):
            errores.append("En educación, indique nombre y apellido de la persona a quien se dirige.")
        if tipo == "limpieza" and not material:
            errores.append("En limpieza, indique el material utilizado.")
        lugar = texto("lugar")
        if tipo == "salida" and not lugar:
            errores.append("En salidas, indique el lugar o destino.")
        extra, errores_extra = leer_agentes_extra(db, f)
        errores += errores_extra
        cantidad_ml = frascos = None
        if tipo in ACTIVIDADES_LECHE:
            if not lugar:
                errores.append("Indique la institución " + ("a la que se envió la leche a pasteurizar." if tipo == "envio_leche" else "que devolvió la leche pasteurizada."))
            try:
                cantidad_ml = float(texto("cantidad_ml").replace(",", "."))
                if cantidad_ml <= 0:
                    raise ValueError
            except ValueError:
                errores.append("Indique la cantidad de leche en ml (un número mayor que cero).")
            if texto("frascos"):
                if texto("frascos").isdigit():
                    frascos = int(texto("frascos"))
                else:
                    errores.append("La cantidad de frascos debe ser un número entero.")
        if errores:
            for e in errores:
                flash(e, "error")
        else:
            db.execute(
                "INSERT INTO actividades (fecha_hora, tipo, destinatario_nombre, destinatario_apellido, material, "
                "descripcion, lugar, cantidad_ml, frascos, lote, usuario_id, agente2_id, agente3_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (fecha_hora, tipo,
                 nombre if tipo == "educacion" else None, apellido if tipo == "educacion" else None,
                 material if tipo == "limpieza" else None, texto("descripcion"),
                 lugar if tipo == "salida" or tipo in ACTIVIDADES_LECHE else None,
                 cantidad_ml, frascos, (texto("lote") or None) if tipo in ACTIVIDADES_LECHE else None,
                 usuario_id_actual(), *extra),
            )
            db.commit()
            if tipo in ACTIVIDADES_LECHE:
                flash(f"Envío a pasteurizar registrado: {formato_ml(cantidad_ml)} a {lugar}." if tipo == "envio_leche"
                      else f"Recepción de leche pasteurizada registrada: {formato_ml(cantidad_ml)} de {lugar}.")
            else:
                flash(f"Actividad de {ACTIVIDADES[tipo][0].lower()} registrada.")
            return redirect(url_for("actividades"))
        return redirect(url_for("actividades", tipo=tipo))

    filtro = request.args.get("filtro") or ""
    sql = ("SELECT a.*, u1.nombre AS cargo_nombre, u2.nombre AS agente2_nombre, u3.nombre AS agente3_nombre "
           "FROM actividades a LEFT JOIN usuarios u1 ON u1.id = a.usuario_id "
           "LEFT JOIN usuarios u2 ON u2.id = a.agente2_id LEFT JOIN usuarios u3 ON u3.id = a.agente3_id")
    params = []
    if filtro in ACTIVIDADES:
        sql += " WHERE a.tipo = ?"
        params.append(filtro)
    lista = db.execute(sql + " ORDER BY a.fecha_hora DESC, a.id DESC LIMIT 200", params).fetchall()
    conteo = dict(db.execute("SELECT tipo, COUNT(*) FROM actividades GROUP BY tipo").fetchall())
    mes = datetime.now().strftime("%Y-%m")
    leche_mes = dict(db.execute("SELECT tipo, COALESCE(SUM(cantidad_ml), 0) FROM actividades "
                                "WHERE tipo IN ('envio_leche', 'recepcion_leche') AND substr(fecha_hora, 1, 7) = ? GROUP BY tipo",
                                (mes,)).fetchall())
    # Leche que salió a pasteurizar y todavía no volvió (todo el histórico) e instituciones ya usadas.
    leche_total = dict(db.execute("SELECT tipo, COALESCE(SUM(cantidad_ml), 0) FROM actividades "
                                  "WHERE tipo IN ('envio_leche', 'recepcion_leche') GROUP BY tipo").fetchall())
    en_pasteurizacion = max(leche_total.get("envio_leche", 0) - leche_total.get("recepcion_leche", 0), 0)
    instituciones = [f[0] for f in db.execute(
        "SELECT lugar FROM actividades WHERE tipo IN ('envio_leche', 'recepcion_leche') AND lugar IS NOT NULL "
        "GROUP BY lugar ORDER BY MAX(fecha_hora) DESC LIMIT 20").fetchall()]
    ahora = datetime.now()
    return render_template(
        "actividades.html", actividades=lista, filtro=filtro, conteo=conteo, leche_mes=leche_mes,
        en_pasteurizacion=en_pasteurizacion, instituciones=instituciones,
        tipo_elegido=request.args.get("tipo") or "educacion",
        hoy=ahora.strftime("%Y-%m-%d"), ahora=ahora.strftime("%H:%M"),
    )


@app.route("/actividades/<int:act_id>/eliminar", methods=["POST"])
def eliminar_actividad(act_id):
    db = get_db()
    db.execute("DELETE FROM actividades WHERE id = ?", (act_id,))
    db.commit()
    flash("Actividad eliminada.")
    return redirect(url_for("actividades"))


def es_fortificada(tipo):
    return "fortific" in (tipo or "").lower()


def es_formula_especial(tipo):
    return "especial" in (tipo or "").lower()


def volver_preparaciones(prep_id=None, ancla=None, **extra):
    """Vuelve a la pantalla de preparaciones conservando los filtros y la consulta que estaban abiertos."""
    destino = request.form.get("volver") or ""
    if not destino.startswith("/preparaciones"):
        destino = url_for("preparaciones")
    destino = re.sub(r"[?&](hecho|abrir|alta|nueva|cambiar)=[^&#]*", "", destino.split("#")[0])
    if "?" not in destino and "&" in destino:
        destino = destino.replace("&", "?", 1)
    if extra:
        destino += ("&" if "?" in destino else "?") + "&".join(f"{k}={v}" for k, v in extra.items())
    return redirect(destino + "#" + (ancla or (f"prep-{prep_id}" if prep_id else "consulta")))


@app.route("/preparaciones", methods=["GET", "POST"])
def preparaciones():
    db = get_db()
    if request.method == "POST":
        f = request.form
        texto = lambda k: (f.get(k) or "").strip()
        errores = []
        try:
            fecha = datetime.strptime(texto("fecha"), "%Y-%m-%d").strftime("%Y-%m-%d")
            hora = datetime.strptime(texto("hora_entrega"), "%H:%M").strftime("%H:%M")
        except ValueError:
            errores.append("Indique la fecha y la hora de entrega.")
        try:
            primera = datetime.strptime(texto("hora_primera_dosis") or texto("hora_entrega"), "%H:%M").strftime("%H:%M")
        except ValueError:
            errores.append("Indique la hora de la primera dosis.")
        tipo = texto("tipo_otro") or texto("tipo_preparacion")
        if not tipo:
            errores.append("Falta el tipo de preparación.")
        for campo, etiqueta in (("bebe_nombre", "el nombre del bebé"), ("bebe_apellido", "el apellido del bebé"),
                                ("indicado_por", "quién indicó la preparación")):
            if not texto(campo):
                errores.append(f"Falta {etiqueta}.")
        try:
            ml_dosis = float(texto("dosis_ml").replace(",", "."))
            if not 0 < ml_dosis <= 500:
                raise ValueError
        except ValueError:
            errores.append("La dosis por vez debe ser un número de mililitros (mayor que 0).")
        cada = texto("frecuencia_horas")
        if not cada.isdigit() or not 1 <= int(cada) <= 24:
            errores.append("La frecuencia debe ser cada 1 a 24 horas.")
        cantidad = texto("cantidad_dosis")
        if not cantidad.isdigit() or not 1 <= int(cantidad) <= 48:
            errores.append("La cantidad de dosis debe ser un número entero entre 1 y 48.")
        fortificada = es_fortificada(tipo)
        if fortificada and not texto("fortificador"):
            errores.append("Indique el fortificador usado en la leche fortificada.")
        especial = es_formula_especial(tipo)
        if especial and not texto("formula_especial"):
            errores.append("Indique cuál es la leche de fórmula especial.")
        # Segundo preparado en la misma toma (ej.: leche materna + leche de fórmula).
        tipo2 = ml2 = forma_dos = None
        if texto("segundo"):
            tipo2 = texto("tipo_preparacion2")
            forma_dos = texto("forma_dos") if texto("forma_dos") in dosis.FORMAS_DOS else "separado"
            if not tipo2:
                errores.append("Elija el segundo preparado.")
            elif tipo2.lower() == tipo.lower():
                errores.append("El segundo preparado tiene que ser distinto del primero.")
            try:
                ml2 = float(texto("dosis_ml2").replace(",", "."))
                if not 0 < ml2 <= 500:
                    raise ValueError
            except ValueError:
                errores.append("La dosis del segundo preparado debe ser un número de mililitros (mayor que 0).")
        # Otra indicación para el mismo paciente, con su propia dosis y horarios (pedido 30/12).
        ind2 = None
        if texto("ind2") and not texto("reformula"):
            tipo_i2 = texto("tipo_otro_i2") or texto("tipo_i2")
            ind2 = {"tipo": tipo_i2, "obs": texto("obs_i2")}
            if not tipo_i2:
                errores.append("Elija la preparación de la indicación 2.")
            try:
                ind2["ml"] = float(texto("dosis_ml_i2").replace(",", "."))
                if not 0 < ind2["ml"] <= 500:
                    raise ValueError
            except ValueError:
                errores.append("La dosis de la indicación 2 debe ser un número de mililitros (mayor que 0).")
            cada2, cant2 = texto("frecuencia_i2"), texto("cantidad_i2")
            if not cada2.isdigit() or not 1 <= int(cada2) <= 24:
                errores.append("La frecuencia de la indicación 2 debe ser cada 1 a 24 horas.")
            else:
                ind2["cada"] = int(cada2)
            if not cant2.isdigit() or not 1 <= int(cant2) <= 48:
                errores.append("La cantidad de dosis de la indicación 2 debe ser un número entero entre 1 y 48.")
            else:
                ind2["cant"] = int(cant2)
            try:
                ind2["primera"] = datetime.strptime(texto("primera_i2") or texto("hora_primera_dosis"), "%H:%M").strftime("%H:%M")
            except ValueError:
                errores.append("Indique la hora de la primera dosis de la indicación 2.")
            if es_fortificada(tipo_i2) or es_formula_especial(tipo_i2):
                errores.append("La leche fortificada o la fórmula especial cárguela como indicación principal (pide más datos).")
        servicio = texto("servicio")
        if servicio not in SERVICIOS:
            errores.append("Indique si el bebé está internado en maternidad, neonatología o pediatría.")
        extra, errores_extra = leer_agentes_extra(db, f)
        errores += errores_extra
        if errores:
            for e in errores:
                flash(e, "error")
            return redirect(url_for("preparaciones", nueva=1) + "#nueva")
        cur = db.execute(
            "INSERT INTO preparaciones (fecha, hora_entrega, tipo_preparacion, dosis_ml, frecuencia, cantidad_dosis, "
            "bebe_nombre, bebe_apellido, servicio, observaciones, fortificador, concentracion, usuario_id, "
            "agente2_id, agente3_id, indicado_por, hora_primera_dosis, frecuencia_horas, "
            "formula_especial, especial_concentracion, especial_detalle, tipo_preparacion2, dosis_ml2, forma_dos) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            # dosis_ml es el total de la toma: con dos preparados, la suma de los dos.
            (fecha, hora, tipo, ml_dosis + (ml2 or 0), f"Cada {int(cada)} horas", int(cantidad),
             texto("bebe_nombre"), texto("bebe_apellido"), servicio, texto("observaciones"),
             texto("fortificador") if fortificada else None, texto("concentracion") if fortificada else None,
             usuario_id_actual(), *extra, texto("indicado_por"), primera, int(cada),
             *((texto("formula_especial"), texto("especial_concentracion"), texto("especial_detalle")) if especial else (None, None, None)),
             tipo2, ml2, forma_dos),
        )
        nueva = cur.lastrowid
        if ind2:
            db.execute(
                "INSERT INTO preparaciones (fecha, hora_entrega, tipo_preparacion, dosis_ml, frecuencia, cantidad_dosis, "
                "bebe_nombre, bebe_apellido, servicio, observaciones, usuario_id, agente2_id, agente3_id, indicado_por, "
                "hora_primera_dosis, frecuencia_horas) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (fecha, hora, ind2["tipo"], ind2["ml"], f"Cada {ind2['cada']} horas", ind2["cant"], texto("bebe_nombre"),
                 texto("bebe_apellido"), servicio, ind2["obs"], usuario_id_actual(), *extra, texto("indicado_por"),
                 ind2["primera"], ind2["cada"]))
        anterior = texto("reformula")
        if anterior.isdigit():
            # Nueva indicación para el mismo bebé: la preparación anterior queda cerrada con las dosis que ya se usaron.
            usadas = db.execute("SELECT COALESCE(MAX(numero), 0) FROM entregas_dosis WHERE preparacion_id = ?",
                                (int(anterior),)).fetchone()[0]
            db.execute("UPDATE preparaciones SET reemplazada_por = ?, cantidad_dosis = ? WHERE id = ? AND reemplazada_por IS NULL",
                       (nueva, max(usadas, 1), int(anterior)))
        db.commit()
        flash("Nueva indicación registrada." if anterior.isdigit() else
              f"Se registraron 2 indicaciones para {texto('bebe_nombre')}, cada una con su dosis y sus horarios." if ind2 else
              "Preparación registrada con sus horarios.")
        return redirect(url_for("preparaciones") + f"#prep-{nueva}")

    ahora = datetime.now().replace(second=0, microsecond=0)
    filtro = request.args.get("servicio") or ""
    # Preparaciones en curso: de los últimos 2 días y que no fueron reemplazadas por una nueva indicación.
    desde = (date.today() - timedelta(days=2)).isoformat()
    lista = db.execute(
        "SELECT p.*, u.nombre AS cargo_nombre FROM preparaciones p LEFT JOIN usuarios u ON u.id = p.usuario_id "
        "WHERE p.fecha >= ? AND p.reemplazada_por IS NULL AND p.frecuencia_horas IS NOT NULL AND p.alta_fecha_hora IS NULL AND p.eliminada IS NULL ORDER BY p.fecha DESC, p.hora_entrega DESC, p.id DESC",
        (desde,)).fetchall()
    eventos = dosis.eventos_por_toma(db, [p["id"] for p in lista])
    ajustes = dosis.ajustes(db, [p["id"] for p in lista])
    tarjetas = [dosis.armar_tarjeta(p, eventos, ahora, ajustes) for p in lista]
    fracciones = fraccion.por_preparaciones(db, [p["id"] for p in lista])
    # Indicaciones activas por paciente: si hay más de una, cada tarjeta muestra "Indicación 1 de 2".
    por_bebe = {}
    for p in sorted(lista, key=lambda x: x["id"]):
        por_bebe.setdefault((p["bebe_nombre"].strip().lower(), p["bebe_apellido"].strip().lower()), []).append(p["id"])
    orden_ind = {i: (n + 1, len(ids)) for ids in por_bebe.values() if len(ids) > 1 for n, i in enumerate(ids)}
    if orden_ind:
        # Las indicaciones del mismo paciente van juntas y en orden (1 de 2, 2 de 2).
        grupo = {i: ids for ids in por_bebe.values() if len(ids) > 1 for i in ids}
        por_id, salida, puestos = {t["p"]["id"]: t for t in tarjetas}, [], set()
        for t in tarjetas:
            pid = t["p"]["id"]
            if pid in puestos:
                continue
            for i in grupo.get(pid, [pid]):
                if i in por_id and i not in puestos:
                    salida.append(por_id[i]); puestos.add(i)
        tarjetas = salida
    # Se ocultan las que vencieron hace más de un día y ya no tienen nada pendiente.
    tarjetas = [t for t in tarjetas if not (t["vencida"] and ahora - t["vence"] > timedelta(days=1) and not t["sin_usar"])]
    todas = tarjetas
    cuenta_filtro = {"": len(tarjetas)}
    for k in SERVICIOS:
        cuenta_filtro[k] = sum(1 for t in tarjetas if t["p"]["servicio"] == k)
    if filtro in SERVICIOS:
        tarjetas = [t for t in tarjetas if t["p"]["servicio"] == filtro]
    elif filtro == "mamaderas":
        tarjetas = [t for t in tarjetas if t["envase"] == "Mamadera"]
    elif filtro == "jeringas":
        tarjetas = [t for t in tarjetas if t["envase"] == "Jeringa"]
    elif filtro == "vencidos":
        tarjetas = [t for t in tarjetas if t["vencida"] or t["descartadas"]]
    hoy = date.today().isoformat()
    resumen = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(cantidad_dosis), 0), COALESCE(SUM(dosis_ml * cantidad_dosis + " + dosis.extra_ml_sql("preparaciones") + "), 0) "
        "FROM preparaciones WHERE fecha = ? AND reemplazada_por IS NULL AND eliminada IS NULL", (hoy,)).fetchone()
    hoy_ev = db.execute(
        "SELECT e.estado, COUNT(*), COALESCE(SUM(COALESCE(e.ml, " + dosis.ML_ENTREGADO_SQL + ")), 0) FROM entregas_dosis e "
        "JOIN preparaciones p ON p.id = e.preparacion_id WHERE e.fecha_hora >= ? GROUP BY e.estado",
        (f"{hoy} 00:00",)).fetchall()
    hoy_ev = {fila[0]: (fila[1], fila[2]) for fila in hoy_ev}
    a_resolver = sum(1 for t in tarjetas for x in t["tomas"] if x["clase"] in ("atr", "vpend"))

    # Consulta de entregas por paciente y por fecha.
    c = request.args
    c_desde = c.get("desde") or hoy
    c_hasta = c.get("hasta") or hoy
    try:
        date.fromisoformat(c_desde), date.fromisoformat(c_hasta)
    except ValueError:
        c_desde = c_hasta = hoy
    c_modo = "hora" if c.get("modo") == "hora" else "paciente"
    filas = dosis.consulta_entregas(db, c_desde, c_hasta, c.get("c_servicio") or "", c.get("estado") or "", c.get("paciente") or "")
    pacientes = [f[0] for f in db.execute(
        "SELECT DISTINCT p.bebe_nombre || ' ' || p.bebe_apellido FROM entregas_dosis e JOIN preparaciones p "
        "ON p.id = e.preparacion_id ORDER BY 1").fetchall()]
    rapidos = [("Hoy", hoy, hoy), ("Ayer", (date.today() - timedelta(days=1)).isoformat(), (date.today() - timedelta(days=1)).isoformat()),
               ("Últimos 7 días", (date.today() - timedelta(days=6)).isoformat(), hoy)]
    # Tarjeta de entrega: las dosis recién entregadas (una o varias del mismo horario).
    hecho_ids = [int(x) for x in (request.args.get("hecho") or "").split(",") if x.isdigit()][:30]
    hecho = []
    if hecho_ids:
        hecho = db.execute("SELECT e.*, p.bebe_nombre, p.bebe_apellido, p.tipo_preparacion, p.dosis_ml, p.tipo_preparacion2, "
                           "(SELECT d.tipo FROM dosis_ajustes d WHERE d.preparacion_id = e.preparacion_id AND d.numero = e.numero) AS tipo_propio, "
                           "p.dosis_ml2, p.forma_dos, " + dosis.NOMBRES_AGENTES + " FROM entregas_dosis e "
                           "JOIN preparaciones p ON p.id = e.preparacion_id " + dosis.JOIN_AGENTES +
                           f" WHERE e.id IN ({', '.join('?' * len(hecho_ids))})", hecho_ids).fetchall()
        orden = {i: n for n, i in enumerate(hecho_ids)}
        hecho = sorted(hecho, key=lambda e: orden.get(e["id"], 99))
    coincidentes = []
    if hecho:
        # Otros pacientes con una dosis pendiente a la misma hora (±30 min): se ofrecen ya marcados.
        primero = hecho[0]
        ref = next((x["prog"] for t in todas if t["p"]["id"] == primero["preparacion_id"]
                    for x in t["tomas"] if x["numero"] == primero["numero"]), None)
        ya = {e["preparacion_id"] for e in hecho}
        if ref is not None:
            for t in todas:
                if t["p"]["id"] in ya or t["vencida"]:
                    continue
                for x in t["tomas"]:
                    if x["clase"] in ("pend", "prox", "atr") and abs(x["prog"] - ref) <= dosis.VENTANA_JUNTAS:
                        coincidentes.append((t, x))
    altas = db.execute(
        "SELECT p.*, u.nombre AS alta_nombre, (SELECT COUNT(*) FROM entregas_dosis e WHERE e.preparacion_id = p.id "
        "AND e.estado = 'entregada') AS entregadas FROM preparaciones p LEFT JOIN usuarios u ON u.id = p.alta_usuario_id "
        "WHERE p.alta_fecha_hora >= ? AND p.eliminada IS NULL ORDER BY p.alta_fecha_hora DESC",
        ((date.today() - timedelta(days=2)).isoformat(),)).fetchall()
    reformula = request.args.get("reformular", type=int)
    reformula = db.execute("SELECT * FROM preparaciones WHERE id = ?", (reformula,)).fetchone() if reformula else None
    return render_template(
        "preparaciones.html", tarjetas=tarjetas, filtro=filtro, cuenta_filtro=cuenta_filtro, ahora=ahora,
        resumen={"cantidad": resumen[0], "dosis": resumen[1], "ml": resumen[2],
                 "entregadas": sum(v[0] for v in hoy_ev.values()), "ml_entregados": sum(v[1] for k, v in hoy_ev.items() if k == "entregada"),
                 "devueltas": hoy_ev.get("devuelta", (0, 0))[0] + hoy_ev.get("vencida", (0, 0))[0],
                 "ml_descartados": hoy_ev.get("devuelta", (0, 0))[1] + hoy_ev.get("vencida", (0, 0))[1],
                 "a_resolver": a_resolver},
        sug_fortificador=SUGERENCIAS_FORTIFICADOR, sug_concentracion=SUGERENCIAS_CONCENTRACION, tipos_rapidos=TIPOS_RAPIDOS, sug_especial=SUGERENCIAS_ESPECIAL,
        sug_indicado=[f[0] for f in db.execute(
            "SELECT indicado_por FROM preparaciones WHERE indicado_por IS NOT NULL AND indicado_por != '' "
            "GROUP BY indicado_por ORDER BY MAX(id) DESC LIMIT 20").fetchall()],
        bebes=db.execute("SELECT DISTINCT nombre, apellido_materno FROM bebes ORDER BY apellido_materno, nombre").fetchall(),
        hoy=hoy, hora_ahora=ahora.strftime("%H:%M"), equipo=equipo_dosis(db), quienes=dosis.quienes, abrir=request.args.get("abrir") or "", hecho=hecho, reformula=reformula,
        coincidentes=coincidentes, altas=altas, alta_abierta=request.args.get("alta", type=int),
        cambiar_abierta=request.args.get("cambiar", type=int),
        nueva_abierta=bool(request.args.get("nueva") or reformula), companeros=db.execute(
            "SELECT id, nombre FROM usuarios WHERE activo = 1 AND rol != 'consulta' AND id != ? ORDER BY nombre",
            (usuario_id_actual() or 0,)).fetchall(),
        motivos=dosis.MOTIVOS, consulta={
            "desde": c_desde, "hasta": c_hasta, "servicio": c.get("c_servicio") or "", "estado": c.get("estado") or "",
            "paciente": c.get("paciente") or "", "modo": c_modo, "filas": filas, "pacientes": pacientes, "rapidos": rapidos,
            "grupos": dosis.agrupar_por_paciente(filas) if c_modo == "paciente" else None,
            "ml": sum(f["ml"] for f in filas),
            "devueltas": sum(1 for f in filas if f["e"]["estado"] == "devuelta"),
            "ml_devueltos": sum((f["e"]["ml"] or f["ml"]) for f in filas if f["e"]["estado"] == "devuelta"),
            "bebes": len({f["bebe"] for f in filas}),
            "fracciones": fraccion.por_preparaciones(db, {f["e"]["preparacion_id"] for f in filas}),
        },
        JERINGA_HASTA=dosis.JERINGA_HASTA, FORMAS_DOS=dosis.FORMAS_DOS, tipo_texto=dosis.tipo_texto,
        fracciones=fracciones, de_dosis=fraccion.de_dosis, texto_fraccion=fraccion.texto,
        lotes_sugeridos=fraccion.lotes_sugeridos(db), orden_ind=orden_ind,
    )


@app.route("/preparaciones/<int:prep_id>/dosis/<int:numero>", methods=["POST"])
def registrar_dosis(prep_id, numero):
    """Un clic en un horario: entrega la dosis. También marca devuelta, vencida o quita el registro."""
    db = get_db()
    p = db.execute("SELECT * FROM preparaciones WHERE id = ?", (prep_id,)).fetchone()
    if p is None or not 1 <= numero <= p["cantidad_dosis"]:
        abort(404)
    accion = request.form.get("accion") or "entregar"
    ahora = datetime.now()
    hora_txt = (request.form.get("hora") or "").strip()
    fecha_txt = (request.form.get("fecha") or "").strip()
    momento = ahora
    if hora_txt and fecha_txt:
        try:
            momento = datetime.strptime(f"{fecha_txt} {hora_txt}", "%Y-%m-%d %H:%M")
        except ValueError:
            fecha_txt = ""
    if hora_txt and not fecha_txt:
        try:
            # La hora escrita se toma del día más cercano al horario de la dosis.
            momento = dosis.dia_mas_cercano(hora_txt, dosis.hora_programada(p, numero, dosis.ajustes(db, [prep_id])))
        except ValueError:
            pass
    ultimo = dosis.estado_actual(db, prep_id, numero)
    propio = dosis.ml_propio(db, prep_id, numero)
    marca = momento.strftime(dosis.FMT)
    hecho = None
    if accion == "entregar":
        # Quienes entregan junto con quien carga: los del editor ("Otras opciones") o el equipo elegido para los clics.
        if request.form.get("agentes_cantidad"):
            extra, errores = leer_agentes_extra(db, request.form)
            if errores:
                for e in errores:
                    flash(e, "error")
                return volver_preparaciones(prep_id, abrir=f"{prep_id}-{numero}")
        else:
            extra = [i for i, _ in equipo_dosis(db)]
            extra += [None] * (len(AGENTES_EXTRA) - len(extra))
        libre = ultimo is not None and ultimo["estado"] == "entregada" and \
            ahora - (dosis.a_fecha_hora(ultimo["fecha_hora"]) or ahora) >= dosis.LIBERA
        if ultimo is not None and not libre and not hora_txt:
            return volver_preparaciones(prep_id, abrir=f"{prep_id}-{numero}")
        if ultimo is not None and not libre:
            db.execute("UPDATE entregas_dosis SET estado = 'entregada', fecha_hora = ?, devuelta_hora = NULL, motivo = NULL, "
                       "ml = ?, sin_entregar = NULL, usuario_id = ?, agente2_id = ?, agente3_id = ? WHERE id = ?",
                       (marca, propio, usuario_id_actual(), *extra, ultimo["id"]))
            hecho = ultimo["id"]
        else:
            if dosis.momento_entrega(p) + dosis.VIDA <= ahora:
                flash("Esta preparación ya venció (pasaron 24 h). Cargue una nueva indicación.", "error")
                return redirect(url_for("preparaciones", reformular=prep_id) + "#nueva")
            hecho = db.execute("INSERT INTO entregas_dosis (preparacion_id, numero, fecha_hora, estado, ml, usuario_id, agente2_id, agente3_id) "
                               "VALUES (?, ?, ?, 'entregada', ?, ?, ?, ?)", (prep_id, numero, marca, propio, usuario_id_actual(), *extra)).lastrowid
    elif accion in ("devolver", "vencer"):
        estado = "devuelta" if accion == "devolver" else "vencida"
        if ultimo is not None and ultimo["estado"] == "entregada":
            ml_dev = ultimo["ml"] if ultimo["ml"] is not None else dosis.ml_entregado({**dict(p), "sin_entregar": ultimo["sin_entregar"]})
            db.execute("UPDATE entregas_dosis SET estado = ?, devuelta_hora = ?, ml = ? WHERE id = ?",
                       (estado, ahora.strftime(dosis.FMT), ml_dev, ultimo["id"]))
        elif ultimo is not None:
            db.execute("UPDATE entregas_dosis SET estado = ?, ml = ? WHERE id = ?", (estado, propio or p["dosis_ml"], ultimo["id"]))
        else:
            db.execute("INSERT INTO entregas_dosis (preparacion_id, numero, fecha_hora, estado, devuelta_hora, ml, usuario_id) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (prep_id, numero, marca, estado, ahora.strftime(dosis.FMT), propio or p["dosis_ml"], usuario_id_actual()))
        flash(f"Dosis {numero} de {p['bebe_nombre']} marcada como {estado}.")
    elif accion == "quitar" and ultimo is not None:
        db.execute("DELETE FROM entregas_dosis WHERE id = ?", (ultimo["id"],))
        flash("Registro quitado.")
    db.commit()
    return volver_preparaciones(prep_id, **({"hecho": hecho} if hecho else {}))


@app.route("/preparaciones/equipo", methods=["POST"])
def equipo_entregas():
    """Elige con quién entrega las dosis: cada clic en un horario cuenta para todos (hasta 3 agentes)."""
    db = get_db()
    f = request.form
    if "agentes_cantidad" in f:
        extra, errores = leer_agentes_extra(db, f)
        if errores:
            for e in errores:
                flash(e, "error")
            return volver_preparaciones(None, ancla="equipo")
        session["equipo_dosis"] = [i for i in extra if i]
    else:
        # Botones de la tarjeta de entrega: se suma o se quita a un compañero (hasta 2 además de quien carga).
        actual = [i for i, _ in equipo_dosis(db)]
        uid = f.get("agente", type=int)
        if uid:
            actual = [i for i in actual if i != uid] if uid in actual else (actual + [uid])[-len(AGENTES_EXTRA):]
        session["equipo_dosis"] = actual
    equipo = [i for i, _ in equipo_dosis(db)]
    # Las dosis recién entregadas pasan a contar para el equipo elegido.
    aplicar = [int(x) for x in (f.get("aplicar") or "").split(",") if x.isdigit()][:30]
    if aplicar:
        cols = equipo + [None] * (len(AGENTES_EXTRA) - len(equipo))
        db.execute(f"UPDATE entregas_dosis SET agente2_id = ?, agente3_id = ? WHERE estado = 'entregada' AND usuario_id = ? "
                   f"AND id IN ({', '.join('?' * len(aplicar))})", (*cols, usuario_id_actual(), *aplicar))
        db.commit()
        return volver_preparaciones(None, ancla="entrega", hecho=",".join(map(str, aplicar)))
    nombres = [n for _, n in equipo_dosis(db)]
    flash(f"Las dosis que entregue cuentan también para {' y '.join(nombres)}." if nombres
          else "Las dosis que entregue cuentan solo para mí.")
    return volver_preparaciones(None, ancla="equipo")


def _entregar_si_corresponde(db, prep_id, numero, extra, ahora):
    """Entrega una dosis pendiente (o libre de nuevo) de una preparación vigente. Devuelve el id o None."""
    p = db.execute("SELECT * FROM preparaciones WHERE id = ? AND alta_fecha_hora IS NULL", (prep_id,)).fetchone()
    if p is None or not 1 <= numero <= p["cantidad_dosis"] or dosis.momento_entrega(p) + dosis.VIDA <= ahora:
        return None
    ultimo = dosis.estado_actual(db, prep_id, numero)
    if ultimo is not None and not (ultimo["estado"] == "entregada" and
                                   ahora - (dosis.a_fecha_hora(ultimo["fecha_hora"]) or ahora) >= dosis.LIBERA):
        return None
    return db.execute("INSERT INTO entregas_dosis (preparacion_id, numero, fecha_hora, estado, ml, usuario_id, agente2_id, agente3_id) "
                      "VALUES (?, ?, ?, 'entregada', ?, ?, ?, ?)",
                      (prep_id, numero, ahora.strftime(dosis.FMT), dosis.ml_propio(db, prep_id, numero), usuario_id_actual(), *extra)).lastrowid


@app.route("/preparaciones/entregar-tambien", methods=["POST"])
def entregar_tambien():
    """Desde la tarjeta de entrega: entrega juntas las dosis de otros pacientes con el mismo horario."""
    db = get_db()
    hechos = [x for x in (request.form.get("hecho") or "").split(",") if x.isdigit()]
    extra = [i for i, _ in equipo_dosis(db)]
    extra += [None] * (len(AGENTES_EXTRA) - len(extra))
    ahora = datetime.now()
    for clave in request.form.getlist("toma")[:30]:
        prep_id, _, numero = clave.partition("-")
        if prep_id.isdigit() and numero.isdigit():
            nuevo = _entregar_si_corresponde(db, int(prep_id), int(numero), extra, ahora)
            if nuevo:
                hechos.append(str(nuevo))
    db.commit()
    return volver_preparaciones(None, ancla="entrega", hecho=",".join(hechos))


@app.route("/entregas/deshacer", methods=["POST"])
def deshacer_entregas():
    """Deshace todas las entregas de la tarjeta de entrega (solo las que cargó quien está conectado)."""
    db = get_db()
    ids = [int(x) for x in (request.form.get("ids") or "").split(",") if x.isdigit()][:30]
    if ids:
        n = db.execute(f"DELETE FROM entregas_dosis WHERE estado = 'entregada' AND usuario_id = ? "
                       f"AND id IN ({', '.join('?' * len(ids))})", (usuario_id_actual(), *ids)).rowcount
        db.commit()
        flash(f"Se deshicieron {n} entregas." if n != 1 else "Entrega deshecha.")
    return volver_preparaciones(None, ancla="prescripciones")


@app.route("/preparaciones/<int:prep_id>/alta", methods=["POST"])
def alta_preparacion(prep_id):
    """Alta del bebé: cierra la prescripción con fecha y hora. Las dosis sin entregar no cuentan como vencidas."""
    db = get_db()
    p = db.execute("SELECT * FROM preparaciones WHERE id = ?", (prep_id,)).fetchone()
    if p is None:
        abort(404)
    try:
        momento = datetime.strptime(f"{request.form.get('fecha')} {request.form.get('hora')}", "%Y-%m-%d %H:%M")
    except ValueError:
        flash("Indique la fecha y la hora del alta.", "error")
        return volver_preparaciones(prep_id, alta=prep_id)
    db.execute("UPDATE preparaciones SET alta_fecha_hora = ?, alta_usuario_id = ? WHERE id = ?",
               (momento.strftime(dosis.FMT), usuario_id_actual(), prep_id))
    db.commit()
    flash(f"Alta de {p['bebe_nombre']} {p['bebe_apellido']} registrada el {momento.strftime('%d/%m a las %H:%M')}.")
    return volver_preparaciones(None, ancla="altas")


@app.route("/preparaciones/<int:prep_id>/deshacer-alta", methods=["POST"])
def deshacer_alta(prep_id):
    db = get_db()
    db.execute("UPDATE preparaciones SET alta_fecha_hora = NULL, alta_usuario_id = NULL WHERE id = ?", (prep_id,))
    db.commit()
    flash("Se deshizo el alta: la prescripción vuelve a la lista.")
    return volver_preparaciones(prep_id)


@app.route("/preparaciones/<int:prep_id>/vencer", methods=["POST"])
def vencer_restantes(prep_id):
    """Marca como vencidas todas las dosis que quedaron sin usar en una preparación vencida."""
    db = get_db()
    p = db.execute("SELECT * FROM preparaciones WHERE id = ?", (prep_id,)).fetchone()
    if p is None:
        abort(404)
    ahora = datetime.now()
    tarjeta = dosis.armar_tarjeta(p, dosis.eventos_por_toma(db, [prep_id]), ahora, dosis.ajustes(db, [prep_id]))
    n, total = 0, 0
    for t in tarjeta["tomas"]:
        if t["clase"] in ("vpend", "fuera"):
            ml = t["ml_propio"] or p["dosis_ml"]
            db.execute("INSERT INTO entregas_dosis (preparacion_id, numero, fecha_hora, estado, devuelta_hora, ml, usuario_id) "
                       "VALUES (?, ?, ?, 'vencida', ?, ?, ?)",
                       (prep_id, t["numero"], ahora.strftime(dosis.FMT), ahora.strftime(dosis.FMT), ml, usuario_id_actual()))
            n, total = n + 1, total + ml
    db.commit()
    flash(f"{n} dosis registradas como vencidas ({formato_ml(total)}).")
    return volver_preparaciones(prep_id)


@app.route("/preparaciones/<int:prep_id>/agregar-dosis", methods=["POST"])
def agregar_dosis(prep_id):
    """Agrega una dosis al final. Puede llevar otro volumen que la indicación (pedido 31/12)."""
    db = get_db()
    p = db.execute("SELECT * FROM preparaciones WHERE id = ?", (prep_id,)).fetchone()
    if p is None:
        abort(404)
    if p["cantidad_dosis"] >= 48:
        flash("Una indicación puede tener hasta 48 dosis.", "error")
        return volver_preparaciones(prep_id)
    ml = None
    texto_ml = (request.form.get("ml") or "").strip().replace(",", ".")
    if texto_ml:
        try:
            ml = round(float(texto_ml), 3)
            if not 0 < ml <= 500:
                raise ValueError
        except ValueError:
            flash("Los ml de la dosis agregada deben ser un número mayor que 0 (hasta 500).", "error")
            return volver_preparaciones(prep_id)
    hora = None
    texto_hora = (request.form.get("fecha_hora") or "").strip()
    if texto_hora:
        try:
            hora = datetime.strptime(texto_hora[:16], "%Y-%m-%dT%H:%M")
        except ValueError:
            flash("La fecha y hora de la dosis agregada no es válida.", "error")
            return volver_preparaciones(prep_id)
    tipo = (request.form.get("tipo") or "").strip()[:80]
    tipo = None if not tipo or tipo.lower() == dosis.tipo_texto(p).lower() else tipo
    if request.form.get("entregada") and (hora or datetime.now()) > datetime.now() + timedelta(minutes=5):
        flash("Para marcarla como ya entregada, la fecha y hora no pueden ser posteriores a ahora.", "error")
        return volver_preparaciones(prep_id)
    numero = p["cantidad_dosis"] + 1
    db.execute("UPDATE preparaciones SET cantidad_dosis = ? WHERE id = ? AND cantidad_dosis = ?", (numero, prep_id, numero - 1))
    db.execute("DELETE FROM dosis_ajustes WHERE preparacion_id = ? AND numero = ?", (prep_id, numero))
    if ml is not None and abs(ml - p["dosis_ml"]) < 1e-9:
        ml = None
    if hora is not None and hora == dosis.hora_programada(p, numero):
        hora = None
    if ml is not None or hora is not None or tipo is not None:
        dosis.guardar_ajuste(db, prep_id, numero, ml=ml, hora=hora, tipo=tipo)
        detalle = [f"de {tipo}"] if tipo else []
        if ml is not None:
            detalle.append(f"con {formato_ml(ml)}")
        if hora is not None:
            detalle.append(f"para el {hora:%d/%m} a las {hora:%H:%M}")
        flash(f"Se agregó la dosis {numero} {' '.join(detalle)}.")
    hecho = None
    if request.form.get("entregada"):
        # "Ya entregada": la dosis agregada queda registrada como entregada en la fecha y hora elegidas (pedido 31/12).
        momento = hora or dosis.hora_programada(p, numero)
        extra = [i for i, _ in equipo_dosis(db)]
        extra += [None] * (len(AGENTES_EXTRA) - len(extra))
        hecho = db.execute("INSERT INTO entregas_dosis (preparacion_id, numero, fecha_hora, estado, ml, usuario_id, agente2_id, agente3_id) "
                           "VALUES (?, ?, ?, 'entregada', ?, ?, ?, ?)",
                           (prep_id, numero, momento.strftime(dosis.FMT), ml, usuario_id_actual(), *extra[:2])).lastrowid
        flash(f"Dosis {numero} registrada como entregada el {momento:%d/%m} a las {momento:%H:%M}.")
    db.commit()
    return volver_preparaciones(prep_id, **({"hecho": hecho} if hecho else {}))


@app.route("/preparaciones/<int:prep_id>/cantidades", methods=["POST"])
def modificar_cantidades(prep_id):
    """Modifica la cantidad de dosis, los ml por toma y el horario o los ml de cada dosis (pedido 31/12).
    Las entregas ya registradas conservan los ml con que se entregaron."""
    db = get_db()
    p = db.execute("SELECT * FROM preparaciones WHERE id = ? AND eliminada IS NULL", (prep_id,)).fetchone()
    if p is None:
        abort(404)
    f = request.form
    errores = []
    cantidad = (f.get("cantidad_dosis") or "").strip()
    registradas = {fila[0] for fila in db.execute("SELECT DISTINCT numero FROM entregas_dosis WHERE preparacion_id = ?", (prep_id,))}
    # No se puede bajar de la última dosis que ya tiene algo registrado (entrega, devolución o leche cargada).
    minimo = max(max(registradas, default=0),
                 db.execute("SELECT COALESCE(MAX(numero), 0) FROM fracciones_dosis WHERE preparacion_id = ?", (prep_id,)).fetchone()[0], 1)
    if not cantidad.isdigit() or not 1 <= int(cantidad) <= 48:
        errores.append("La cantidad de dosis debe ser un número entero entre 1 y 48.")
    elif int(cantidad) < minimo:
        errores.append(f"La dosis {minimo} ya tiene un registro: la cantidad no puede ser menor que {minimo}. "
                       "Si hay que dejar de dar, use «Alta» o «Reformular indicación».")

    def leer_ml(campo, nombre, vacio=False):
        texto_ml = (f.get(campo) or "").strip().replace(",", ".")
        if vacio and not texto_ml:
            return None
        try:
            v = float(texto_ml)
            if not 0 < v <= 500:
                raise ValueError
            return round(v, 3)
        except ValueError:
            errores.append(f"{nombre} debe ser un número de mililitros mayor que 0 (hasta 500).")
            return None

    comp = dosis.componentes(p)
    if comp:
        ml1 = leer_ml("dosis_ml1", f"Los ml de {comp[0][0]}")
        ml2 = leer_ml("dosis_ml2", f"Los ml de {comp[1][0]}")
        total = (ml1 or 0) + (ml2 or 0)
    else:
        ml2 = None
        total = leer_ml("dosis_ml", "La dosis por toma")
    # Horario y ml de cada dosis que todavía no tiene registro.
    pedidos = {}
    for n in range(1, p["cantidad_dosis"] + 1):
        if n in registradas or f"hora_{n}" not in f:
            continue
        hora_txt = (f.get(f"hora_{n}") or "").strip()
        try:
            # Fecha y hora completas (AAAA-MM-DDTHH:MM) o solo la hora (HH:MM, del día más cercano).
            hora_n = (datetime.strptime(hora_txt[:16], "%Y-%m-%dT%H:%M") if "T" in hora_txt
                      else datetime.strptime(hora_txt, "%H:%M").strftime("%H:%M")) if hora_txt else None
        except ValueError:
            errores.append(f"La hora de la dosis {n} no es válida.")
            hora_n = None
        pedidos[n] = (hora_n, leer_ml(f"ml_{n}", f"Los ml de la dosis {n}", vacio=True))
    if errores:
        for e in errores:
            flash(e, "error")
        return volver_preparaciones(prep_id, cambiar=prep_id)
    cantidad = int(cantidad)
    cambio_ml = abs(total - p["dosis_ml"]) > 1e-9 or bool(comp and abs(ml2 - comp[1][1]) > 1e-9)
    partes = []
    if cambio_ml:
        # Las entregas ya hechas guardan los ml con la dosis anterior, para que estadísticas y consultas no cambien.
        for e in db.execute("SELECT * FROM entregas_dosis WHERE preparacion_id = ? AND ml IS NULL", (prep_id,)).fetchall():
            db.execute("UPDATE entregas_dosis SET ml = ? WHERE id = ?",
                       (dosis.ml_segun_indicacion({**dict(p), "sin_entregar": e["sin_entregar"]}), e["id"]))
        n_ = lambda v: f"{v:g}".replace(".", ",")
        antes = f"{n_(comp[0][1])} + {n_(comp[1][1])}" if comp else n_(p["dosis_ml"])
        ahora_txt = f"{n_(total - ml2)} + {n_(ml2)}" if comp else n_(total)
        partes.append(f"dosis {antes} → {ahora_txt} ml")
    if cantidad != p["cantidad_dosis"]:
        partes.append(f"{p['cantidad_dosis']} → {cantidad} dosis")
    db.execute("DELETE FROM dosis_ajustes WHERE preparacion_id = ? AND numero > ?", (prep_id, cantidad))
    db.execute("UPDATE preparaciones SET cantidad_dosis = ?, dosis_ml = ?, dosis_ml2 = ? WHERE id = ?",
               (cantidad, total, ml2 if comp else p["dosis_ml2"], prep_id))
    nueva = db.execute("SELECT * FROM preparaciones WHERE id = ?", (prep_id,)).fetchone()
    previos = dosis.ajustes(db, [prep_id])
    for n, (hora_n, ml_n) in sorted(pedidos.items()):
        if n > cantidad:
            continue
        antes_aj = previos.get((prep_id, n)) or {}
        base = dosis.hora_programada(nueva, n)
        actual = antes_aj.get("hora") or base
        hora_dt = hora_n if isinstance(hora_n, datetime) else (dosis.dia_mas_cercano(hora_n, actual) if hora_n else None)
        if hora_dt is not None and hora_dt == base:
            hora_dt = None
        if ml_n is not None and abs(ml_n - total) < 1e-9:
            ml_n = None
        if hora_dt != antes_aj.get("hora"):
            partes.append(f"dosis {n} el {(hora_dt or base):%d/%m} a las {(hora_dt or base):%H:%M}")
        if ml_n != antes_aj.get("ml"):
            partes.append(f"dosis {n} con {formato_ml(ml_n or total)}")
        dosis.guardar_ajuste(db, prep_id, n, ml=ml_n, hora=hora_dt)
    if not partes:
        db.rollback()
        flash("No hubo cambios.")
        return volver_preparaciones(prep_id)
    quien = g.usuario["nombre"] if g.get("usuario") else ""
    nota = f"[{datetime.now().strftime('%d/%m %H:%M')}{' ' + quien if quien else ''}: {', '.join(partes)}]"
    db.execute("UPDATE preparaciones SET observaciones = ? WHERE id = ?",
               (((p["observaciones"] or "").strip() + " " + nota).strip(), prep_id))
    db.commit()
    flash(f"Indicación de {p['bebe_nombre']} modificada: {', '.join(partes)}.")
    return volver_preparaciones(prep_id)


@app.route("/entregas/<int:ent_id>/<accion>", methods=["POST"])
def cambiar_entrega(ent_id, accion):
    """Desde la consulta: devolver con un clic, quitar la devolución, elegir el motivo o deshacer la entrega."""
    db = get_db()
    e = db.execute("SELECT e.*, p.tipo_preparacion, p.dosis_ml, p.tipo_preparacion2, p.dosis_ml2 FROM entregas_dosis e "
                   "JOIN preparaciones p ON p.id = e.preparacion_id "
                   "WHERE e.id = ?", (ent_id,)).fetchone()
    if e is None or accion not in ("devolver", "quitar-devolucion", "motivo", "deshacer"):
        abort(404)
    if accion == "devolver":
        db.execute("UPDATE entregas_dosis SET estado = 'devuelta', devuelta_hora = ?, ml = ? WHERE id = ?",
                   (datetime.now().strftime(dosis.FMT), dosis.ml_entregado(e), ent_id))
    elif accion == "quitar-devolucion":
        # Se conservan los ml: son los de la dosis que se entregó, aunque después se haya modificado la indicación.
        db.execute("UPDATE entregas_dosis SET estado = 'entregada', devuelta_hora = NULL, motivo = NULL WHERE id = ?",
                   (ent_id,))
    elif accion == "motivo":
        motivo = (request.form.get("motivo") or "").strip()
        db.execute("UPDATE entregas_dosis SET motivo = ? WHERE id = ?", (motivo if motivo in dosis.MOTIVOS else None, ent_id))
    else:
        db.execute("DELETE FROM entregas_dosis WHERE id = ?", (ent_id,))
        flash("Entrega deshecha.")
    db.commit()
    return volver_preparaciones(None if accion in ("devolver", "quitar-devolucion", "motivo") else e["preparacion_id"])


@app.route("/entregas/<int:ent_id>/preparados", methods=["POST"])
def preparados_entregados(ent_id):
    """Tarjeta de entrega de una indicación con dos preparados: se entregaron los dos o solo uno."""
    db = get_db()
    falta = request.form.get("sin_entregar", type=int)
    # Se da justo después de la entrega: los ml se vuelven a calcular con los de cada preparado.
    e = db.execute("SELECT preparacion_id, numero FROM entregas_dosis WHERE id = ?", (ent_id,)).fetchone()
    propio = dosis.ml_propio(db, e["preparacion_id"], e["numero"]) if e else None
    db.execute("UPDATE entregas_dosis SET sin_entregar = ?, ml = ? WHERE id = ? AND estado = 'entregada'",
               (falta if falta in (1, 2) else None, propio, ent_id))
    db.commit()
    hecho = ",".join(x for x in (request.form.get("hecho") or str(ent_id)).split(",") if x.isdigit())
    return volver_preparaciones(None, ancla="entrega", hecho=hecho)


@app.route("/preparaciones/<int:prep_id>/eliminar", methods=["POST"])
def eliminar_preparacion(prep_id):
    """Quita la indicación de la pantalla, pero las dosis ya entregadas siguen en el listado de entregas.
    Queda en la papelera y se puede restaurar."""
    db = get_db()
    db.execute("UPDATE preparaciones SET eliminada = ?, eliminada_usuario_id = ? WHERE id = ? AND eliminada IS NULL",
               (datetime.now().strftime("%Y-%m-%d %H:%M"), usuario_id_actual(), prep_id))
    db.commit()
    flash("Indicación eliminada. Sus entregas siguen en el listado y se puede restaurar desde la papelera.")
    return redirect(url_for("preparaciones"))


@app.route("/preparaciones/papelera")
def papelera_preparaciones():
    db = get_db()
    borradas = db.execute(
        "SELECT p.*, u.nombre AS usuario_nombre, (SELECT COUNT(*) FROM entregas_dosis e WHERE e.preparacion_id = p.id "
        "AND e.estado = 'entregada') AS n_entregas FROM preparaciones p LEFT JOIN usuarios u ON u.id = p.eliminada_usuario_id "
        "WHERE p.eliminada IS NOT NULL ORDER BY p.eliminada DESC, p.id DESC LIMIT 200").fetchall()
    return render_template("papelera.html", borradas=borradas)


@app.route("/preparaciones/<int:prep_id>/restaurar", methods=["POST"])
def restaurar_preparacion(prep_id):
    db = get_db()
    db.execute("UPDATE preparaciones SET eliminada = NULL, eliminada_usuario_id = NULL WHERE id = ?", (prep_id,))
    db.commit()
    flash("Indicación restaurada.")
    return redirect(url_for("preparaciones") + f"#prep-{prep_id}")


MESES_CORTOS = cierre.MESES_CORTOS
MESES_HISTORIA = cierre.MESES_HISTORIA
MESES_PROYECCION = cierre.MESES_PROYECCION


sumar_meses = cierre.sumar_meses
proyectar = cierre.proyectar


def escala_bonita(maximo):
    """Devuelve (tope, paso) redondeados para el eje vertical."""
    if maximo <= 0:
        return 4, 1
    bruto = maximo / 4
    mag = 10 ** (len(str(int(bruto))) - 1)
    for m in (1, 2, 2.5, 5, 10):
        if m * mag >= bruto:
            paso = m * mag
            break
    tope = paso * -(-maximo // paso)
    return tope, paso


def grafico_proyeccion(titulo, unidad, historia, futuro, etiquetas):
    """Calcula las coordenadas del gráfico SVG (historia sólida + proyección punteada)."""
    ancho, alto = 640, 240
    izq, der, arr, aba = 56, 16, 16, 34
    valores = historia + futuro
    tope, paso = escala_bonita(max(valores) * 1.1 if valores else 0)
    n = len(valores)
    x = lambda i: izq + (ancho - izq - der) * (i + 0.5) / n
    y = lambda v: arr + (alto - arr - aba) * (1 - v / tope)
    puntos = [{"x": round(x(i), 1), "y": round(y(v), 1), "valor": round(v), "mes": etiquetas[i],
               "proyectado": i >= len(historia)} for i, v in enumerate(valores)]
    linea = lambda pts: " ".join(f"{'M' if j == 0 else 'L'}{p['x']},{p['y']}" for j, p in enumerate(pts))
    h = len(historia)
    ultimo_real, ultimo_proy = historia[-1] if historia else 0, futuro[-1] if futuro else 0
    variacion = ((ultimo_proy - ultimo_real) / ultimo_real * 100) if ultimo_real else None
    marcas, v = [], 0
    while v <= tope + 1e-9:
        marcas.append({"y": round(y(v), 1), "texto": f"{v:,.0f}".replace(",", ".")})
        v += paso
    return {
        "titulo": titulo, "unidad": unidad, "ancho": ancho, "alto": alto, "izq": izq, "der": der,
        "puntos": puntos, "marcas": marcas, "base": round(y(0), 1),
        "linea_real": linea(puntos[:h]), "linea_proy": linea(puntos[h - 1:]) if h else "",
        "area_proy_x": round((x(h - 1) + x(h)) / 2, 1) if h else izq,
        "ultimo_real": round(ultimo_real), "ultimo_proy": round(ultimo_proy), "variacion": variacion,
    }


def datos_proyeccion(db):
    hoy = date.today()
    p = cierre.series_proyeccion(db, hoy.year, hoy.month)
    etiquetas = p["etiquetas"]
    iconos = {"extraida": "🍼", "entregada": "🧪", "madres": "🤱"}
    graficos = [grafico_proyeccion(f"{iconos[m['clave']]} {m['titulo']}", m["unidad"], m["historia"], m["futuro"], etiquetas)
                for m in p["metricas"]]
    return {
        "graficos": graficos,
        "desde": etiquetas[0], "hasta": etiquetas[MESES_HISTORIA - 1],
        "proy_desde": etiquetas[MESES_HISTORIA], "proy_hasta": etiquetas[-1],
        "hay_datos": any(p["valor"] for g in graficos for p in g["puntos"][:MESES_HISTORIA]),
    }


def meses_disponibles(db):
    """Meses con algún registro, del más reciente al más antiguo."""
    filas = db.execute(
        "SELECT substr(fecha_registro, 1, 7) FROM madres UNION SELECT substr(fecha_hora, 1, 7) FROM extracciones "
        "UNION SELECT substr(fecha, 1, 7) FROM preparaciones UNION SELECT substr(fecha_hora, 1, 7) FROM actividades "
        "ORDER BY 1 DESC"
    ).fetchall()
    return [f[0] for f in filas if f[0]]


def leer_mes(texto):
    try:
        d = datetime.strptime(texto, "%Y-%m")
    except (TypeError, ValueError):
        return None
    return d.year, d.month


def obtener_cierre(db, anio, mes):
    return cierre.datos_cierre(db, anio, mes, TIPOS_LECHE, SERVICIOS, ACTIVIDADES)


@app.route("/cierre")
def cierre_mensual():
    db = get_db()
    meses = meses_disponibles(db)
    hoy = date.today()
    por_defecto = "%d-%02d" % cierre.mes_anterior(hoy.year, hoy.month)
    elegido = leer_mes(request.args.get("mes") or por_defecto) or cierre.mes_anterior(hoy.year, hoy.month)
    return render_template(
        "cierre.html", c=obtener_cierre(db, *elegido), meses=meses,
        nombre_mes=lambda k: cierre.nombre_mes(*leer_mes(k)), variacion=cierre.variacion,
    )


@app.route("/cierre/<mes>.pdf")
def cierre_pdf(mes):
    elegido = leer_mes(mes)
    if elegido is None:
        abort(404)
    pdf = cierre.generar_pdf(obtener_cierre(get_db(), *elegido))
    nombre = f"cierre-mensual-{elegido[0]}-{elegido[1]:02d}.pdf"
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


@app.route("/resguardo")
def resguardo_excel():
    """Resguardo del mes en Excel ("Resguardo Noviembre 2026.xlsx") con todos los datos cargados."""
    elegido = leer_mes(request.args.get("mes", ""))
    if elegido is None:
        abort(404)
    u = g.get("usuario")
    contenido = resguardo.generar_excel(get_db(), *elegido, TIPOS_LECHE, SERVICIOS, ACTIVIDADES,
                                        generado_por=u["nombre"] if u else "")
    nombre = resguardo.nombre_archivo(*elegido)
    ascii_ = f"resguardo-{elegido[0]}-{elegido[1]:02d}.xlsx"
    return Response(contenido, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=\"{ascii_}\"; filename*=UTF-8''{quote(nombre)}"})


# Copia completa diaria (ver copia.py y las carpetas copia-diaria y copia-drive). La PC de las copias se
# identifica con la clave CLAVE_COPIA y la copia en Google Drive con CLAVE_COPIA_DRIVE, ambas configuradas en
# Render (nunca por chat ni por correo). El Administrador también puede bajarla desde Estadísticas.
LARGO_MINIMO_CLAVE_COPIA = 24
CLAVES_COPIA = {
    nombre: clave
    for nombre, clave in (("PC de copias", os.environ.get("CLAVE_COPIA", "").strip()),
                          ("Google Drive", os.environ.get("CLAVE_COPIA_DRIVE", "").strip()))
    if len(clave) >= LARGO_MINIMO_CLAVE_COPIA
}


def autorizar_copia():
    """Quién pide la copia: la PC de las copias o Google Drive (encabezado X-Clave-Copia), o el Administrador
    con sesión abierta. Corta el pedido (403, o lleva a ingresar) si no es ninguno.
    """
    clave = request.headers.get("X-Clave-Copia", "")
    if clave:
        if not CLAVES_COPIA or usuarios.bloqueado():
            abort(403)
        quien = None
        for nombre, valida in CLAVES_COPIA.items():  # se comparan todas, para no dar pistas por el tiempo
            if hmac.compare_digest(clave.encode(), valida.encode()):
                quien = nombre
        if quien is None:
            usuarios.anotar_fallo()
            abort(403)
        return quien
    u = g.get("usuario")
    if u is None:
        abort(redirect(url_for("usuarios.ingresar", siguiente=request.full_path)))
    if not usuarios.puede("resguardo"):
        abort(403)
    return u["nombre"]


@app.route("/copia/completa")
def copia_completa():
    """Toda la base y el programa en un .zip (cenlac-copia-AAAA-MM-DD.zip)."""
    quien = autorizar_copia()
    contenido, cuentas = copia.generar_zip(get_db(), init_db, basedatos.descripcion())
    print(f"[copia] Copia completa descargada por {quien}: {sum(cuentas.values())} filas, {len(contenido)} bytes", flush=True)
    return Response(contenido, mimetype="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{copia.nombre_archivo()}"',
                             "X-Filas-Copiadas": str(sum(cuentas.values())), "Cache-Control": "no-store"})


@app.route("/copia/consentimiento/<nombre>")
def copia_consentimiento(nombre):
    """Un archivo de consentimiento, para que la PC de las copias guarde los que le faltan."""
    autorizar_copia()
    nombre = os.path.basename(nombre)
    existe = get_db().execute("SELECT 1 FROM madres WHERE consentimiento_archivo = ?", (nombre,)).fetchone()
    leido = archivos.leer(nombre) if existe else None
    if leido is None:
        abort(404)
    contenido, tipo = leido
    return Response(contenido, mimetype=tipo, headers={"Cache-Control": "no-store"})


def controles_con_nacimiento(bebe, controles):
    """Controles del bebé, sumando el peso al nacer como primer punto si no hay control ese día."""
    lista = [dict(c) for c in controles]
    try:
        peso_nac = float(bebe["peso_nacimiento"]) if bebe["peso_nacimiento"] else None
    except ValueError:
        peso_nac = None
    if peso_nac and bebe["fecha_nacimiento"] and not any(c["fecha"] == bebe["fecha_nacimiento"] for c in lista):
        lista.insert(0, {"id": None, "fecha": bebe["fecha_nacimiento"], "peso": peso_nac, "talla": None, "pc": None,
                         "observaciones": "Peso al nacer", "nacimiento": True})
    return sorted(lista, key=lambda c: c["fecha"])


def resumen_crecimiento(db, bebes):
    """Último control y percentil de peso de cada bebé, para la ficha de la madre."""
    resumen = {}
    for b in bebes:
        controles = controles_con_nacimiento(b, db.execute(
            "SELECT * FROM controles_bebe WHERE bebe_id = ? ORDER BY fecha", (b["id"],)).fetchall())
        info = crecimiento.datos_bebe(b)
        ultimo = next((c for c in reversed(controles) if c["peso"]), None)
        resumen[b["id"]] = {
            "cantidad": len(controles),
            "ultimo": ultimo,
            "p": crecimiento.calcular(info, "peso", date.fromisoformat(ultimo["fecha"]), ultimo["peso"])
                 if ultimo and info["nacimiento"] else None,
            "info": info,
        }
    return resumen


@app.route("/bebes/<int:bebe_id>/crecimiento")
def crecimiento_bebe(bebe_id):
    db = get_db()
    bebe = db.execute("SELECT * FROM bebes WHERE id = ?", (bebe_id,)).fetchone()
    if bebe is None:
        abort(404)
    madre = db.execute("SELECT * FROM madres WHERE id = ?", (bebe["madre_id"],)).fetchone()
    controles = controles_con_nacimiento(
        bebe, db.execute("SELECT * FROM controles_bebe WHERE bebe_id = ? ORDER BY fecha", (bebe_id,)).fetchall())
    info = crecimiento.datos_bebe(bebe)
    alta = date.fromisoformat(madre["fecha_alta"]) if madre["fecha_alta"] else None
    graficos = [g for g in (crecimiento.grafico(info, controles, m, hasta=alta) for m in crecimiento.MEDIDAS) if g]
    return render_template(
        "crecimiento.html", bebe=bebe, madre=madre, info=info, alta=alta, graficos=graficos,
        filas=list(reversed(crecimiento.tabla_controles(info, controles))) if info["nacimiento"] else
              [dict(c) for c in reversed(controles)],
        faltan=crecimiento.faltantes(info), referencia=crecimiento.referencia(info),
        hoy=date.today().isoformat(), percentiles=crecimiento.PERCENTILES,
        SEXOS=crecimiento.SEXOS, MEDIDAS=crecimiento.MEDIDAS, UNIDADES=crecimiento.UNIDADES,
    )


@app.route("/bebes/<int:bebe_id>/controles", methods=["POST"])
def agregar_control(bebe_id):
    db = get_db()
    bebe = db.execute("SELECT * FROM bebes WHERE id = ?", (bebe_id,)).fetchone()
    if bebe is None:
        abort(404)
    f = request.form
    fecha = (f.get("fecha") or "").strip()
    valores = {}
    errores = []
    try:
        date.fromisoformat(fecha)
    except ValueError:
        errores.append("Indique la fecha del control.")
    if bebe["fecha_nacimiento"] and fecha and fecha < bebe["fecha_nacimiento"]:
        errores.append("La fecha del control es anterior al nacimiento.")
    rangos = {"peso": (300, 9000, "El peso va en gramos"), "talla": (25, 75, "La talla va en centímetros"),
              "pc": (18, 50, "El perímetro cefálico va en centímetros")}
    for campo, (minimo, maximo, mensaje) in rangos.items():
        texto = (f.get(campo) or "").strip().replace(",", ".")
        if not texto:
            valores[campo] = None
            continue
        try:
            valores[campo] = float(texto)
            if not minimo <= valores[campo] <= maximo:
                raise ValueError
        except ValueError:
            errores.append(f"{mensaje} (entre {minimo} y {maximo}).")
    if not errores and not any(valores.values()):
        errores.append("Cargue al menos el peso, la talla o el perímetro cefálico.")
    extra, errores_extra = leer_agentes_extra(db, f)
    errores += errores_extra
    if errores:
        for e in errores:
            flash(e, "error")
    else:
        # Un control por día: si ya había uno en esa fecha, se reemplaza.
        db.execute(
            "INSERT INTO controles_bebe (bebe_id, fecha, peso, talla, pc, observaciones, usuario_id, agente2_id, agente3_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (bebe_id, fecha) DO UPDATE SET peso = excluded.peso, talla = excluded.talla, "
            "pc = excluded.pc, observaciones = excluded.observaciones, usuario_id = excluded.usuario_id, "
            "agente2_id = excluded.agente2_id, agente3_id = excluded.agente3_id",
            (bebe_id, fecha, valores["peso"], valores["talla"], valores["pc"], (f.get("observaciones") or "").strip(),
             usuario_id_actual(), *extra),
        )
        db.commit()
        flash("Control registrado.")
    return redirect(url_for("crecimiento_bebe", bebe_id=bebe_id))


@app.route("/controles/<int:control_id>/eliminar", methods=["POST"])
def eliminar_control(control_id):
    db = get_db()
    fila = db.execute("SELECT bebe_id FROM controles_bebe WHERE id = ?", (control_id,)).fetchone()
    if fila is None:
        abort(404)
    db.execute("DELETE FROM controles_bebe WHERE id = ?", (control_id,))
    db.commit()
    flash("Control eliminado.")
    return redirect(url_for("crecimiento_bebe", bebe_id=fila["bebe_id"]))


def leche_por_tipo(db):
    """Registros y ml por tipo de leche, separados en mes en curso y año actual (el año se reinicia cada 1/1)."""
    hoy = date.today()
    periodos = {"mes": hoy.strftime("%Y-%m"), "anio": str(hoy.year)}
    filas = {k: {"clave": k, "mes": {"total": 0, "ml": 0}, "anio": {"total": 0, "ml": 0}} for k in TIPOS_LECHE}
    total = {"mes": {"total": 0, "ml": 0}, "anio": {"total": 0, "ml": 0}}
    for periodo, prefijo in periodos.items():
        for r in db.execute(
            "SELECT tipo_leche, COUNT(*), COALESCE(SUM(cantidad_ml), 0) FROM extracciones "
            "WHERE tipo_leche IS NOT NULL AND substr(fecha_hora, 1, ?) = ? GROUP BY tipo_leche",
            (len(prefijo), prefijo),
        ):
            if r[0] in filas:
                filas[r[0]][periodo] = {"total": r[1], "ml": r[2]}
                total[periodo]["total"] += r[1]
                total[periodo]["ml"] += r[2]
    for f in filas.values():
        for periodo in periodos:
            ml_total = total[periodo]["ml"]
            f[periodo]["pct"] = round(f[periodo]["ml"] * 100 / ml_total) if ml_total else 0
    return {"filas": list(filas.values()), "total": total,
            "nombre_mes": cierre.MESES[hoy.month - 1], "anio": hoy.year}


def graficos_modalidad(db):
    """Gráficos de barras apiladas (ml por tipo de leche y por mes, últimos 6 meses) para madres donantes y para
    madres que solo hacen extracción. Devuelve las series con las coordenadas ya calculadas para el SVG."""
    hoy = date.today()
    ancho, alto, izq, der, arriba, abajo = 560, 230, 46, 10, 22, 26
    graficos = []
    for serie in cierre.leche_por_modalidad(db, hoy.year, hoy.month):
        maximo = max(f["total"] for f in serie["filas"]) or 1
        paso = 10 ** (len(str(int(maximo / 4))) - 1) if maximo >= 4 else 1
        for m in (1, 2, 2.5, 5, 10):
            if m * paso >= maximo / 4:
                paso *= m
                break
        tope = paso * 4
        while tope < maximo:
            tope += paso
        base, alto_g = alto - abajo, alto - abajo - arriba
        col = (ancho - izq - der) / len(serie["filas"])
        barra = min(col * 0.56, 46)
        barras = []
        for i, f in enumerate(serie["filas"]):
            x, y = izq + i * col + (col - barra) / 2, base
            tramos = []
            for clave, nombre, color in cierre.COLORES_LECHE:
                h = alto_g * f["ml"][clave] / tope
                if h > 0:
                    y -= h
                    tramos.append({"y": round(y, 1), "h": round(h, 1), "color": "#%02x%02x%02x" % color,
                                   "texto": f"{nombre}: {formato_ml(f['ml'][clave])}"})
            barras.append({"x": round(x, 1), "ancho": round(barra, 1), "centro": round(x + barra / 2, 1),
                           "y_total": round(y - 6, 1), "tramos": tramos, **f})
        marcas = [{"y": round(base - alto_g * v / tope, 1), "texto": f"{v:,.0f}".replace(",", ".")}
                  for v in [tope * i / 4 for i in range(5)]]
        graficos.append({**serie, "ancho": ancho, "alto": alto, "izq": izq, "der": der, "base": base,
                         "barras": barras, "marcas": marcas})
    leyenda = [(nombre, "#%02x%02x%02x" % color) for _, nombre, color in cierre.COLORES_LECHE]
    return {"graficos": graficos, "leyenda": leyenda}


@app.route("/estadisticas")
def estadisticas():
    db = get_db()
    contar = lambda sql, p=(): db.execute(sql, p).fetchone()[0]
    agrupar = lambda col: db.execute(
        f"SELECT COALESCE(NULLIF({col}, ''), 'Sin dato') AS clave, COUNT(*) AS total "
        f"FROM madres GROUP BY clave ORDER BY total DESC"
    ).fetchall()
    datos = {
        "total": contar("SELECT COUNT(*) FROM madres"),
        "internadas": contar("SELECT COUNT(*) FROM madres WHERE situacion = 'internada'"),
        "domicilio": contar("SELECT COUNT(*) FROM madres WHERE situacion = 'domicilio'"),
        "donantes": contar("SELECT COUNT(*) FROM madres WHERE modalidad = 'donante'"),
        "solo_extraccion": contar("SELECT COUNT(*) FROM madres WHERE modalidad = 'extraccion'"),
        "conjunta": contar("SELECT COUNT(*) FROM madres WHERE tipo_internacion = 'conjunta'"),
        "neonatologia": contar("SELECT COUNT(*) FROM madres WHERE tipo_internacion = 'neonatologia'"),
        "bebes": contar("SELECT COUNT(*) FROM bebes"),
        "padres": contar("SELECT COUNT(*) FROM padres"),
        "padres_conviven": contar("SELECT COUNT(*) FROM padres WHERE convive = 1"),
        "edad_padres": db.execute("SELECT ROUND(AVG(edad), 1) FROM padres WHERE edad IS NOT NULL").fetchone()[0],
        "por_barrio": agrupar("barrio"),
        "por_localidad": agrupar("localidad"),
        "extracciones": contar("SELECT COUNT(*) FROM extracciones WHERE tipo = 'extraccion'"),
        "estimulos": contar("SELECT COUNT(*) FROM extracciones WHERE tipo = 'estimulo'"),
        "total_ml": contar("SELECT COALESCE(SUM(cantidad_ml), 0) FROM extracciones"),
        "promedio_ml": db.execute(
            "SELECT ROUND(AVG(cantidad_ml), 1) FROM extracciones WHERE tipo = 'extraccion' AND cantidad_ml IS NOT NULL"
        ).fetchone()[0],
        "por_leche": leche_por_tipo(db),
        "ml_por_mes": db.execute(
            "SELECT substr(fecha_hora, 1, 7) AS mes, COALESCE(SUM(cantidad_ml), 0) AS total FROM extracciones "
            "GROUP BY mes ORDER BY mes DESC LIMIT 12"
        ).fetchall(),
        "actividades": dict(db.execute("SELECT tipo, COUNT(*) FROM actividades GROUP BY tipo").fetchall()),
        "actividades_mes": contar(
            "SELECT COUNT(*) FROM actividades WHERE substr(fecha_hora, 1, 7) = ?", (date.today().strftime("%Y-%m"),)
        ),
        "madres_riesgo": contar("SELECT COUNT(*) FROM madres WHERE COALESCE(factores_riesgo, '') <> ''"),
        "madres_cronicas": contar("SELECT COUNT(*) FROM madres WHERE COALESCE(patologias_cronicas, '') <> ''"),
        "bebes_riesgo": contar("SELECT COUNT(*) FROM bebes WHERE COALESCE(factores_riesgo, '') <> ''"),
        "bebes_cronicas": contar("SELECT COUNT(*) FROM bebes WHERE COALESCE(patologias_cronicas, '') <> ''"),
        "preparaciones": contar("SELECT COUNT(*) FROM preparaciones WHERE eliminada IS NULL"),
        "prep_dosis": contar("SELECT COALESCE(SUM(cantidad_dosis), 0) FROM preparaciones WHERE eliminada IS NULL"),
        "prep_ml": contar("SELECT COALESCE(SUM(dosis_ml * cantidad_dosis), 0) FROM preparaciones WHERE eliminada IS NULL"),
        "prep_formula": contar("SELECT COUNT(*) FROM preparaciones WHERE eliminada IS NULL AND lower(" + dosis.TIPO_SQL + ") LIKE '%rmula%'"),
        "prep_fortificadas": contar("SELECT COUNT(*) FROM preparaciones WHERE eliminada IS NULL AND lower(tipo_preparacion) LIKE '%fortific%'"),
        "prep_bebes": contar("SELECT COUNT(DISTINCT lower(bebe_nombre || ' ' || bebe_apellido)) FROM preparaciones WHERE eliminada IS NULL"),
        "prep_servicio": dict(db.execute("SELECT servicio, COUNT(*) FROM preparaciones WHERE eliminada IS NULL GROUP BY servicio").fetchall()),
        "prep_tipo": db.execute(
            "SELECT MIN(" + dosis.TIPO_SQL + ") AS clave, COUNT(*) AS total, SUM(dosis_ml * cantidad_dosis) AS ml "
            "FROM preparaciones WHERE eliminada IS NULL GROUP BY lower(" + dosis.TIPO_SQL + ") ORDER BY total DESC"
        ).fetchall(),
        "por_mes": db.execute(
            "SELECT substr(fecha_registro, 1, 7) AS mes, COUNT(*) AS total FROM madres GROUP BY mes ORDER BY mes DESC LIMIT 12"
        ).fetchall(),
    }
    riesgo = db.execute(
        """SELECT m.id, m.apellido, m.nombre, m.direccion, m.barrio, m.localidad, m.telefono, m.modalidad,
                  m.factores_riesgo AS riesgo_madre,
                  (SELECT group_concat(b.nombre || ' ' || b.apellido_materno || ': ' || b.factores_riesgo, ' | ')
                     FROM bebes b WHERE b.madre_id = m.id AND COALESCE(b.factores_riesgo, '') <> '') AS riesgo_bebes
             FROM madres m
            WHERE COALESCE(m.factores_riesgo, '') <> ''
               OR EXISTS (SELECT 1 FROM bebes b WHERE b.madre_id = m.id AND COALESCE(b.factores_riesgo, '') <> '')
            ORDER BY m.apellido, m.nombre"""
    ).fetchall()
    # Listado de madres separado en donantes y solo extracción (activas primero).
    mes = date.today().strftime("%Y-%m")
    listado = db.execute(
        """SELECT m.id, m.apellido, m.nombre, m.barrio, m.localidad, m.situacion, m.fecha_alta, m.modalidad,
                  (SELECT COUNT(*) FROM extracciones e WHERE e.madre_id = m.id AND e.tipo = 'extraccion') AS extracciones,
                  (SELECT COALESCE(SUM(e.cantidad_ml), 0) FROM extracciones e WHERE e.madre_id = m.id) AS total_ml,
                  (SELECT COALESCE(SUM(e.cantidad_ml), 0) FROM extracciones e
                    WHERE e.madre_id = m.id AND substr(e.fecha_hora, 1, 7) = ?) AS ml_mes,
                  (SELECT MAX(e.fecha_hora) FROM extracciones e WHERE e.madre_id = m.id) AS ultima
             FROM madres m
            ORDER BY CASE WHEN COALESCE(m.fecha_alta, '') = '' THEN 0 ELSE 1 END, m.apellido, m.nombre""", (mes,)).fetchall()
    listas = []
    for clave, titulo in (("donante", "Madres donantes"), ("extraccion", "Madres que solo hacen extracción")):
        filas = [f for f in listado if (f["modalidad"] or "donante") == clave]
        listas.append({"clave": clave, "titulo": titulo, "filas": filas,
                       "activas": sum(1 for f in filas if not f["fecha_alta"]),
                       "ml_mes": sum(f["ml_mes"] or 0 for f in filas), "total_ml": sum(f["total_ml"] or 0 for f in filas)})
    hoy = date.today()
    agentes = {"mes": cierre.por_agente(db, hoy.strftime("%Y-%m")), "anio": cierre.por_agente(db, str(hoy.year)),
               "nombre_mes": cierre.nombre_mes(hoy.year, hoy.month), "anio_actual": hoy.year}
    return render_template("estadisticas.html", d=datos, proy=datos_proyeccion(db), riesgo=riesgo,
                           por_modalidad=graficos_modalidad(db), listas=listas, agentes=agentes,
                           dosis_est=estadisticas_dosis.datos(db), meses=meses_disponibles(db),
                           mes_anterior="%d-%02d" % cierre.mes_anterior(hoy.year, hoy.month),
                           nombre_mes=lambda k: cierre.nombre_mes(*leer_mes(k)))


init_db()

if __name__ == "__main__":
    puerto = int(os.environ.get("PORT", 5000))
    print(f"CENLAC funcionando. Base de datos: {basedatos.descripcion()}. Consentimientos: {archivos.descripcion()}.")
    if os.environ.get("EN_INTERNET") != "1":
        print(f"En esta PC: http://localhost:{puerto}  ·  Para instalar en otros equipos: http://localhost:{puerto}/instalar")
        print("No cierre esta ventana mientras se use la aplicación.")
    try:
        from waitress import serve  # servidor recomendado para uso diario (varias PC y celulares a la vez)
        serve(app, host="0.0.0.0", port=puerto, threads=8)
    except ImportError:
        app.run(host="0.0.0.0", port=puerto, debug=False)
