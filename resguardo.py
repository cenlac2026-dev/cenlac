"""Resguardo mensual en Excel: todos los datos cargados en CENLAC en un mes, en un solo archivo.

El archivo se llama "Resguardo <Mes> <Año>.xlsx" (por ejemplo "Resguardo Noviembre 2026.xlsx") y tiene
una hoja por tipo de dato, con encabezados en español:

- Resumen: qué contiene cada hoja y cuántas filas tiene.
- Madres y Bebés: el listado COMPLETO de madres (no solo las del mes), con sus datos, el padre, los factores
  de riesgo, el consentimiento y el alta; y sus bebés. Una columna indica si la madre se registró en el mes.
- Extracciones, Preparaciones, Entregas de dosis, Otras actividades, Controles de bebés y Altas: lo del mes.
- Actividad por agente: cuántos registros cargó cada usuario en el mes, por tarea.
- Movimientos: quién hizo qué y cuándo (lo que la app guarda de los últimos 60 días).
- Usuarios: el equipo (sin contraseñas).

Las preparaciones eliminadas también figuran, marcadas como eliminadas, igual que las reemplazadas por una
indicación nueva. Contiene datos personales y de salud: guardarlo en un lugar seguro y no compartirlo.
"""
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import cierre

LAVANDA = "715AB8"
FONDO_ENCABEZADO = PatternFill("solid", fgColor=LAVANDA)
FONDO_ELIMINADA = PatternFill("solid", fgColor="F8D7DA")
LETRA_ENCABEZADO = Font(bold=True, color="FFFFFF")
SITUACIONES = {"internada": "Internada", "domicilio": "En domicilio"}
MODALIDADES = {"donante": "Donante", "extraccion": "Solo extracción"}
INTERNACIONES = {"conjunta": "Internación conjunta", "neonatologia": "Neonatología"}
TIPOS_EXTRACCION = {"extraccion": "Extracción", "estimulo": "Estímulo"}
ESTADOS_DOSIS = {"entregada": "Entregada", "devuelta": "Devuelta", "vencida": "Vencida"}
SEXOS = {"F": "Femenino", "M": "Masculino", "f": "Femenino", "m": "Masculino"}


def nombre_archivo(anio, mes):
    return f"Resguardo {cierre.MESES[mes - 1].capitalize()} {anio}.xlsx"


def _fecha(valor):
    """Texto de la base ("2026-11-03", "2026-11-03 10:15" o con segundos) -> fecha de Excel."""
    if not valor:
        return None
    texto = str(valor).strip().replace("T", " ")
    for formato, largo in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(texto[:largo], formato)
        except ValueError:
            continue
    return texto


def _sino(valor):
    return "Sí" if valor else "No"


def _agentes(nombres, fila):
    lista = [nombres.get(fila[c]) for c in ("usuario_id", "agente2_id", "agente3_id") if fila.get(c) is not None]
    return ", ".join(n for n in lista if n) or ("Sin usuario" if fila.get("usuario_id") is None else "")


def _hoja(libro, titulo, descripcion, columnas, filas, marcar=None):
    """columnas: [(encabezado, función que recibe la fila y devuelve el valor, ancho[, formato de Excel])]."""
    columnas = [tuple(c) + (None,) * (4 - len(c)) for c in columnas]  # el formato es opcional
    hoja = libro.create_sheet(titulo)
    hoja.append([descripcion])
    hoja["A1"].font = Font(italic=True, color="555555")
    hoja.append([c[0] for c in columnas])
    for i, (_, _, ancho, _) in enumerate(columnas, start=1):
        celda = hoja.cell(row=2, column=i)
        celda.fill, celda.font = FONDO_ENCABEZADO, LETRA_ENCABEZADO
        celda.alignment = Alignment(wrap_text=True, vertical="center")
        hoja.column_dimensions[get_column_letter(i)].width = ancho
    for fila in filas:
        hoja.append([c[1](fila) for c in columnas])
        n = hoja.max_row
        for i, (_, _, _, formato) in enumerate(columnas, start=1):
            if formato:
                hoja.cell(row=n, column=i).number_format = formato
        if marcar and marcar(fila):
            for i in range(1, len(columnas) + 1):
                hoja.cell(row=n, column=i).fill = FONDO_ELIMINADA
    hoja.freeze_panes = "A3"
    if filas:
        hoja.auto_filter.ref = f"A2:{get_column_letter(len(columnas))}{hoja.max_row}"
    return len(filas)


FECHA, FECHA_HORA, ML = "dd/mm/yyyy", "dd/mm/yyyy hh:mm", "#,##0.###"


def _col(encabezado, clave, ancho=16, formato=None, conv=None):
    if conv is None and formato in (FECHA, FECHA_HORA):
        conv = _fecha
    if conv is None:
        return (encabezado, lambda f: f.get(clave), ancho, formato)
    return (encabezado, lambda f: conv(f.get(clave)), ancho, formato)


def _dicts(db, sql, parametros=()):
    return [dict(zip(f.keys(), tuple(f))) for f in db.execute(sql, parametros)]


def generar_excel(db, anio, mes, tipos_leche, servicios, actividades, generado_por=""):
    """Devuelve los bytes del .xlsx con el resguardo del mes."""
    clave = "%d-%02d" % (anio, mes)
    titulo_mes = f"{cierre.MESES[mes - 1].capitalize()} {anio}"
    usuarios = _dicts(db, "SELECT id, usuario, nombre, rol, activo, creado, ultimo_ingreso FROM usuarios ORDER BY nombre")
    nombres = {u["id"]: u["nombre"] for u in usuarios}
    quien = lambda c: (lambda f: nombres.get(f.get(c), "Sin usuario" if f.get(c) is None else f"Usuario {f.get(c)}"))
    agentes = ("Agentes (cargó y acompañaron)", lambda f: _agentes(nombres, f), 30, None)
    cargo = ("Cargado por", quien("usuario_id"), 22, None)
    mes_ = lambda col: f"substr({col}, 1, 7) = ?"

    libro = Workbook()
    resumen = libro.active
    resumen.title = "Resumen"
    conteos = []

    # Madres (todas) con el padre.
    madres = _dicts(db, "SELECT m.*, p.nombre AS padre_nombre, p.apellido AS padre_apellido, p.edad AS padre_edad, "
                        "p.convive AS padre_convive, p.id AS padre_id FROM madres m LEFT JOIN padres p ON p.madre_id = m.id "
                        "ORDER BY m.apellido, m.nombre")
    datos_madre = {m["id"]: m for m in madres}
    n = _hoja(libro, "Madres", f"Listado completo de madres registradas en CENLAC (todas, no solo las de {titulo_mes}). "
              "La columna 'Registrada en el mes' indica las nuevas del mes.", [
        _col("N° (id)", "id", 8),
        _col("Apellido", "apellido", 18), _col("Nombre", "nombre", 18), _col("DNI", "dni", 12),
        _col("Fecha de nacimiento", "fecha_nacimiento", 13, FECHA), _col("Teléfono", "telefono", 15),
        _col("Dirección", "direccion", 26), _col("Barrio", "barrio", 16), _col("Localidad", "localidad", 16),
        _col("Tipo de madre", "modalidad", 15, conv=lambda v: MODALIDADES.get(v, v)),
        _col("Situación", "situacion", 13, conv=lambda v: SITUACIONES.get(v, v)),
        _col("Internación", "tipo_internacion", 18, conv=lambda v: INTERNACIONES.get(v, v)),
        _col("Factores de riesgo", "factores_riesgo", 28), _col("Patologías crónicas", "patologias_cronicas", 28),
        _col("Observaciones", "observaciones", 30),
        _col("Fecha de registro", "fecha_registro", 13, FECHA),
        ("Registrada en el mes", lambda f: _sino(str(f.get("fecha_registro") or "")[:7] == clave), 11, None),
        _col("Fecha de alta", "fecha_alta", 13, FECHA), _col("Observaciones del alta", "alta_observaciones", 28),
        ("Consentimiento cargado", lambda f: _sino(f.get("consentimiento_archivo")), 13, None),
        _col("Fecha del consentimiento", "consentimiento_fecha", 13, FECHA),
        _col("Consentimiento subido el", "consentimiento_subido", 16, FECHA_HORA),
        _col("Padre: nombre", "padre_nombre", 16), _col("Padre: apellido", "padre_apellido", 16),
        _col("Padre: edad", "padre_edad", 8),
        ("Padre: convive", lambda f: "" if f.get("padre_id") is None else _sino(f.get("padre_convive")), 10, None),
        cargo, agentes,
    ], madres)
    conteos.append(("Madres", n, "Listado completo de madres con datos personales, padre, riesgo, consentimiento y alta."))

    madre = lambda c: (lambda f: (datos_madre.get(f.get("madre_id")) or {}).get(c))
    bebes = _dicts(db, "SELECT * FROM bebes ORDER BY madre_id, id")
    n = _hoja(libro, "Bebés", "Bebés de todas las madres registradas.", [
        _col("N° (id)", "id", 8),
        ("Madre: apellido", madre("apellido"), 18), ("Madre: nombre", madre("nombre"), 18), ("Madre: DNI", madre("dni"), 12),
        _col("Nombre del bebé", "nombre", 18), _col("Apellido materno", "apellido_materno", 18),
        _col("Fecha de nacimiento", "fecha_nacimiento", 13, FECHA),
        _col("Sexo", "sexo", 10, conv=lambda v: SEXOS.get(v, v)),
        _col("EG semanas", "eg_semanas", 9), _col("EG días", "eg_dias", 8), _col("Peso al nacer (g)", "peso_nacimiento", 11),
        _col("Factores de riesgo", "factores_riesgo", 28), _col("Patologías crónicas", "patologias_cronicas", 28),
    ], bebes)
    conteos.append(("Bebés", n, "Bebés de todas las madres."))

    extracciones = _dicts(db, f"SELECT * FROM extracciones WHERE {mes_('fecha_hora')} ORDER BY fecha_hora, id", (clave,))
    n = _hoja(libro, "Extracciones", f"Extracciones y estímulos de {titulo_mes}.", [
        _col("N° (id)", "id", 8), _col("Fecha y hora", "fecha_hora", 16, FECHA_HORA),
        ("Madre: apellido", madre("apellido"), 18), ("Madre: nombre", madre("nombre"), 18), ("Madre: DNI", madre("dni"), 12),
        ("Tipo de madre", lambda f: MODALIDADES.get(madre("modalidad")(f), madre("modalidad")(f)), 15, None),
        _col("Tipo", "tipo", 11, conv=lambda v: TIPOS_EXTRACCION.get(v, v)),
        _col("Cantidad (ml)", "cantidad_ml", 11, ML),
        _col("Tipo de leche", "tipo_leche", 14, conv=lambda v: tipos_leche.get(v, v)),
        _col("Características", "caracteristicas", 30), cargo, agentes,
    ], extracciones)
    conteos.append(("Extracciones", n, f"Extracciones y estímulos de {titulo_mes}."))

    preparaciones = _dicts(db, f"SELECT * FROM preparaciones WHERE {mes_('fecha')} ORDER BY fecha, hora_entrega, id", (clave,))
    n = _hoja(libro, "Preparaciones", f"Preparaciones (indicaciones) de {titulo_mes}, incluidas las eliminadas "
              "(en rojo) y las reemplazadas por una indicación nueva.", [
        _col("N° (id)", "id", 8), _col("Fecha", "fecha", 12, FECHA), _col("Hora de entrega", "hora_entrega", 9),
        _col("Bebé: nombre", "bebe_nombre", 16), _col("Bebé: apellido", "bebe_apellido", 16),
        _col("Servicio", "servicio", 14, conv=lambda v: servicios.get(v, v)),
        _col("Tipo de preparado", "tipo_preparacion", 26), _col("Fortificador", "fortificador", 20),
        _col("Concentración", "concentracion", 18), _col("Fórmula especial", "formula_especial", 20),
        _col("Concentración o dilución", "especial_concentracion", 18), _col("Motivo (fórmula especial)", "especial_detalle", 22),
        _col("2º preparado", "tipo_preparacion2", 22), _col("ml del 2º preparado", "dosis_ml2", 10, ML),
        _col("Forma (dos preparados)", "forma_dos", 14),
        _col("Dosis (ml por toma)", "dosis_ml", 10, ML), _col("Frecuencia", "frecuencia", 14),
        _col("Frecuencia (horas)", "frecuencia_horas", 9), _col("Hora 1ª dosis", "hora_primera_dosis", 9),
        _col("Cantidad de dosis", "cantidad_dosis", 9),
        ("Total indicado (ml)", lambda f: (f.get("dosis_ml") or 0) * (f.get("cantidad_dosis") or 0), 11, ML),
        _col("Indicado por", "indicado_por", 18), _col("Observaciones", "observaciones", 26),
        ("Estado", lambda f: "Eliminada" if f.get("eliminada") else ("Reemplazada" if f.get("reemplazada_por") else "Vigente"), 12, None),
        _col("Reemplazada por (N°)", "reemplazada_por", 10),
        _col("Eliminada el", "eliminada", 16, FECHA_HORA), ("Eliminada por", quien("eliminada_usuario_id"), 18, None),
        _col("Alta de la indicación", "alta_fecha_hora", 16, FECHA_HORA), ("Alta dada por", quien("alta_usuario_id"), 18, None),
        cargo, agentes,
    ], preparaciones, marcar=lambda f: f.get("eliminada"))
    conteos.append(("Preparaciones", n, f"Preparaciones de {titulo_mes}, con las eliminadas marcadas."))

    entregas = _dicts(db, "SELECT e.*, p.bebe_nombre, p.bebe_apellido, p.servicio, p.fecha AS prep_fecha, p.eliminada, "
                          "(p.tipo_preparacion || COALESCE(' + ' || p.tipo_preparacion2, '')) AS preparado "
                          f"FROM entregas_dosis e JOIN preparaciones p ON p.id = e.preparacion_id "
                          f"WHERE {mes_('e.fecha_hora')} ORDER BY e.fecha_hora, e.id", (clave,))
    n = _hoja(libro, "Entregas de dosis", f"Dosis entregadas, devueltas o vencidas en {titulo_mes} "
              "(en rojo, las de preparaciones eliminadas).", [
        _col("N° (id)", "id", 8), _col("Fecha y hora", "fecha_hora", 16, FECHA_HORA),
        _col("Preparación N°", "preparacion_id", 10), _col("Fecha de la preparación", "prep_fecha", 12, FECHA),
        _col("Bebé: nombre", "bebe_nombre", 16), _col("Bebé: apellido", "bebe_apellido", 16),
        _col("Servicio", "servicio", 14, conv=lambda v: servicios.get(v, v)), _col("Preparado", "preparado", 28),
        _col("Dosis N°", "numero", 7), _col("Estado", "estado", 11, conv=lambda v: ESTADOS_DOSIS.get(v, v)),
        _col("ml", "ml", 9, ML), _col("Devuelta a las", "devuelta_hora", 10), _col("Motivo", "motivo", 26),
        _col("Preparado no entregado (1 o 2)", "sin_entregar", 12),
        ("Preparación eliminada", lambda f: _sino(f.get("eliminada")), 11, None),
        cargo, agentes,
    ], entregas, marcar=lambda f: f.get("eliminada"))
    conteos.append(("Entregas de dosis", n, f"Entregas de dosis de {titulo_mes}."))

    lista_act = _dicts(db, f"SELECT * FROM actividades WHERE {mes_('fecha_hora')} ORDER BY fecha_hora, id", (clave,))
    n = _hoja(libro, "Otras actividades", f"Actividades propias del centro de lactancia en {titulo_mes}: educación, "
              "limpieza, difusión, cartelería, salidas y circuito de pasteurización.", [
        _col("N° (id)", "id", 8), _col("Fecha y hora", "fecha_hora", 16, FECHA_HORA),
        _col("Actividad", "tipo", 26, conv=lambda v: actividades[v][0] if v in actividades else v),
        _col("Destinatario: nombre", "destinatario_nombre", 16), _col("Destinatario: apellido", "destinatario_apellido", 16),
        _col("Lugar o institución", "lugar", 22), _col("Material", "material", 20),
        _col("Cantidad (ml)", "cantidad_ml", 10, ML), _col("Frascos", "frascos", 8), _col("Lote", "lote", 12),
        _col("Descripción", "descripcion", 40), cargo, agentes,
    ], lista_act)
    conteos.append(("Otras actividades", n, f"Actividades del centro de {titulo_mes}."))

    controles = _dicts(db, "SELECT c.*, b.nombre AS bebe_nombre, b.apellido_materno, b.madre_id FROM controles_bebe c "
                           f"JOIN bebes b ON b.id = c.bebe_id WHERE {mes_('c.fecha')} ORDER BY c.fecha, c.id", (clave,))
    n = _hoja(libro, "Controles de bebés", f"Controles de crecimiento (peso, talla y perímetro cefálico) de {titulo_mes}.", [
        _col("N° (id)", "id", 8), _col("Fecha", "fecha", 12, FECHA),
        _col("Bebé: nombre", "bebe_nombre", 16), _col("Apellido materno", "apellido_materno", 16),
        ("Madre: DNI", madre("dni"), 12), _col("Peso (g)", "peso", 9, ML), _col("Talla (cm)", "talla", 9, ML),
        _col("Perímetro cefálico (cm)", "pc", 11, ML), _col("Observaciones", "observaciones", 30), cargo, agentes,
    ], controles)
    conteos.append(("Controles de bebés", n, f"Controles de crecimiento de {titulo_mes}."))

    altas = [m for m in madres if str(m.get("fecha_alta") or "")[:7] == clave]
    altas.sort(key=lambda m: (m["fecha_alta"], m["apellido"]))
    bebes_de = {}
    for b in bebes:
        bebes_de.setdefault(b["madre_id"], []).append(b["nombre"])
    n = _hoja(libro, "Altas", f"Altas de mamás y bebés en {titulo_mes}.", [
        _col("Fecha de alta", "fecha_alta", 12, FECHA), _col("Apellido", "apellido", 18), _col("Nombre", "nombre", 18),
        _col("DNI", "dni", 12), ("Bebé(s)", lambda f: ", ".join(bebes_de.get(f["id"], [])), 20, None),
        _col("Tipo de madre", "modalidad", 15, conv=lambda v: MODALIDADES.get(v, v)),
        _col("Fecha de registro", "fecha_registro", 12, FECHA), _col("Observaciones del alta", "alta_observaciones", 36),
    ], altas)
    conteos.append(("Altas", n, f"Altas de {titulo_mes}."))

    ag = cierre.por_agente(db, clave)
    tareas = ag["tareas"]
    n = _hoja(libro, "Actividad por agente", f"Registros cargados por cada usuario en {titulo_mes}, por tarea "
              "(una tarea hecha entre 2 o 3 agentes cuenta para cada uno).", [
        ("Usuario", lambda f: f["nombre"], 26, None), ("Perfil", lambda f: f["rol"], 14, None),
        *[(nombre, (lambda k: lambda f: f["cantidades"][k])(k), 12, None) for k, nombre, _ in tareas],
        ("Total", lambda f: f["total"], 9, None), ("% del total", lambda f: f["pct"] / 100, 10, "0.0%"),
    ], ag["filas"])
    conteos.append(("Actividad por agente", n, "Cantidad de registros por usuario y por tarea."))

    novedades = _dicts(db, f"SELECT * FROM novedades WHERE {mes_('momento')} ORDER BY momento, id", (clave,))
    n = _hoja(libro, "Movimientos", f"Quién hizo qué y cuándo en {titulo_mes}. La app guarda los movimientos de los "
              "últimos 60 días: los anteriores pueden faltar.", [
        _col("Fecha y hora", "momento", 17, "dd/mm/yyyy hh:mm:ss", conv=_fecha), ("Usuario", quien("usuario_id"), 22, None),
        _col("Acción", "accion", 60),
    ], novedades)
    conteos.append(("Movimientos", n, "Registro de movimientos de cada usuario."))

    n = _hoja(libro, "Usuarios", "Usuarios del equipo (sin contraseñas).", [
        _col("Nombre", "nombre", 26), _col("Usuario", "usuario", 16),
        _col("Perfil", "rol", 14, conv=lambda v: cierre.ROLES_AGENTE.get(v, v)),
        ("Activo", lambda f: _sino(f.get("activo")), 8, None),
        _col("Creado", "creado", 16, FECHA_HORA), _col("Último ingreso", "ultimo_ingreso", 16, FECHA_HORA),
    ], usuarios)
    conteos.append(("Usuarios", n, "Equipo que usa la app."))

    # Hoja de resumen.
    resumen.append([f"Resguardo {titulo_mes} · CENLAC · Centro de Lactancia N° 10"])
    resumen["A1"].font = Font(bold=True, size=15, color=LAVANDA)
    resumen.append([f"Generado el {datetime.now().strftime('%d/%m/%Y %H:%M')}" + (f" por {generado_por}" if generado_por else "")])
    resumen.append(["Contiene datos personales y de salud: guardarlo en un lugar seguro y no compartirlo."])
    resumen["A3"].font = Font(italic=True, color="B03A2E")
    resumen.append([])
    resumen.append(["Hoja", "Filas", "Contenido"])
    for i in range(1, 4):
        celda = resumen.cell(row=5, column=i)
        celda.fill, celda.font = FONDO_ENCABEZADO, LETRA_ENCABEZADO
    for hoja, filas, texto in conteos:
        resumen.append([hoja, filas, texto])
        resumen.cell(row=resumen.max_row, column=1).hyperlink = f"#'{hoja}'!A1"
        resumen.cell(row=resumen.max_row, column=1).font = Font(color="0563C1", underline="single")
    ml = sum(e.get("cantidad_ml") or 0 for e in extracciones)
    resumen.append([])
    resumen.append(["Leche extraída en el mes (ml)", ml])
    resumen.cell(row=resumen.max_row, column=2).number_format = ML
    for col, ancho in (("A", 30), ("B", 10), ("C", 80)):
        resumen.column_dimensions[col].width = ancho

    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()
