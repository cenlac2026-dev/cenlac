"""Portal madres: la app "CENLAC Mamá" para las madres y la bandeja del equipo (pedidos de Sergio, 16/12 a 29/12).

Lado de la mamá (/mama, desde el celular, sin usuario del equipo):
- Se registra sola escaneando el QR del centro: nombre, DNI (es su usuario), teléfono, contraseña, si dona o es solo
  extracción y el consentimiento. Entra en el momento, sin código ni mensaje de verificación.
- Carga cada extracción por frasco con sus ml. En "Tu leche" ve "falta que la reciban" o "Recibida por <nombre>".
- Solo las donantes piden turno para donar: la mamá lo solicita y el equipo confirma día y hora.
- Cada consulta escrita abre una conversación con el centro.
- Un carrusel muestra el horario (todos los días de 07 a 20 h), los tipos de leche y por qué donar.

Lado del equipo (/portal): leche para recibir, registros nuevos (con el QR para imprimir), turnos pedidos y consultas.
Al recibir la leche de una mamá que ya tiene ficha, cada frasco queda como extracción guardada en Cadena de frío.
"""
import json
import threading
import time
from datetime import datetime

import segno
from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import frio
import usuarios

ESQUEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS cuentas_madres (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dni TEXT NOT NULL UNIQUE,
    nombre TEXT NOT NULL,
    apellido TEXT NOT NULL,
    telefono TEXT,
    clave_hash TEXT NOT NULL,
    modalidad TEXT NOT NULL DEFAULT 'donante',
    consentimiento TEXT,
    desde_qr INTEGER NOT NULL DEFAULT 0,
    creado TEXT NOT NULL,
    madre_id INTEGER REFERENCES madres(id) ON DELETE SET NULL,
    revisado TEXT,
    revisado_usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS portal_leche (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cuenta_id INTEGER NOT NULL REFERENCES cuentas_madres(id) ON DELETE CASCADE,
    creado TEXT NOT NULL,
    frascos TEXT NOT NULL,
    total_ml REAL NOT NULL,
    recibido TEXT,
    recibido_usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS portal_turnos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cuenta_id INTEGER NOT NULL REFERENCES cuentas_madres(id) ON DELETE CASCADE,
    creado TEXT NOT NULL,
    frascos TEXT,
    comentario TEXT,
    asignado TEXT,
    asignado_usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS portal_consultas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cuenta_id INTEGER NOT NULL REFERENCES cuentas_madres(id) ON DELETE CASCADE,
    tipo TEXT NOT NULL,
    creado TEXT NOT NULL,
    actualizado TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS portal_mensajes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    consulta_id INTEGER NOT NULL REFERENCES portal_consultas(id) ON DELETE CASCADE,
    de TEXT NOT NULL CHECK (de IN ('madre', 'centro')),
    texto TEXT NOT NULL,
    creado TEXT NOT NULL,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_portal_mensajes ON portal_mensajes(consulta_id, id);
"""
TIPOS_CONSULTA = ("🧊 Frascos para retirar", "❓ Consulta", "🚫 No puedo ir")
CANT_FRASCOS_TURNO = ("1–2", "3–5", "Más de 5")
MAX_FRASCOS = 10
MAX_TEXTO = 1000
FMT = "%Y-%m-%d %H:%M"
DIAS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
DIAPOSITIVAS = [
    ("#7b5cd6,#b18cf0", "🕐", "Horario de atención", "<b>Todos los días</b>, de <b>07:00 a 20:00 h</b>. Te esperamos en el Centro de Lactancia N° 10."),
    ("#f0a830,#f7cf6a", "💛", "Calostro", "Primeros 2 a 5 días. Amarillo y espeso: poquita cantidad, pero llena de defensas. Es la <b>primera vacuna</b> de tu bebé."),
    ("#e9a3a8,#f6cfc4", "🍼", "Leche de transición", "Del día 5 al 15, más o menos. Va saliendo <b>más cantidad</b>, con más grasa y energía para que tu bebé crezca."),
    ("#5fb6d9,#a9dcf0", "💧", "Leche madura", "Desde la segunda semana. Tiene <b>todo lo que tu bebé necesita</b>: agua, nutrientes y defensas."),
    ("#d63384,#ff7aa8", "💗", "Doná tu leche", "Un frasco de leche donada <b>ayuda a bebés prematuros e internados</b> que no pueden recibir la de su mamá. ¡Cada gota cuenta!"),
]

# Freno a registros en masa desde una misma conexión (el registro es libre, sin verificación).
MAX_REGISTROS_HORA = 8
_registros = {}
_registros_lock = threading.Lock()

mama = Blueprint("mama", __name__, url_prefix="/mama")
equipo = Blueprint("portal", __name__)
_get_db = None
_usuario_id_actual = None


def iniciar(app, get_db, usuario_id_actual):
    global _get_db, _usuario_id_actual
    _get_db, _usuario_id_actual = get_db, usuario_id_actual
    app.register_blueprint(mama)
    app.register_blueprint(equipo)
    # Las pantallas de la mamá no piden usuario del equipo (tienen su propio ingreso).
    for ep in ("bienvenida", "ingresar", "registro", "inicio", "cargar", "turno", "consulta", "conversacion", "salir"):
        usuarios.LIBRES.add(f"mama.{ep}")


def ahora():
    return datetime.now().strftime(FMT)


def solo_digitos(t):
    return "".join(c for c in (t or "") if c.isdigit())


def cuenta_actual():
    cid = session.get("mama_id")
    if not cid:
        return None
    c = _get_db().execute("SELECT c.*, m.modalidad AS modalidad_ficha FROM cuentas_madres c LEFT JOIN madres m ON m.id = c.madre_id "
                          "WHERE c.id = ?", (cid,)).fetchone()
    if c is None:
        session.pop("mama_id", None)
    return c


def modalidad(c):
    return c["modalidad_ficha"] or c["modalidad"] or "donante"


def requiere_mama():
    c = cuenta_actual()
    if c is None:
        return None, redirect(url_for("mama.bienvenida"))
    return c, None


def texto_fecha(fh):
    try:
        d = datetime.strptime(fh, FMT)
    except (TypeError, ValueError):
        return fh or ""
    hoy = datetime.now().date()
    if d.date() == hoy:
        return f"hoy {d:%H:%M}"
    return f"{d:%d/%m} {d:%H:%M}"


def texto_turno(fh):
    try:
        d = datetime.strptime(fh, FMT)
    except (TypeError, ValueError):
        return fh or ""
    return f"{DIAS[d.weekday()]} {d:%d/%m} · {d:%H:%M}"


def nombre_usuario(db, uid):
    if not uid:
        return "el equipo del centro"
    f = db.execute("SELECT nombre FROM usuarios WHERE id = ?", (uid,)).fetchone()
    return f["nombre"] if f else "el equipo del centro"


# ---------------- Lado de la mamá ----------------

@mama.route("/")
def bienvenida():
    if cuenta_actual():
        return redirect(url_for("mama.inicio"))
    if request.args.get("qr"):
        return redirect(url_for("mama.registro", qr=1))
    return render_template("mama/bienvenida.html", diapositivas=DIAPOSITIVAS)


@mama.route("/ingresar", methods=["GET", "POST"])
def ingresar():
    error = None
    if request.method == "POST":
        dni = solo_digitos(request.form.get("dni"))
        if usuarios.bloqueado("mama:" + dni):
            error = "Demasiados intentos. Esperá 15 minutos y probá de nuevo."
        else:
            c = _get_db().execute("SELECT * FROM cuentas_madres WHERE dni = ?", (dni,)).fetchone()
            if c and check_password_hash(c["clave_hash"], request.form.get("clave") or ""):
                usuarios.olvidar_fallos("mama:" + dni)
                session["mama_id"] = c["id"]
                session.permanent = True
                return redirect(url_for("mama.inicio"))
            usuarios.anotar_fallo("mama:" + dni)
            error = "El DNI o la contraseña no coinciden."
    return render_template("mama/ingresar.html", error=error)


def _demasiados_registros():
    ip = request.remote_addr or "?"
    limite = time.time() - 3600
    with _registros_lock:
        _registros[ip] = [t for t in _registros.get(ip, []) if t > limite]
        if len(_registros[ip]) >= MAX_REGISTROS_HORA:
            return True
        _registros[ip].append(time.time())
    return False


@mama.route("/registro", methods=["GET", "POST"])
def registro():
    desde_qr = bool(request.values.get("qr"))
    datos, errores = {}, []
    if request.method == "POST":
        f = request.form
        datos = {k: (f.get(k) or "").strip() for k in ("nombre", "apellido", "dni", "telefono", "modalidad")}
        dni = solo_digitos(datos["dni"])
        if not datos["nombre"] or not datos["apellido"]:
            errores.append("Escribí tu nombre y tu apellido.")
        if not 6 <= len(dni) <= 9:
            errores.append("Escribí tu DNI (solo números).")
        error_clave = usuarios.validar_clave(f.get("clave") or "", f.get("repetir") or "")
        if error_clave:
            errores.append(error_clave)
        if datos["modalidad"] not in ("donante", "extraccion"):
            errores.append("Elegí si querés donar o si es solo extracción para tu bebé.")
        if not f.get("consentimiento"):
            errores.append("Para usar la app tenés que aceptar el consentimiento.")
        db = _get_db()
        if not errores and db.execute("SELECT 1 FROM cuentas_madres WHERE dni = ?", (dni,)).fetchone():
            errores.append("Ya hay un usuario con ese DNI. Tocá «Ingresar».")
        if not errores and _demasiados_registros():
            errores.append("Se hicieron muchos registros desde esta conexión. Probá más tarde o pedí ayuda en el centro.")
        if not errores:
            madre = db.execute("SELECT id FROM madres WHERE REPLACE(REPLACE(dni, '.', ''), ' ', '') = ?", (dni,)).fetchone()
            cid = db.execute(
                "INSERT INTO cuentas_madres (dni, nombre, apellido, telefono, clave_hash, modalidad, consentimiento, desde_qr, creado, madre_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (dni, datos["nombre"][:60], datos["apellido"][:60], datos["telefono"][:30] or None, generate_password_hash(f["clave"]),
                 datos["modalidad"], ahora(), 1 if desde_qr else 0, ahora(), madre["id"] if madre else None)).lastrowid
            db.commit()
            session["mama_id"] = cid
            session.permanent = True
            flash("🎉 ¡Listo! Ya tenés tu usuario.")
            return redirect(url_for("mama.inicio"))
    return render_template("mama/registro.html", desde_qr=desde_qr, datos=datos, errores=errores)


@mama.route("/salir")
def salir():
    session.pop("mama_id", None)
    return redirect(url_for("mama.bienvenida"))


def _mis_datos(db, c):
    leche = db.execute("SELECT * FROM portal_leche WHERE cuenta_id = ? ORDER BY id DESC LIMIT 8", (c["id"],)).fetchall()
    leche = [{**dict(x), "frascos_l": json.loads(x["frascos"]), "cuando": texto_fecha(x["creado"]),
              "quien": nombre_usuario(db, x["recibido_usuario_id"]) if x["recibido"] else None} for x in leche]
    turno = db.execute("SELECT * FROM portal_turnos WHERE cuenta_id = ? ORDER BY id DESC LIMIT 1", (c["id"],)).fetchone()
    consultas = []
    for k in db.execute("SELECT * FROM portal_consultas WHERE cuenta_id = ? ORDER BY actualizado DESC LIMIT 10", (c["id"],)).fetchall():
        ult = db.execute("SELECT * FROM portal_mensajes WHERE consulta_id = ? ORDER BY id DESC LIMIT 1", (k["id"],)).fetchone()
        consultas.append({"k": k, "ult": ult, "cuando": texto_fecha(ult["creado"]) if ult else ""})
    return leche, turno, consultas


@mama.route("/inicio")
def inicio():
    c, r = requiere_mama()
    if r:
        return r
    db = _get_db()
    leche, turno, consultas = _mis_datos(db, c)
    return render_template("mama/inicio.html", c=c, modalidad=modalidad(c), leche=leche, turno=turno, consultas=consultas,
                           diapositivas=DIAPOSITIVAS, texto_turno=texto_turno)


@mama.route("/cargar", methods=["GET", "POST"])
def cargar():
    c, r = requiere_mama()
    if r:
        return r
    if request.method == "POST":
        mls = []
        for v in request.form.getlist("ml")[:MAX_FRASCOS]:
            try:
                x = float((v or "").replace(",", "."))
            except ValueError:
                x = 0
            if not 0 < x <= 500:
                flash("Revisá los ml de cada frasco (entre 1 y 500).", "error")
                return redirect(url_for("mama.cargar"))
            mls.append(round(x, 1))
        if not mls:
            flash("Cargá al menos un frasco.", "error")
            return redirect(url_for("mama.cargar"))
        db = _get_db()
        db.execute("INSERT INTO portal_leche (cuenta_id, creado, frascos, total_ml) VALUES (?, ?, ?, ?)",
                   (c["id"], ahora(), json.dumps(mls), sum(mls)))
        db.commit()
        flash("✅ ¡Gracias! El equipo la va a recibir.")
        return redirect(url_for("mama.inicio"))
    return render_template("mama/cargar.html", c=c)


@mama.route("/turno", methods=["GET", "POST"])
def turno():
    c, r = requiere_mama()
    if r:
        return r
    if modalidad(c) != "donante":
        # Los turnos son para concretar una cita de donación: solo los piden las donantes.
        return redirect(url_for("mama.inicio"))
    if request.method == "POST":
        db = _get_db()
        frascos = request.form.get("frascos") if request.form.get("frascos") in CANT_FRASCOS_TURNO else None
        db.execute("INSERT INTO portal_turnos (cuenta_id, creado, frascos, comentario) VALUES (?, ?, ?, ?)",
                   (c["id"], ahora(), frascos, (request.form.get("comentario") or "").strip()[:300] or None))
        db.commit()
        flash("📅 Pedido enviado. El centro te confirma el día y la hora por acá.")
        return redirect(url_for("mama.inicio"))
    return render_template("mama/turno.html", c=c, opciones=CANT_FRASCOS_TURNO)


@mama.route("/consulta", methods=["GET", "POST"])
def consulta():
    c, r = requiere_mama()
    if r:
        return r
    if request.method == "POST":
        texto = (request.form.get("texto") or "").strip()[:MAX_TEXTO]
        tipo = request.form.get("tipo") if request.form.get("tipo") in TIPOS_CONSULTA else TIPOS_CONSULTA[1]
        if not texto:
            flash("Escribí tu mensaje.", "error")
            return redirect(url_for("mama.consulta"))
        db = _get_db()
        kid = db.execute("INSERT INTO portal_consultas (cuenta_id, tipo, creado, actualizado) VALUES (?, ?, ?, ?)",
                         (c["id"], tipo, ahora(), ahora())).lastrowid
        db.execute("INSERT INTO portal_mensajes (consulta_id, de, texto, creado) VALUES (?, 'madre', ?, ?)", (kid, texto, ahora()))
        db.commit()
        # Cada consulta escrita abre su conversación con el centro.
        return redirect(url_for("mama.conversacion", kid=kid, nueva=1))
    return render_template("mama/consulta.html", c=c, tipos=TIPOS_CONSULTA)


@mama.route("/consulta/<int:kid>", methods=["GET", "POST"])
def conversacion(kid):
    c, r = requiere_mama()
    if r:
        return r
    db = _get_db()
    k = db.execute("SELECT * FROM portal_consultas WHERE id = ? AND cuenta_id = ?", (kid, c["id"])).fetchone()
    if k is None:
        abort(404)
    if request.method == "POST":
        texto = (request.form.get("texto") or "").strip()[:MAX_TEXTO]
        if texto:
            db.execute("INSERT INTO portal_mensajes (consulta_id, de, texto, creado) VALUES (?, 'madre', ?, ?)", (kid, texto, ahora()))
            db.execute("UPDATE portal_consultas SET actualizado = ? WHERE id = ?", (ahora(), kid))
            db.commit()
        return redirect(url_for("mama.conversacion", kid=kid) + "#fin")
    mensajes = db.execute("SELECT m.*, u.nombre AS usuario_nombre FROM portal_mensajes m LEFT JOIN usuarios u ON u.id = m.usuario_id "
                          "WHERE m.consulta_id = ? ORDER BY m.id", (kid,)).fetchall()
    return render_template("mama/conversacion.html", c=c, k=k, mensajes=mensajes, texto_fecha=texto_fecha,
                           nueva=bool(request.args.get("nueva")))


# ---------------- Bandeja del equipo ----------------

def _vincular_por_dni(db):
    """Une las cuentas sin ficha con la ficha de Madres donantes que tenga el mismo DNI."""
    for c in db.execute("SELECT id, dni FROM cuentas_madres WHERE madre_id IS NULL").fetchall():
        m = db.execute("SELECT id FROM madres WHERE REPLACE(REPLACE(dni, '.', ''), ' ', '') = ?", (c["dni"],)).fetchone()
        if m:
            db.execute("UPDATE cuentas_madres SET madre_id = ? WHERE id = ?", (m["id"], c["id"]))
    db.commit()


@equipo.route("/portal")
def bandeja():
    db = _get_db()
    _vincular_por_dni(db)
    base = ("SELECT x.*, c.nombre, c.apellido, c.dni, c.madre_id, COALESCE(m.modalidad, c.modalidad) AS modalidad, u.nombre AS usuario_nombre "
            "FROM {t} x JOIN cuentas_madres c ON c.id = x.cuenta_id LEFT JOIN madres m ON m.id = c.madre_id "
            "LEFT JOIN usuarios u ON u.id = x.{u} ")
    leche = db.execute(base.format(t="portal_leche", u="recibido_usuario_id") +
                       "WHERE x.recibido IS NULL OR x.recibido >= ? ORDER BY x.recibido IS NOT NULL, x.id DESC",
                       (datetime.now().strftime("%Y-%m-%d"),)).fetchall()
    leche = [{**dict(x), "frascos_l": json.loads(x["frascos"])} for x in leche]
    turnos = db.execute(base.format(t="portal_turnos", u="asignado_usuario_id") +
                        "WHERE x.asignado IS NULL OR x.asignado >= ? ORDER BY x.asignado IS NOT NULL, x.id DESC",
                        (datetime.now().strftime("%Y-%m-%d"),)).fetchall()
    registros = db.execute("SELECT c.*, u.nombre AS usuario_nombre FROM cuentas_madres c LEFT JOIN usuarios u ON u.id = c.revisado_usuario_id "
                           "WHERE c.revisado IS NULL OR c.revisado >= ? ORDER BY c.revisado IS NOT NULL, c.id DESC",
                           (datetime.now().strftime("%Y-%m-%d"),)).fetchall()
    consultas = []
    for k in db.execute("SELECT k.*, c.nombre, c.apellido, c.madre_id, COALESCE(m.modalidad, c.modalidad) AS modalidad FROM portal_consultas k "
                        "JOIN cuentas_madres c ON c.id = k.cuenta_id LEFT JOIN madres m ON m.id = c.madre_id "
                        "ORDER BY k.actualizado DESC LIMIT 40").fetchall():
        msgs = db.execute("SELECT m.*, u.nombre AS usuario_nombre FROM portal_mensajes m LEFT JOIN usuarios u ON u.id = m.usuario_id "
                          "WHERE m.consulta_id = ? ORDER BY m.id", (k["id"],)).fetchall()
        consultas.append({"k": k, "msgs": msgs, "pendiente": bool(msgs) and msgs[-1]["de"] == "madre"})
    consultas.sort(key=lambda x: not x["pendiente"])
    url_qr = url_for("mama.bienvenida", qr=1, _external=True)
    qr = segno.make(url_qr, error="m").svg_inline(scale=4, border=2, dark="#2b2440", omitsize=True)
    cifras = {"leche": sum(1 for x in leche if not x["recibido"]), "registros": sum(1 for x in registros if not x["revisado"]),
              "turnos": sum(1 for x in turnos if not x["asignado"]), "consultas": sum(1 for x in consultas if x["pendiente"])}
    return render_template("portal.html", leche=leche, turnos=turnos, registros=registros, consultas=consultas, qr=qr, url_qr=url_qr,
                           cifras=cifras, ubicaciones=frio.opciones_ubicacion(db), texto_fecha=texto_fecha, texto_turno=texto_turno,
                           abrir=request.args.get("abrir", type=int), hoy=datetime.now().strftime("%Y-%m-%d"))


@equipo.route("/portal/qr")
def cartel_qr():
    url_qr = url_for("mama.bienvenida", qr=1, _external=True)
    qr = segno.make(url_qr, error="m").svg_inline(scale=10, border=2, dark="#2b2440", omitsize=True)
    return render_template("portal_qr.html", qr=qr, url_qr=url_qr)


@equipo.route("/portal/leche/<int:lid>/recibir", methods=["POST"])
def recibir(lid):
    db = _get_db()
    x = db.execute("SELECT p.*, c.madre_id FROM portal_leche p JOIN cuentas_madres c ON c.id = p.cuenta_id WHERE p.id = ?", (lid,)).fetchone()
    if x is None:
        abort(404)
    if not x["recibido"]:
        db.execute("UPDATE portal_leche SET recibido = ?, recibido_usuario_id = ? WHERE id = ?", (ahora(), _usuario_id_actual(), lid))
        ubic = (request.form.get("ubicacion") or "").strip()[:60] or None
        if x["madre_id"]:
            # Cada frasco queda en la ficha como extracción hecha en su casa y guardada donde se eligió.
            for ml in json.loads(x["frascos"]):
                db.execute("INSERT INTO extracciones (madre_id, fecha_hora, tipo, cantidad_ml, caracteristicas, usuario_id, "
                           "lugar_extraccion, ubicacion) VALUES (?, ?, 'extraccion', ?, ?, ?, 'domicilio', ?)",
                           (x["madre_id"], x["creado"], ml, "Cargada por la mamá en CENLAC Mamá", _usuario_id_actual(), ubic))
        db.commit()
        flash("Leche recibida. La mamá ve «Recibida por " + nombre_usuario(db, _usuario_id_actual()) + "»." +
              ("" if x["madre_id"] else " Todavía no tiene ficha: los frascos no pasan a Cadena de frío."))
    return redirect(url_for("portal.bandeja") + "#leche")


@equipo.route("/portal/registro/<int:cid>/revisado", methods=["POST"])
def revisado(cid):
    db = _get_db()
    db.execute("UPDATE cuentas_madres SET revisado = ?, revisado_usuario_id = ? WHERE id = ?", (ahora(), _usuario_id_actual(), cid))
    db.commit()
    return redirect(url_for("portal.bandeja") + "#registros")


@equipo.route("/portal/turno/<int:tid>/asignar", methods=["POST"])
def asignar_turno(tid):
    db = _get_db()
    try:
        fh = datetime.strptime(f"{request.form.get('fecha')} {request.form.get('hora')}", "%Y-%m-%d %H:%M").strftime(FMT)
    except ValueError:
        flash("Elegí el día y la hora del turno.", "error")
        return redirect(url_for("portal.bandeja", abrir=tid) + "#turnos")
    db.execute("UPDATE portal_turnos SET asignado = ?, asignado_usuario_id = ? WHERE id = ?", (fh, _usuario_id_actual(), tid))
    db.commit()
    flash(f"Turno confirmado: {texto_turno(fh)}. La mamá lo ve en su app.")
    return redirect(url_for("portal.bandeja") + "#turnos")


@equipo.route("/portal/consulta/<int:kid>/responder", methods=["POST"])
def responder(kid):
    db = _get_db()
    if db.execute("SELECT 1 FROM portal_consultas WHERE id = ?", (kid,)).fetchone() is None:
        abort(404)
    texto = (request.form.get("texto") or "").strip()[:MAX_TEXTO]
    if texto:
        db.execute("INSERT INTO portal_mensajes (consulta_id, de, texto, creado, usuario_id) VALUES (?, 'centro', ?, ?, ?)",
                   (kid, texto, ahora(), _usuario_id_actual()))
        db.execute("UPDATE portal_consultas SET actualizado = ? WHERE id = ?", (ahora(), kid))
        db.commit()
        flash("Respuesta enviada: la mamá la ve en su conversación.")
    return redirect(url_for("portal.bandeja") + f"#consulta-{kid}")
