"""Cadena de frío, envíos y recepción de leche pasteurizada (pedidos de Sergio, 22/12 a 30/12).

- Cadena de frío: control de temperatura del freezer y la heladera a las 08:00, 14:00 y 19:50 (se pueden agregar
  equipos o cambiarles el nombre) y abajo el listado de la leche guardada, para leer rápido.
- Generar lote: cada frasco donado se convierte en un lote con N° = donante-DOM/CRLH-ddmmaa-hhmm-ml, sale del listado
  y pasa a Envíos. El centro NO pasteuriza: solo almacena y envía al banco de leche de General Roca.
- Envíos: lotes con QR, "Registrar envío" (queda también como actividad "Envío de leche") e impresión de rótulos de
  4,5 × 2,5 cm por tiquetera o en hoja A4 (4 × 10 = 40 por hoja).
- Recepción: la leche vuelve pasteurizada solo con los datos del rótulo del banco (FRASCO/LOTE, Cal/litro, acidez,
  tipo de leche, volumen, fecha de procesado, freezado hasta). Se carga una ficha por frasco; los frascos quedan en el
  freezer y se ofrecen al cargar la fracción de cada dosis en Preparaciones.
"""
import calendar
from datetime import date, datetime, timedelta

import segno
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

ESQUEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS equipos_frio (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre TEXT NOT NULL,
    clase TEXT NOT NULL CHECK (clase IN ('freezer', 'heladera')),
    minimo REAL NOT NULL,
    maximo REAL NOT NULL,
    estantes INTEGER NOT NULL DEFAULT 3,
    activo INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS controles_temperatura (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    equipo_id INTEGER NOT NULL REFERENCES equipos_frio(id) ON DELETE CASCADE,
    fecha TEXT NOT NULL,
    turno TEXT NOT NULL,
    temperatura REAL NOT NULL,
    minima REAL,
    maxima REAL,
    puerta_ok INTEGER NOT NULL DEFAULT 1,
    accion TEXT,
    observaciones TEXT,
    registrado TEXT NOT NULL,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    UNIQUE (equipo_id, fecha, turno)
);
CREATE TABLE IF NOT EXISTS lotes_envio (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL,
    extraccion_id INTEGER REFERENCES extracciones(id) ON DELETE SET NULL,
    madre_id INTEGER REFERENCES madres(id) ON DELETE SET NULL,
    ml REAL,
    ubicacion TEXT,
    creado TEXT NOT NULL,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    destino TEXT,
    enviado TEXT,
    enviado_usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS llegadas_pasteurizada (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    desde TEXT NOT NULL,
    fecha_hora TEXT NOT NULL,
    temperatura REAL,
    frascos INTEGER NOT NULL,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS frascos_pasteurizados (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    llegada_id INTEGER NOT NULL REFERENCES llegadas_pasteurizada(id) ON DELETE CASCADE,
    lote TEXT NOT NULL,
    cal_litro REAL,
    acidez REAL,
    tipo_leche TEXT,
    ml REAL NOT NULL,
    procesado TEXT,
    vence TEXT,
    observaciones TEXT,
    ubicacion TEXT,
    salida TEXT
);
"""
# Columnas nuevas de extracciones: dónde se extrajo, dónde se guardó y cuándo dejó de estar guardada.
COLUMNAS_EXTRACCIONES = (("lugar_extraccion", "TEXT"), ("ubicacion", "TEXT"), ("salida", "TEXT"), ("lote_envio_id", "INTEGER"))
EQUIPOS_INICIALES = (("Freezer", "freezer", -30, -15), ("Heladera", "heladera", 2, 8))
TURNOS = ("08:00", "14:00", "19:50")
DESTINO = "Banco de leche de General Roca"
LUGARES = {"centro": "En el centro (CRLH)", "domicilio": "En su casa (DOM)"}
TIPOS_PASTEURIZADA = ("Calostro", "Transición", "Madura")
MESES_VENCE = 6
FMT = "%Y-%m-%d %H:%M"

bp = Blueprint("frio", __name__)
_get_db = None
_usuario_id_actual = None


def iniciar(app, get_db, usuario_id_actual):
    global _get_db, _usuario_id_actual
    _get_db, _usuario_id_actual = get_db, usuario_id_actual
    app.register_blueprint(bp)


def migrar_sqlite(db):
    db.executescript(ESQUEMA_SQLITE)
    existentes = {fila[1] for fila in db.execute("PRAGMA table_info(extracciones)")}
    for col, tipo in COLUMNAS_EXTRACCIONES:
        if col not in existentes:
            db.execute(f"ALTER TABLE extracciones ADD COLUMN {col} {tipo}")
    sembrar_equipos(db)


def sembrar_equipos(db):
    if db.execute("SELECT COUNT(*) FROM equipos_frio").fetchone()[0] == 0:
        for nombre, clase, mn, mx in EQUIPOS_INICIALES:
            db.execute("INSERT INTO equipos_frio (nombre, clase, minimo, maximo) VALUES (?, ?, ?, ?)", (nombre, clase, mn, mx))
        db.commit()


def _num(texto, minimo=-80.0, maximo=80.0):
    try:
        v = float((texto or "").strip().replace(",", "."))
    except ValueError:
        return None
    return v if minimo <= v <= maximo else None


def equipos(db, todos=False):
    return db.execute("SELECT * FROM equipos_frio" + ("" if todos else " WHERE activo = 1") + " ORDER BY id").fetchall()


def opciones_ubicacion(db):
    """[(valor, texto)] para elegir dónde se guarda un frasco: cada equipo y cada estante."""
    salida = []
    for e in equipos(db):
        for n in range(1, (e["estantes"] or 1) + 1):
            salida.append((f"{e['nombre']} · estante {n}", f"{'🧊' if e['clase'] == 'freezer' else '❄️'} {e['nombre']} · estante {n}"))
    return salida


def fuera_de_rango(equipo, temp):
    return temp is not None and not equipo["minimo"] <= temp <= equipo["maximo"]


def codigo_lote(madre_id, lugar, fecha_hora, ml):
    """N° de lote (formato pedido el 10/12): donante-DOM/CRLH-ddmmaa-hhmm-ml."""
    try:
        fh = datetime.strptime(fecha_hora, FMT)
    except (TypeError, ValueError):
        fh = datetime.now()
    return f"{madre_id:03d}-{'DOM' if lugar == 'domicilio' else 'CRLH'}-{fh:%d%m%y}-{fh:%H%M}-{ml or 0:g}"


def texto_qr(lote):
    fh = (lote["fecha_hora"] or "")
    try:
        fh = datetime.strptime(fh, FMT).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        pass
    return "\n".join([
        "CENLAC - Centro de Lactancia N 10",
        f"Lote {lote['codigo']}",
        f"Donante N {lote['madre_id']}: {lote['apellido']}, {lote['nombre']}",
        "Leche humana cruda donada",
        f"Extraccion {fh}",
        f"{lote['ml'] or 0:g} ml",
        f"Guardado en {lote['ubicacion'] or '-'}",
    ])


def svg_qr(texto, escala=3):
    return segno.make(texto, error="l").svg_inline(scale=escala, border=1, dark="#2b2440", omitsize=True)


def sumar_meses(d, meses):
    m = d.month - 1 + meses
    a, m = d.year + m // 12, m % 12 + 1
    return date(a, m, min(d.day, calendar.monthrange(a, m)[1]))


def almacenada(db):
    """Leche guardada en el freezer o la heladera (extracciones con ubicación y sin salida) + frascos pasteurizados."""
    filas = db.execute(
        "SELECT x.id, x.fecha_hora, x.cantidad_ml, x.tipo_leche, x.ubicacion, x.lugar_extraccion, m.id AS madre_id, "
        "m.nombre, m.apellido, m.modalidad FROM extracciones x JOIN madres m ON m.id = x.madre_id "
        "WHERE x.ubicacion IS NOT NULL AND x.ubicacion != '' AND x.salida IS NULL AND x.lote_envio_id IS NULL "
        "ORDER BY x.fecha_hora").fetchall()
    past = db.execute("SELECT f.*, l.desde FROM frascos_pasteurizados f JOIN llegadas_pasteurizada l ON l.id = f.llegada_id "
                      "WHERE f.salida IS NULL ORDER BY f.vence, f.id").fetchall()
    return filas, past


# ---------- Cadena de frío ----------

@bp.route("/frio")
def pantalla():
    db = _get_db()
    hoy = date.today().isoformat()
    eqs = equipos(db)
    controles = {(c["equipo_id"], c["turno"]): c for c in db.execute(
        "SELECT c.*, u.nombre AS usuario_nombre FROM controles_temperatura c LEFT JOIN usuarios u ON u.id = c.usuario_id "
        "WHERE c.fecha = ?", (hoy,)).fetchall()}
    filas, past = almacenada(db)
    filtro = request.args.get("equipo") or ""
    if filtro:
        filas = [f for f in filas if (f["ubicacion"] or "").startswith(filtro)]
        past = [f for f in past if (f["ubicacion"] or "").startswith(filtro)]
    ahora = datetime.now().strftime("%H:%M")
    return render_template("frio.html", equipos=eqs, todos=equipos(db, True), controles=controles, turnos=TURNOS,
                           filas=filas, past=past, filtro=filtro, hoy=hoy, ahora=ahora, fuera=fuera_de_rango,
                           abrir=request.args.get("control") or "", total_ml=sum(f["cantidad_ml"] or 0 for f in filas) +
                           sum(f["ml"] or 0 for f in past))


@bp.route("/frio/control", methods=["POST"])
def control():
    db = _get_db()
    f = request.form
    eq = db.execute("SELECT * FROM equipos_frio WHERE id = ?", (f.get("equipo_id", type=int),)).fetchone()
    turno = f.get("turno") or ""
    if eq is None or turno not in TURNOS:
        abort(404)
    temp = _num(f.get("temperatura"))
    if temp is None:
        flash("Escriba la temperatura que marca el termómetro (por ejemplo −18 o 4).", "error")
        return redirect(url_for("frio.pantalla", control=f"{eq['id']}-{turno}") + "#temperaturas")
    accion = (f.get("accion") or "").strip()
    if fuera_de_rango(eq, temp) and not accion:
        flash(f"{eq['nombre']}: {temp:g} °C está fuera de rango ({eq['minimo']:g} a {eq['maximo']:g} °C). "
              "Escriba qué se hizo (acción correctiva) para poder guardar.", "error")
        return redirect(url_for("frio.pantalla", control=f"{eq['id']}-{turno}", t=f"{temp:g}") + "#temperaturas")
    fecha = date.today().isoformat()
    datos = (temp, _num(f.get("minima")), _num(f.get("maxima")), 0 if f.get("puerta") == "no" else 1, accion or None,
             (f.get("observaciones") or "").strip() or None, datetime.now().strftime(FMT), _usuario_id_actual())
    previo = db.execute("SELECT id FROM controles_temperatura WHERE equipo_id = ? AND fecha = ? AND turno = ?",
                        (eq["id"], fecha, turno)).fetchone()
    if previo:
        db.execute("UPDATE controles_temperatura SET temperatura = ?, minima = ?, maxima = ?, puerta_ok = ?, accion = ?, "
                   "observaciones = ?, registrado = ?, usuario_id = ? WHERE id = ?", (*datos, previo["id"]))
    else:
        db.execute("INSERT INTO controles_temperatura (temperatura, minima, maxima, puerta_ok, accion, observaciones, registrado, "
                   "usuario_id, equipo_id, fecha, turno) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (*datos, eq["id"], fecha, turno))
    db.commit()
    flash(f"{eq['nombre']} {turno}: {temp:g} °C registrado.")
    return redirect(url_for("frio.pantalla") + "#temperaturas")


@bp.route("/frio/equipo", methods=["POST"])
def equipo():
    """Agregar un equipo o cambiarle el nombre, el rango o los estantes."""
    db = _get_db()
    f = request.form
    nombre = (f.get("nombre") or "").strip()[:40]
    clase = f.get("clase") if f.get("clase") in ("freezer", "heladera") else "heladera"
    mn, mx = _num(f.get("minimo")), _num(f.get("maximo"))
    estantes = f.get("estantes", type=int) or 3
    if not nombre or mn is None or mx is None or mn >= mx or not 1 <= estantes <= 10:
        flash("Complete el nombre y un rango válido (mínimo menor que máximo).", "error")
        return redirect(url_for("frio.pantalla") + "#equipos")
    eid = f.get("id", type=int)
    if eid:
        db.execute("UPDATE equipos_frio SET nombre = ?, clase = ?, minimo = ?, maximo = ?, estantes = ?, activo = ? WHERE id = ?",
                   (nombre, clase, mn, mx, estantes, 0 if f.get("baja") else 1, eid))
    else:
        db.execute("INSERT INTO equipos_frio (nombre, clase, minimo, maximo, estantes) VALUES (?, ?, ?, ?, ?)",
                   (nombre, clase, mn, mx, estantes))
    db.commit()
    flash("Equipo guardado.")
    return redirect(url_for("frio.pantalla") + "#equipos")


@bp.route("/frio/planilla")
def planilla():
    db = _get_db()
    mes = request.args.get("mes") or date.today().strftime("%Y-%m")
    try:
        primero = date.fromisoformat(mes + "-01")
    except ValueError:
        primero = date.today().replace(day=1)
    dias = [primero + timedelta(days=i) for i in range(calendar.monthrange(primero.year, primero.month)[1])]
    eqs = equipos(db, True)
    datos = {(c["equipo_id"], c["fecha"], c["turno"]): c for c in db.execute(
        "SELECT * FROM controles_temperatura WHERE fecha >= ? AND fecha <= ?", (dias[0].isoformat(), dias[-1].isoformat())).fetchall()}
    anterior = (primero - timedelta(days=1)).strftime("%Y-%m")
    siguiente = (dias[-1] + timedelta(days=1)).strftime("%Y-%m")
    return render_template("frio_planilla.html", dias=dias, equipos=eqs, datos=datos, turnos=TURNOS, mes=primero,
                           anterior=anterior, siguiente=siguiente, hoy=date.today(), fuera=fuera_de_rango)


@bp.route("/frio/<int:ext_id>/lote", methods=["POST"])
def generar_lote(ext_id):
    db = _get_db()
    x = db.execute("SELECT x.*, m.modalidad FROM extracciones x JOIN madres m ON m.id = x.madre_id WHERE x.id = ?", (ext_id,)).fetchone()
    if x is None:
        abort(404)
    if x["lote_envio_id"]:
        return redirect(url_for("frio.envios") + f"#lote-{x['lote_envio_id']}")
    codigo = codigo_lote(x["madre_id"], x["lugar_extraccion"], x["fecha_hora"], x["cantidad_ml"])
    lid = db.execute("INSERT INTO lotes_envio (codigo, extraccion_id, madre_id, ml, ubicacion, creado, usuario_id, destino) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (codigo, x["id"], x["madre_id"], x["cantidad_ml"], x["ubicacion"],
                                                         datetime.now().strftime(FMT), _usuario_id_actual(), DESTINO)).lastrowid
    db.execute("UPDATE extracciones SET lote_envio_id = ? WHERE id = ?", (lid, x["id"]))
    db.commit()
    flash(f"Lote {codigo} generado. Ya está en Envíos, listo para enviar.")
    return redirect(url_for("frio.envios") + f"#lote-{lid}")


@bp.route("/frio/<int:ext_id>/usada", methods=["POST"])
def marcar_usada(ext_id):
    """Leche para su propio bebé que ya se usó (o se retiró): sale del listado."""
    db = _get_db()
    db.execute("UPDATE extracciones SET salida = ? WHERE id = ? AND salida IS NULL", (datetime.now().strftime(FMT), ext_id))
    db.commit()
    flash("Listo: el frasco salió del listado de leche guardada.")
    return redirect(url_for("frio.pantalla") + "#almacenada")


# ---------- Envíos ----------

def _lotes(db, ids=None, pendientes=False):
    sql = ("SELECT l.*, m.nombre, m.apellido, x.fecha_hora, x.tipo_leche, u.nombre AS envio_nombre FROM lotes_envio l "
           "LEFT JOIN madres m ON m.id = l.madre_id LEFT JOIN extracciones x ON x.id = l.extraccion_id "
           "LEFT JOIN usuarios u ON u.id = l.enviado_usuario_id")
    params = []
    if ids:
        sql += f" WHERE l.id IN ({', '.join('?' * len(ids))})"
        params = list(ids)
    elif pendientes:
        sql += " WHERE l.enviado IS NULL"
    return db.execute(sql + " ORDER BY l.enviado IS NOT NULL, l.id DESC", params).fetchall()


@bp.route("/envios")
def envios():
    db = _get_db()
    desde = (date.today() - timedelta(days=60)).isoformat()
    lotes = [l for l in _lotes(db) if not l["enviado"] or l["enviado"] >= desde]
    qrs = {l["id"]: svg_qr(texto_qr(l), 2) for l in lotes}
    return render_template("envios.html", lotes=lotes, qrs=qrs, destino=DESTINO,
                           pendientes=sum(1 for l in lotes if not l["enviado"]))


@bp.route("/envios/<int:lote_id>/enviar", methods=["POST"])
def registrar_envio(lote_id):
    db = _get_db()
    l = db.execute("SELECT * FROM lotes_envio WHERE id = ?", (lote_id,)).fetchone()
    if l is None:
        abort(404)
    if not l["enviado"]:
        ahora = datetime.now().strftime(FMT)
        destino = (request.form.get("destino") or "").strip()[:80] or l["destino"] or DESTINO
        db.execute("UPDATE lotes_envio SET enviado = ?, enviado_usuario_id = ?, destino = ? WHERE id = ?",
                   (ahora, _usuario_id_actual(), destino, lote_id))
        # También queda como actividad "Envío de leche", para las estadísticas y el cierre mensual de siempre.
        db.execute("INSERT INTO actividades (fecha_hora, tipo, descripcion, lugar, cantidad_ml, frascos, lote, usuario_id) "
                   "VALUES (?, 'envio_leche', ?, ?, ?, 1, ?, ?)",
                   (ahora, "Envío registrado desde Envíos", destino, l["ml"], l["codigo"], _usuario_id_actual()))
        db.commit()
        flash(f"Envío del lote {l['codigo']} registrado.")
    return redirect(url_for("frio.envios") + f"#lote-{lote_id}")


@bp.route("/envios/rotulos")
def rotulos():
    """Rótulos de 4,5 × 2,5 cm: uno por página (tiquetera) o 40 por hoja A4."""
    db = _get_db()
    formato = "tiquetera" if request.args.get("formato") == "tiquetera" else "a4"
    ids = [int(x) for x in (request.args.get("ids") or "").split(",") if x.isdigit()][:400]
    lotes = _lotes(db, ids=ids) if ids else _lotes(db, pendientes=True)
    qrs = {l["id"]: svg_qr(texto_qr(l), 2) for l in lotes}
    return render_template("rotulos.html", lotes=lotes, qrs=qrs, formato=formato)


# ---------- Recepción de leche pasteurizada ----------

@bp.route("/recepcion", methods=["GET", "POST"])
def recepcion():
    db = _get_db()
    if request.method == "POST":
        f = request.form
        errores = []
        desde = (f.get("desde") or "").strip()[:80] or DESTINO
        try:
            fh = datetime.strptime(f"{f.get('fecha')} {f.get('hora')}", "%Y-%m-%d %H:%M").strftime(FMT)
        except ValueError:
            errores.append("Indique la fecha y la hora de llegada.")
        temp = _num(f.get("temperatura")) if (f.get("temperatura") or "").strip() else None
        frascos = []
        lotes, mls = f.getlist("lote"), f.getlist("ml")
        for i, lote in enumerate(lotes):
            lote = (lote or "").strip()[:60]
            if not lote:
                continue
            ml = _num(mls[i] if i < len(mls) else "", 1, 1000)
            if ml is None:
                errores.append(f"Frasco {lote}: falta el volumen en ml.")
                continue
            proc = (f.getlist("procesado")[i] if i < len(f.getlist("procesado")) else "") or ""
            vence = (f.getlist("vence")[i] if i < len(f.getlist("vence")) else "") or ""
            try:
                proc_d = date.fromisoformat(proc) if proc else None
            except ValueError:
                proc_d = None
            if not vence and proc_d:
                vence = sumar_meses(proc_d, MESES_VENCE).isoformat()
            g = lambda campo: (f.getlist(campo)[i] if i < len(f.getlist(campo)) else "").strip()
            frascos.append((lote, _num(g("cal_litro"), 0, 2000), _num(g("acidez"), 0, 50), g("tipo_leche")[:20] or None, ml,
                            proc or None, vence or None, g("observaciones")[:200] or None, g("ubicacion")[:60] or None))
        if not frascos and not errores:
            errores.append("Cargue al menos un frasco con su N° de lote (FRASCO/LOTE del rótulo).")
        if errores:
            for e in errores:
                flash(e, "error")
            return redirect(url_for("frio.recepcion") + "#nueva")
        lid = db.execute("INSERT INTO llegadas_pasteurizada (desde, fecha_hora, temperatura, frascos, usuario_id) VALUES (?, ?, ?, ?, ?)",
                         (desde, fh, temp, len(frascos), _usuario_id_actual())).lastrowid
        for fr in frascos:
            db.execute("INSERT INTO frascos_pasteurizados (llegada_id, lote, cal_litro, acidez, tipo_leche, ml, procesado, vence, "
                       "observaciones, ubicacion) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (lid, *fr))
        db.execute("INSERT INTO actividades (fecha_hora, tipo, descripcion, lugar, cantidad_ml, frascos, lote, usuario_id) "
                   "VALUES (?, 'recepcion_leche', ?, ?, ?, ?, ?, ?)",
                   (fh, "Recepción de leche pasteurizada", desde, sum(x[4] for x in frascos), len(frascos),
                    ", ".join(x[0] for x in frascos)[:200], _usuario_id_actual()))
        db.commit()
        flash(f"Ingreso registrado: {len(frascos)} frasco{'s' if len(frascos) > 1 else ''} de leche pasteurizada. "
              "Ya figuran en Cadena de frío y se pueden elegir en Preparaciones.")
        return redirect(url_for("frio.recepcion") + "#stock")
    llegadas = db.execute("SELECT l.*, u.nombre AS usuario_nombre FROM llegadas_pasteurizada l LEFT JOIN usuarios u ON u.id = l.usuario_id "
                          "ORDER BY l.fecha_hora DESC LIMIT 15").fetchall()
    stock = db.execute("SELECT * FROM frascos_pasteurizados WHERE salida IS NULL ORDER BY vence, id").fetchall()
    ahora = datetime.now()
    return render_template("recepcion.html", llegadas=llegadas, stock=stock, destino=DESTINO, tipos=TIPOS_PASTEURIZADA,
                           hoy=ahora.date().isoformat(), hora=ahora.strftime("%H:%M"), ubicaciones=opciones_ubicacion(db),
                           hoy_d=ahora.date())


@bp.route("/recepcion/frasco/<int:fid>/salida", methods=["POST"])
def salida_frasco(fid):
    db = _get_db()
    motivo = "descartado" if request.form.get("motivo") == "descartado" else "usado"
    db.execute("UPDATE frascos_pasteurizados SET salida = ? WHERE id = ? AND salida IS NULL",
               (f"{datetime.now().strftime(FMT)} {motivo}", fid))
    db.commit()
    flash("El frasco salió del stock.")
    return redirect(request.form.get("volver") if (request.form.get("volver") or "").startswith("/") else url_for("frio.recepcion") + "#stock")


def lotes_pasteurizados(db):
    """N° de lote de los frascos pasteurizados en stock (para elegir al fraccionar)."""
    return [(f["lote"], f["ml"], f["tipo_leche"]) for f in db.execute(
        "SELECT lote, ml, tipo_leche FROM frascos_pasteurizados WHERE salida IS NULL ORDER BY vence, id").fetchall()]
